from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "homeassistant-addon" / "wifisense"


def test_addon_repository_metadata():
    repository = yaml.safe_load((ROOT / "repository.yaml").read_text())
    assert repository["name"]
    assert repository["maintainer"]
    assert repository["url"] == "https://github.com/gwiersma/wifi-sensing"


def test_addon_config_and_build_yaml():
    config = yaml.safe_load((ADDON / "config.yaml").read_text())
    build = yaml.safe_load((ADDON / "build.yaml").read_text())

    assert config["name"] == "WiFi Sensing"
    assert config["slug"] == ADDON.name
    assert isinstance(config["version"], str)
    assert set(config["arch"]) == set(build["build_from"]) == {"amd64", "aarch64"}
    for arch, image in build["build_from"].items():
        assert image.startswith(f"ghcr.io/home-assistant/{arch}-base-python:")

    assert config["host_network"] is True
    assert config["ports"] == {"5566/udp": 5566}
    assert config["ingress"] is True
    assert 1 <= config["ingress_port"] <= 65535
    assert set(config["map"]) == {"share", "addon_config"}
    assert config["services"] == ["mqtt:need"]

    options, schema = config["options"], config["schema"]
    assert set(options) == set(schema) == {
        "language", "performance", "mqtt", "fall_detection", "simulator",
    }
    assert options["language"] == "en" and schema["language"] == "list(en|nl)"
    assert options["performance"] == "normal" and schema["performance"] == "list(normal|low)"
    assert options["fall_detection"] is options["simulator"] is False
    assert schema["fall_detection"] == schema["simulator"] == "bool"
    assert set(options["mqtt"]) == set(schema["mqtt"])
    assert options["mqtt"]["use_ha_service"] is True
    assert schema["mqtt"]["use_ha_service"] == "bool"
    assert schema["mqtt"]["password"] == "password"
