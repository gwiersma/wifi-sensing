"""Render the Kubernetes chart and check the settings the server relies on."""
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from wifisense.config import Config, load_config


CHART = Path(__file__).resolve().parents[2] / "charts" / "wifisense"
HELM = shutil.which("helm")
pytestmark = pytest.mark.skipif(HELM is None, reason="Helm is not installed")


@pytest.fixture
def render(tmp_path):
    def render_chart(overrides=None):
        command = [HELM, "template", "homelab", str(CHART)]
        if overrides is not None:
            values = tmp_path / "values.yaml"
            values.write_text(yaml.safe_dump(overrides))
            command.extend(["--values", str(values)])
        result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
        return {obj["kind"]: obj for obj in yaml.safe_load_all(result.stdout) if obj}

    return render_chart


def test_default_chart(render):
    manifests = render()
    deployment = manifests["Deployment"]["spec"]
    assert deployment["replicas"] == 1
    assert deployment["strategy"] == {"type": "Recreate"}
    pod = deployment["template"]["spec"]
    assert pod["hostNetwork"] is True
    assert pod["dnsPolicy"] == "ClusterFirstWithHostNet"
    assert pod["serviceAccountName"] == manifests["ServiceAccount"]["metadata"]["name"]
    assert pod["automountServiceAccountToken"] is False

    container, = pod["containers"]
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    assert container["image"] == f"ghcr.io/gwiersma/wifi-sensing:{chart['appVersion']}"
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert container["resources"] == {
        "requests": {"cpu": "50m", "memory": "128Mi"},
        "limits": {"cpu": "500m", "memory": "256Mi"},
    }
    for name in ("readinessProbe", "livenessProbe"):
        assert container[name]["httpGet"] == {"path": "/healthz", "port": "http"}
    assert {mount["mountPath"] for mount in container["volumeMounts"]} == {"/config", "/data", "/tmp"}
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["data"]["persistentVolumeClaim"]["claimName"] == manifests["PersistentVolumeClaim"]["metadata"]["name"]
    assert volumes["config"]["configMap"]["name"] == manifests["ConfigMap"]["metadata"]["name"]
    assert manifests["PersistentVolumeClaim"]["spec"]["resources"]["requests"]["storage"] == "1Gi"
    config = Config.model_validate(yaml.safe_load(manifests["ConfigMap"]["data"]["config.yaml"]))
    assert config.sources.udp.port == 5566 and config.web.port == 8080
    assert not config.sources.monitor.enabled
    assert {"Ingress", "Secret"}.isdisjoint(manifests)


def test_ingress_routes_websocket_with_tls(render):
    host = "sense.example.com"
    annotations = {"nginx.ingress.kubernetes.io/proxy-read-timeout": "3600"}
    manifests = render({"ingress": {"enabled": True, "host": host, "className": "nginx",
                                    "annotations": annotations, "tls": {"enabled": True, "secretName": "sense-tls"}}})
    ingress = manifests["Ingress"]
    assert ingress["metadata"]["annotations"] == annotations
    assert ingress["spec"]["ingressClassName"] == "nginx"
    assert ingress["spec"]["tls"] == [{"hosts": [host], "secretName": "sense-tls"}]
    rule, = ingress["spec"]["rules"]
    path, = rule["http"]["paths"]
    assert rule["host"] == host
    assert path["path"] == "/" and path["pathType"] == "Prefix"  # Includes /ws.
    assert path["backend"]["service"] == {"name": manifests["Service"]["metadata"]["name"], "port": {"name": "http"}}


def test_existing_resources(render):
    manifests = render({"existingSecret": "credentials", "existingConfigMap": "settings",
                        "persistence": {"existingClaim": "state"}, "secrets": {"MQTT_PASSWORD": "ignored"}})
    assert {"PersistentVolumeClaim", "Secret", "ConfigMap"}.isdisjoint(manifests)
    pod = manifests["Deployment"]["spec"]["template"]["spec"]
    assert pod["containers"][0]["envFrom"] == [{"secretRef": {"name": "credentials"}}]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["data"]["persistentVolumeClaim"]["claimName"] == "state"
    assert volumes["config"]["configMap"] == {"name": "settings",
                                               "items": [{"key": "config.yaml", "path": "config.yaml"}]}


def test_generated_secret_is_read_by_server(render, tmp_path, monkeypatch):
    secrets = {
        "MQTT_HOST": "mqtt.local",
        "MQTT_PORT": "1884",
        "MQTT_USERNAME": "wifisense",
        "MQTT_PASSWORD": "dummy-mqtt-password",
        "WIFISENSE_OIDC_CLIENT_SECRET": "dummy-oidc-secret",
        "WIFISENSE_SESSION_SECRET": "s" * 32,
        "WIFISENSE_API_TOKENS": '[{"name":"script","token":"' + "t" * 32 + '","role":"admin"}]',
        "WIFISENSE_OTA_ADMIN_TOKEN": "a" * 32,
        "WIFISENSE_OTA_NODE_TOKEN": "n" * 32,
    }
    manifests = render({"secrets": secrets, "persistence": {"storageClass": "local-path", "size": "2Gi"},
                        "config": {"ota": {"enabled": True}}})
    secret = manifests["Secret"]
    assert secret["stringData"] == secrets
    container, = manifests["Deployment"]["spec"]["template"]["spec"]["containers"]
    assert container["envFrom"] == [{"secretRef": {"name": secret["metadata"]["name"]}}]
    pvc = manifests["PersistentVolumeClaim"]["spec"]
    assert pvc["storageClassName"] == "local-path"
    assert pvc["resources"]["requests"]["storage"] == "2Gi"

    config_path = tmp_path / "config.yaml"
    config_path.write_text(manifests["ConfigMap"]["data"]["config.yaml"])
    for key, value in secrets.items():
        monkeypatch.setenv(key, value)
        assert value not in config_path.read_text()
    config = load_config(config_path)
    assert (config.mqtt.host, config.mqtt.port, config.mqtt.username, config.mqtt.password) == (
        "mqtt.local", 1884, "wifisense", secrets["MQTT_PASSWORD"],
    )
    assert config.auth.oidc.client_secret == secrets["WIFISENSE_OIDC_CLIENT_SECRET"]
    assert config.auth.session_secret == secrets["WIFISENSE_SESSION_SECRET"]
    assert config.auth.api_tokens[0].token == "t" * 32
    assert config.ota.admin_token == secrets["WIFISENSE_OTA_ADMIN_TOKEN"]
    assert config.ota.node_token == secrets["WIFISENSE_OTA_NODE_TOKEN"]


def test_monitor_source(render):
    manifests = render({"monitor": {"enabled": True}, "nodeSelector": {"wifi-adapter": "true"},
                        "config": {"sources": {"monitor": {"interface": "wlan2"}}}})
    pod = manifests["Deployment"]["spec"]["template"]["spec"]
    assert pod["hostNetwork"] is True
    assert pod["nodeSelector"] == {"wifi-adapter": "true"}
    security = pod["containers"][0]["securityContext"]
    assert security["runAsUser"] == 0
    assert security["capabilities"] == {"drop": ["ALL"], "add": ["NET_ADMIN", "NET_RAW"]}
    monitor = yaml.safe_load(manifests["ConfigMap"]["data"]["config.yaml"])["sources"]["monitor"]
    assert monitor == {"enabled": True, "interface": "wlan2", "accept_unknown": False}


@pytest.mark.parametrize("service_type", ["LoadBalancer", "NodePort"])
def test_unicast_service(render, service_type):
    service_values = {"type": service_type}
    if service_type == "NodePort":
        service_values.update(httpNodePort=30080, csiNodePort=30566)
    manifests = render({"hostNetwork": False, "service": service_values})
    pod = manifests["Deployment"]["spec"]["template"]["spec"]
    assert pod["hostNetwork"] is False
    assert pod["dnsPolicy"] == "ClusterFirst"
    assert all("hostPort" not in port for port in pod["containers"][0]["ports"])
    service = manifests["Service"]["spec"]
    assert service["type"] == service_type
    assert service["selector"] == manifests["Deployment"]["spec"]["selector"]["matchLabels"]
    assert [(p["port"], p["protocol"], p["targetPort"]) for p in service["ports"]] == [
        (8080, "TCP", "http"), (5566, "UDP", "csi"),
    ]
    if service_type == "NodePort":
        assert [p["nodePort"] for p in service["ports"]] == [30080, 30566]


def _pod(objects):
    return objects["Deployment"]["spec"]["template"]["spec"]


def test_security_defaults_are_restricted(render):
    pod = _pod(render())
    psc = pod["securityContext"]
    assert psc["runAsNonRoot"] is True and psc["runAsUser"] == 10001
    assert psc["seccompProfile"] == {"type": "RuntimeDefault"}
    assert pod["automountServiceAccountToken"] is False
    sc = pod["containers"][0]["securityContext"]
    assert sc["allowPrivilegeEscalation"] is False and sc["privileged"] is False
    assert sc["readOnlyRootFilesystem"] is True
    assert sc["capabilities"] == {"drop": ["ALL"]}
    mounts = {m["mountPath"] for m in pod["containers"][0]["volumeMounts"]}
    assert "/tmp" in mounts and "/data" in mounts


def test_monitor_adds_only_network_capabilities(render):
    pod = _pod(render({"monitor": {"enabled": True}}))
    sc = pod["containers"][0]["securityContext"]
    assert sorted(sc["capabilities"]["add"]) == ["NET_ADMIN", "NET_RAW"]
    assert sc["capabilities"]["drop"] == ["ALL"] and sc["readOnlyRootFilesystem"] is True
    assert sc["runAsUser"] == 0 and sc["allowPrivilegeEscalation"] is False


def test_security_context_is_configurable(render):
    pod = _pod(render({"securityContext": {"readOnlyRootFilesystem": False, "allowPrivilegeEscalation": False,
                                           "capabilities": {"drop": ["ALL"], "add": ["SYS_TIME"]}},
                       "podSecurityContext": {"runAsNonRoot": True, "runAsUser": 2000},
                       "tolerations": [{"key": "iot", "operator": "Exists"}], "priorityClassName": "home"}))
    sc = pod["containers"][0]["securityContext"]
    assert sc["readOnlyRootFilesystem"] is False and sc["capabilities"]["add"] == ["SYS_TIME"]
    assert pod["securityContext"]["runAsUser"] == 2000
    assert pod["tolerations"][0]["key"] == "iot" and pod["priorityClassName"] == "home"


def test_network_policy(render):
    assert "NetworkPolicy" not in render()
    np = render({"hostNetwork": False, "networkPolicy": {
        "enabled": True, "csiFrom": [{"ipBlock": {"cidr": "192.168.10.0/24"}}],
        "egress": {"enabled": True, "dns": True,
                   "rules": [{"to": [{"ipBlock": {"cidr": "192.168.1.10/32"}}],
                              "ports": [{"protocol": "TCP", "port": 1883}]}]}}})["NetworkPolicy"]["spec"]
    assert set(np["policyTypes"]) == {"Ingress", "Egress"}
    udp = next(r for r in np["ingress"] if r["ports"][0]["protocol"] == "UDP")
    assert udp["from"][0]["ipBlock"]["cidr"] == "192.168.10.0/24"
    assert any(p.get("port") == 1883 for r in np["egress"] for p in r.get("ports", []))
