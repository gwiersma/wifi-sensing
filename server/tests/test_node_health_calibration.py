import json

import pytest

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.mqtt_ha import HomeAssistantMqtt


@pytest.fixture
def engine(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Study", "nodes": [
            {"id": "desk", "mac": "00:00:00:00:00:01", "x": 0, "y": 0},
            {"id": "window", "mac": "00:00:00:00:00:02", "x": 3, "y": 3},
            {"id": "door", "mac": "00:00:00:00:00:03", "x": 3, "y": 0},
        ]}],
    })
    return Engine(cfg)


def test_mqtt_node_health_and_removed_discovery(engine):
    room = engine.cfg.rooms[0]
    a, b, c = [node.mac for node in room.nodes]
    state = engine.tick(100)
    state["online"] = {a: True, b: True}
    state["links"] = [
        {"tx": a, "rx": b, "online": True, "rate": 8.5, "rssi": -75},
        {"tx": b, "rx": a, "online": True, "rate": 3, "rssi": -55},
        {"tx": c, "rx": a, "online": False, "rate": 20, "rssi": -30},
    ]
    messages = {}

    class FakeClient:
        def publish(self, topic, payload, retain=False):
            messages[topic] = (payload, retain)

    mqtt = HomeAssistantMqtt(engine.cfg, lambda *args: None)
    mqtt.client = FakeClient()
    mqtt.connected = True
    mqtt.republish()
    mqtt.publish(state)
    house = json.loads(messages["wifisense/state"][0])
    assert house["nodes_offline"] == ["door"]
    assert house["nodes"][a] == {"online": True, "rate": 11.5, "rssi": -65}
    assert house["nodes"][c] == {"online": False, "rate": 0, "rssi": None}
    topic = "homeassistant/binary_sensor/wifisense/node_00_00_00_00_00_01_online/config"
    online = json.loads(messages[topic][0])
    assert online["device_class"] == "connectivity"
    assert online["entity_category"] == "diagnostic"
    assert online["device"]["identifiers"] == ["wifisense_study"]
    engine.cfg.language = "nl"
    mqtt.republish()
    assert json.loads(messages[topic][0])["name"] == "desk verbinding"
    room.nodes.pop(0)
    mqtt.republish()
    assert messages[topic] == ("", True)
    for name in ("packet_rate", "rssi"):
        assert messages[f"homeassistant/sensor/wifisense/node_00_00_00_00_00_01_{name}/config"] == ("", True)
