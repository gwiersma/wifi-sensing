import pytest
from fastapi.testclient import TestClient

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.ota import CHIP_ID
from wifisense.web import Hub, create_app

ADMIN = {"Authorization": "Bearer " + "a" * 32}
NODE = {"Authorization": "Bearer " + "b" * 32}
MAC = "00:11:22:33:44:55"
MAC_2 = "00:11:22:33:44:66"


def image(chip):
    data = bytearray(320)
    data[0] = 0xE9
    data[12:14] = CHIP_ID[chip].to_bytes(2, "little")
    data[32:36] = bytes.fromhex("3254cdab")
    data[48:52] = b"v2.0"
    data[80:94] = b"wifisense_node"
    data[176:208] = b"X" * 32
    return bytes(data)


@pytest.fixture
def client(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "ota": {"enabled": True, "admin_token": "a" * 32, "node_token": "b" * 32},
        "rooms": [{"name": "Study", "nodes": [
            {"id": "first", "mac": MAC, "x": 0, "y": 0},
            {"id": "second", "mac": MAC_2, "x": 2, "y": 2},
        ]}],
    })
    return TestClient(create_app(Engine(cfg), Hub()))


def beat(client, chip="esp32c6", **changes):
    payload = {"mac": MAC, "chip": chip, "version": "v1.0", "build": "0" * 64, "boot": "1" * 16,
               "status": "ready", "job": "", "progress": 0}
    return client.post("/api/ota/node", headers=NODE, json={**payload, **changes})


@pytest.mark.parametrize("chip", CHIP_ID)
def test_authenticated_ota_update_and_version_confirmation(client, chip):
    upload = f"/api/ota/firmware/{chip}"
    binary = image(chip)
    assert client.get("/ota").status_code == 200
    assert client.put(upload, headers=NODE, content=binary).status_code == 401
    assert client.get("/api/ota/status").status_code == 401
    assert client.put(upload, headers=ADMIN, content=b"bad").status_code == 422
    assert client.put(upload, headers=ADMIN, content=binary).json() == {"version": "v2.0"}
    assert beat(client, chip, mac="00:11:22:33:44:ff").status_code == 404
    assert beat(client, chip).text == ""
    assert client.post("/api/ota/update", headers=ADMIN, json={"mac": MAC}).json() == {"started": [MAC]}
    job_id = beat(client, chip).text
    assert len(job_id) == 32
    assert beat(client, chip).text == job_id
    download = f"/api/ota/image/{MAC}/{job_id}"
    assert client.get(download, headers=ADMIN).status_code == 401
    assert client.get(download, headers=NODE).content == binary
    assert beat(client, chip, job=job_id, status="downloading", progress=40).status_code == 200
    state = client.get("/api/ota/status", headers=ADMIN).json()
    node = next(n for n in state["nodes"] if n["mac"] == MAC)
    assert node["progress"] == 40 and node["version"] == "v1.0"
    beat(client, chip, job=job_id, status="rebooting", progress=100)
    beat(client, chip, boot="2" * 16, version="v2.0", build=(b"X" * 32).hex())
    node = next(n for n in client.get("/api/ota/status", headers=ADMIN).json()["nodes"] if n["mac"] == MAC)
    assert node["status"] == "complete" and node["version"] == "v2.0"


def test_update_all_uses_matching_chips_and_detects_rollback(client):
    assert client.put("/api/ota/firmware/esp32c6", headers=ADMIN, content=image("esp32")).status_code == 422
    client.put("/api/ota/firmware/esp32c6", headers=ADMIN, content=image("esp32c6"))
    beat(client)
    beat(client, "esp32s3", mac=MAC_2)
    assert client.post("/api/ota/update", headers=ADMIN, json={}).json() == {"started": [MAC]}
    job = beat(client).text
    assert beat(client, mac=MAC_2).text == ""
    beat(client, job=job, status="rebooting", progress=100)
    assert beat(client, boot="3" * 16).text == ""
    nodes = client.get("/api/ota/status", headers=ADMIN).json()["nodes"]
    assert next(node for node in nodes if node["mac"] == MAC)["status"] == "rolled_back"
