import json
from datetime import datetime

import numpy as np
import pytest

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.mqtt_ha import HomeAssistantMqtt
from wifisense.protocol import Sample


@pytest.fixture
def engine(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "calibration": {"auto_after_s": 5, "auto_interval_h": 1},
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
    timestamp = json.loads(messages["homeassistant/sensor/wifisense/study_last_calibration/config"][0])
    assert timestamp["device_class"] == "timestamp"
    assert json.loads(messages["wifisense/room/study/state"][0])["last_calibration"] is None
    engine.cfg.language = "nl"
    mqtt.republish()
    assert json.loads(messages[topic][0])["name"] == "desk verbinding"
    room.nodes.pop(0)
    mqtt.republish()
    assert messages[topic] == ("", True)
    for name in ("packet_rate", "rssi"):
        assert messages[f"homeassistant/sensor/wifisense/node_00_00_00_00_00_01_{name}/config"] == ("", True)


def feed(engine, timestamp):
    a, b, *_ = engine.cfg.rooms[0].nodes
    for step in range(4):
        engine.ingest(Sample(a.mac, b.mac, timestamp - .3 + step / 10, -48, np.ones(1)))
    return engine.tick(timestamp)


def set_baseline(engine):
    feed(engine, 100)
    engine.start_calibration(5)
    for timestamp in range(101, 107):
        state = feed(engine, timestamp)
    return state["rooms"][0]["last_calibration"]


@pytest.mark.parametrize("interrupt", ["presence", "home", "coverage"])
def test_auto_calibration_aborts_and_preserves_baseline(engine, interrupt):
    old_time = set_baseline(engine)
    baseline_file = engine.data_dir / "baseline.json"
    old_baseline = baseline_file.read_bytes()
    engine.set_away(True)
    assert not feed(engine, 107)["calibration"]["active"]
    assert not feed(engine, 111)["calibration"]["active"]
    assert feed(engine, 112)["calibration"]["automatic"]
    if interrupt == "presence":
        engine.rooms["study"].last_evidence = 113
        state = feed(engine, 113)
    elif interrupt == "home":
        engine.set_away(False)
        state = feed(engine, 113)
    else:
        state = engine.tick(122)
    assert not state["calibration"]["active"]
    assert state["rooms"][0]["last_calibration"] == old_time
    assert baseline_file.read_bytes() == old_baseline
    assert all(link._calib is None for link in engine.links.values())
    engine.set_away(True)
    assert not feed(engine, 140)["calibration"]["automatic"]
    assert not feed(engine, 145)["calibration"]["automatic"]


def test_auto_calibration_completion_and_cooldown_survive_restart(engine):
    old_time = set_baseline(engine)
    engine.set_away(True)
    for timestamp in range(107, 143):
        state = feed(engine, timestamp)
    assert not state["calibration"]["active"]
    updated = state["rooms"][0]["last_calibration"]
    assert datetime.fromisoformat(updated) > datetime.fromisoformat(old_time)
    restored = Engine(engine.cfg)
    restored.set_away(True)
    feed(restored, 200)
    state = feed(restored, 206)
    assert not state["calibration"]["active"]
    assert state["rooms"][0]["last_calibration"] == updated
