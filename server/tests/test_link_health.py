import json

import numpy as np
import pytest

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.mqtt_ha import HomeAssistantMqtt
from wifisense.protocol import Sample

A, B = "00:00:00:00:00:01", "00:00:00:00:00:02"
AP = "aa:bb:cc:dd:ee:ff"


@pytest.fixture
def engine(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Study", "nodes": [
            {"id": "desk", "mac": A, "x": 0, "y": 0}, {"id": "window", "mac": B, "x": 3, "y": 3}]}],
    })
    return Engine(cfg)


def feed(engine, t, rssi=-50, hz=20, ap=False):
    n = max(int(hz) // 2, 1)
    for i in range(n):
        ts = t - .5 + i * .5 / n
        engine.ingest(Sample(A, B, ts, rssi, np.ones(1)))
        engine.ingest(Sample(B, A, ts, rssi, np.ones(1)))
        if ap:
            engine.ingest(Sample(AP, B, ts, -85, np.ones(1), from_ap=True))
    return engine.tick(t)


def health(state):
    return {(l["tx"], l["rx"]): l["health"] for l in state["links"]}


def link_warnings(state):
    return state["rooms"][0]["health_warnings"]


def test_healthy_links_have_no_warnings(engine):
    for t in range(100, 140):
        st = feed(engine, t)
    assert health(st)[(A, B)]["status"] == "ok"
    assert link_warnings(st) == []


def test_weak_signal_warns_only_after_debounce(engine):
    for t in range(100, 125):
        st = feed(engine, t, rssi=-84)
    h = health(st)[(A, B)]
    assert h["status"] == "weak_signal" and h["rssi"] == -84.0
    assert link_warnings(st) == []                      # held < 30 s
    for t in range(125, 135):
        st = feed(engine, t, rssi=-84)
    assert any("desk → window is weak (-84 dBm)" in w for w in link_warnings(st))
    assert set(link_warnings(st)) <= set(st["rooms"][0]["warnings"])
    st = feed(engine, 135, rssi=-55)                    # recovers: warning disappears
    assert link_warnings(st) == []


def test_low_rate_warning(engine):
    for t in range(100, 140):
        st = feed(engine, t, hz=4)
    assert health(st)[(A, B)]["status"] == "low_rate"
    assert any("is slow" in w for w in link_warnings(st))


def test_offline_node_warning_and_status(engine):
    for t in range(100, 105):
        feed(engine, t)
    for t in range(105, 145):
        st = engine.tick(t)
    assert health(st)[(A, B)]["status"] == "offline"
    assert any("Node desk is offline" in w for w in link_warnings(st))


def test_ap_links_skip_offline_but_keep_weak(engine):
    for t in range(100, 140):
        st = feed(engine, t, ap=True)
    warns = link_warnings(st)
    assert any(f"{AP} → window is weak" in w for w in warns)
    assert not any(AP in w and "offline" in w for w in warns)


def test_mqtt_sensor_problem_entity(engine):
    messages = {}

    class FakeClient:
        def publish(self, topic, payload, retain=False):
            messages[topic] = payload

    mqtt = HomeAssistantMqtt(engine.cfg, lambda *a: None)
    mqtt.client, mqtt.connected = FakeClient(), True
    mqtt.republish()
    cfg = json.loads(messages["homeassistant/binary_sensor/wifisense/study_sensor_problem/config"])
    assert cfg["device_class"] == "problem" and cfg["entity_category"] == "diagnostic"
    assert cfg["name"] == "Sensor problem"
    st = engine.tick(100)
    st["rooms"][0]["health_warnings"] = ["x"]
    mqtt.publish(st)
    assert json.loads(messages["wifisense/room/study/state"])["health_warnings"] == ["x"]


def test_configured_access_point_is_never_offline(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Study", "access_point": {"id": "router", "mac": AP, "x": 1, "y": 0},
                   "nodes": [{"id": "desk", "mac": A, "x": 0, "y": 0}, {"id": "window", "mac": B, "x": 3, "y": 3}]}],
    })
    eng = Engine(cfg)
    for t in range(100, 140):
        st = feed(eng, t)
    assert not any("offline" in w for w in link_warnings(st))
