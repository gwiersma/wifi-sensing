import collections
import json
import struct

import numpy as np
import pytest

from wifisense.config import Config, Zone
from wifisense.engine import Engine
from wifisense.protocol import build_packet, parse_packet
from wifisense.sources.monitor import parse_radiotap, transmitter
from wifisense.sources.simulator import Simulator, prepare_config


# ---------------------------------------------------------------- protocol
def test_packet_roundtrip():
    iq = np.array([3, 4] * 64, dtype=np.int8)       # imag=3, real=4 -> amplitude 5
    pkt = build_packet("aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", -55, iq, flags=1)
    s = parse_packet(pkt, 1.0)
    assert s.tx == "aa:bb:cc:dd:ee:01" and s.rx == "aa:bb:cc:dd:ee:02"
    assert s.rssi == -55 and s.from_ap
    assert len(s.amplitude) == 64 and np.allclose(s.amplitude, 5.0)


def test_header_matches_firmware_struct_size():
    # ws_pkt_hdr_t in firmware/main/main.c is 30 bytes (packed)
    from wifisense.protocol import HEADER
    assert HEADER.size == 30


@pytest.mark.parametrize("data", [b"", b"XXXX" + bytes(40), build_packet("00:00:00:00:00:01", "00:00:00:00:00:02", -50, [1, 2])[:-1]])
def test_bad_packets_rejected(data):
    assert parse_packet(data, 0) is None


# ----------------------------------------------------------------- monitor
def test_radiotap_rssi_and_transmitter():
    # radiotap: flags(bit1) + rate(bit2) + channel(bit3) + antsignal(bit5)
    present = (1 << 1) | (1 << 2) | (1 << 3) | (1 << 5)
    body = struct.pack("<BB", 0x10, 0x0c) + struct.pack("<HH", 2437, 0x00a0) + struct.pack("<b", -61)
    rt = struct.pack("<BBHI", 0, 0, 8 + len(body), present) + body
    hdr80211 = bytes([0xd0, 0x00, 0, 0]) + bytes.fromhex("ffffffffffff") + bytes.fromhex("aabbcc000001") + bytes(6) + bytes(2)
    rssi, rt_len = parse_radiotap(rt + hdr80211)
    assert rssi == -61 and rt_len == len(rt)
    assert transmitter(rt + hdr80211, rt_len) == "aa:bb:cc:00:00:01"


# ------------------------------------------------------------------ config
def test_single_room_compat_and_floors():
    cfg = Config.model_validate({
        "room": {"name": "Kamer", "width": 3, "depth": 3},
        "nodes": [{"id": "a", "mac": "AA-BB-CC-00-00-01", "x": 0, "y": 0}],
    })
    assert len(cfg.rooms) == 1 and cfg.rooms[0].nodes[0].mac == "aa:bb:cc:00:00:01"
    assert cfg.floors[0].name == "Ground floor"


def test_multi_floor_and_shared_node():
    cfg = Config.model_validate({"rooms": [
        {"name": "Woonkamer", "floor": "Begane grond", "nodes": [{"id": "x", "mac": "aa:aa:aa:aa:aa:01", "x": 5, "y": 2}]},
        {"name": "Keuken", "floor": "Begane grond", "nodes": [{"id": "x", "mac": "aa:aa:aa:aa:aa:01", "x": 0, "y": 2}]},
        {"name": "Slaapkamer", "floor": "Eerste verdieping"},
    ], "floors": [{"name": "Eerste verdieping", "level": 1}]})
    assert [(f.name, f.level) for f in cfg.floors] == [("Begane grond", 0), ("Eerste verdieping", 1)]
    assert len(cfg.all_positions()["aa:aa:aa:aa:aa:01"]) == 2
    with pytest.raises(ValueError, match="Room names or IDs must be unique"):
        Config.model_validate({"rooms": [{"name": "A"}, {"name": "A"}]})


# ------------------------------------------------------------------ engine
def _run(cfg, sim, eng, t0, seconds, rate=20, tick_hz=4, calibrate_at=None):
    t, n = t0, 0
    dt = 1 / rate
    states = []
    while t < t0 + seconds:
        t += dt
        n += 1
        sim.step(t, dt)
        if calibrate_at is not None and abs(t - calibrate_at) < dt / 2:
            eng.start_calibration(20)
        if n % (rate // tick_hz) == 0:
            states.append(eng.tick(t))
    return states


@pytest.fixture
def house(tmp_path):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "sources": {"simulator": {"enabled": True, "persons": 1}},
        "rooms": [{"name": "Woonkamer", "floor": "Begane grond", "width": 5, "depth": 4},
                  {"name": "Slaapkamer", "floor": "Eerste verdieping", "width": 4, "depth": 3.5}],
    })
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: eng.sim_truth.__setitem__(r, p), seed=3, start=t0)
    return cfg, eng, sim, t0


def test_detects_person_in_correct_room_only(house):
    cfg, eng, sim, t0 = house
    # The only person is assigned to the living room and enters after ~35 s.
    states = _run(cfg, sim, eng, t0, 120, calibrate_at=t0 + 5)
    assert all(l["calibrated"] for l in states[-1]["links"])
    late = states[-120:]   # Last 30 s
    rooms = {r["id"]: r for r in late[-1]["rooms"]}
    truth = [p for p in sim.persons["woonkamer"] if p.present]
    woon = [s for s in late for r in s["rooms"] if r["id"] == "woonkamer"]
    slaap = [s for s in late for r in s["rooms"] if r["id"] == "slaapkamer"]
    assert truth, "The simulated person should be present"
    assert sum(r["presence"] for s in woon for r in s["rooms"] if r["id"] == "woonkamer") > 0.8 * len(woon)
    assert sum(r["presence"] for s in slaap for r in s["rooms"] if r["id"] == "slaapkamer") == 0
    # Detected position within ~1 m of ground truth
    persons = rooms["woonkamer"]["persons"]
    assert persons
    p = truth[0]
    # lying people are only reached by low links, so they are localised less precisely
    tolerance = 1.5 if p.truth_posture == "lying" else 1.0
    assert min(np.hypot(q["x"] - p.x, q["y"] - p.y) for q in persons) < tolerance
    # House and floor totals
    st = late[-1]
    assert st["presence"] and st["count"] >= 1
    floors = {f["name"]: f for f in st["floors"]}
    assert floors["Begane grond"]["presence"] and not floors["Eerste verdieping"]["presence"]


def test_baseline_persisted(house, tmp_path):
    cfg, eng, sim, t0 = house
    _run(cfg, sim, eng, t0, 30, calibrate_at=t0 + 5)
    data = json.loads((tmp_path / "baseline.json").read_text())
    assert len(data) == len(eng.links) == 6 * 5 * 2
    eng2 = Engine(cfg)
    assert eng2._stored_baselines.keys() == data.keys()


# --------------------------------------------------------------------- web
def test_web_api(house):
    from fastapi.testclient import TestClient
    from wifisense.web import Hub, create_app
    cfg, eng, sim, t0 = house
    _run(cfg, sim, eng, t0, 5)
    client = TestClient(create_app(eng, Hub()))
    assert client.get("/").status_code == 200
    st = client.get("/api/state").json()
    assert {r["id"] for r in st["rooms"]} == {"woonkamer", "slaapkamer"}
    assert client.post("/api/calibrate", json={"room": "slaapkamer", "duration": 10}).status_code == 200
    response = client.post("/api/calibrate", json={"room": "bestaat-niet"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Unknown room 'bestaat-niet'"
    response = client.post("/api/training/record", json={"label": "vliegend"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Unknown posture 'vliegend'"
    response = client.get("/api/rooms/bestaat-niet/layout")
    assert response.status_code == 404
    assert response.json()["detail"] == "Unknown room"
    lay = client.get("/api/rooms/slaapkamer/layout").json()
    lay["nodes"][0]["x"] = 1.23
    assert client.put("/api/rooms/slaapkamer/layout", json=lay).status_code == 200
    assert cfg.room("slaapkamer").nodes[0].x == 1.23
    with client.websocket_connect("/ws") as ws:
        assert "rooms" in json.loads(ws.receive_text())


# -------------------------------------------------------------------- mqtt
def test_mqtt_discovery_per_room_and_floor(house):
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, sim, t0 = house
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client = FakeClient()
    ha.connected = True
    ha._publish_discovery()
    topics = list(published)
    assert any("/woonkamer_presence/config" in t for t in topics)
    assert any("/slaapkamer_person_count/config" in t for t in topics)
    assert any("/floor_eerste_verdieping_presence/config" in t for t in topics)
    room_cfg = json.loads(next(v for k, v in published.items() if k.endswith("/woonkamer_presence/config")))
    assert room_cfg["device"]["suggested_area"] == "Woonkamer"

    published.clear()
    _run(cfg, sim, eng, t0, 5)
    ha.publish(eng.state)
    assert "wifisense/state" in published and "wifisense/room/slaapkamer/state" in published
    house_state = json.loads(published["wifisense/state"])
    assert set(house_state["floors"]) == {"begane_grond", "eerste_verdieping"}

    got = []
    ha.on_command = lambda *a: got.append(a)

    class Msg:
        topic = "wifisense/room/keuken/cmd/calibrate"
        payload = b"20"
    ha._on_message(None, None, Msg)
    assert got == [("calibrate", "keuken", "20")]


# ------------------------------------------------------ rooms and zones
def test_room_crud_and_activity(house, tmp_path):
    from fastapi.testclient import TestClient
    from wifisense.web import Hub, create_app
    cfg, eng, sim, t0 = house
    client = TestClient(create_app(eng, Hub()))
    r = client.post("/api/rooms", json={"name": "Badkamer", "floor": "Eerste verdieping", "width": 2.5, "depth": 2})
    assert r.status_code == 200 and r.json()["id"] == "badkamer"
    assert client.post("/api/rooms", json={"name": "Badkamer"}).status_code == 400
    r = client.put("/api/rooms/badkamer", json={"name": "Grote badkamer", "width": 3,
                                                 "zones": [{"name": "Douche", "x": 0, "y": 0, "width": 1, "depth": 1}]})
    assert r.json()["id"] == "badkamer" and r.json()["name"] == "Grote badkamer" and r.json()["zones"][0]["name"] == "Douche"
    floors = client.get("/api/rooms").json()["floors"]
    assert {f["name"] for f in floors} == {"Begane grond", "Eerste verdieping"}
    # The layout persists across restarts.
    eng2 = Engine(cfg.model_copy(deep=True))
    assert eng2.cfg.room("badkamer").width == 3
    assert client.delete("/api/rooms/badkamer").status_code == 200
    assert cfg.room("badkamer") is None

    # The activity map accumulates data and suggests a seating area.
    rt = eng.rooms["woonkamer"]
    for _ in range(200):
        rt.activity.add(1.5, 3.0, "sitting", 1.0)
    act = client.get("/api/rooms/woonkamer/activity").json()
    assert act["nx"] > 0 and max(act["total"]) == 255
    sug = act["suggestions"][0]
    assert sug["posture"] == "sitting" and sug["x"] <= 1.5 <= sug["x"] + sug["width"]
    assert client.delete("/api/rooms/woonkamer/activity").status_code == 200
    assert client.get("/api/rooms/woonkamer/activity").json()["suggestions"] == []


def test_mqtt_removes_deleted_room_entities(house):
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, sim, t0 = house
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client, ha.connected = FakeClient(), True
    eng.layout_listeners.append(ha.republish)
    ha._publish_discovery()
    eng.upsert_room({"name": "Zolder", "floor": "Zolder", "width": 4, "depth": 4})
    assert any("/zolder_presence/config" in t and v for t, v in published.items())
    eng.delete_room("zolder")
    assert all(v == "" for t, v in published.items() if "/zolder_" in t)


# ---------------------------------------------------------------- privacy
def _freeze(p, x, y, posture="standing"):
    p.present, p.x, p.y, p.posture, p.target, p.until = True, x, y, posture, None, 1e12


def _privacy_run(tmp_path, person_xy, **room_extra):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "sources": {"simulator": {"enabled": True, "persons": 1}},
        "rooms": [{"name": "Kamer", "width": 5, "depth": 4, **room_extra}],
    })
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: None, seed=5, start=t0)
    p = sim.persons["kamer"][0]
    p.until = 1e12                       # Calibrate with the room empty.
    _run(cfg, sim, eng, t0, 30, calibrate_at=t0 + 3)
    _freeze(p, *person_xy)               # Then have someone stand still in one spot.
    states = _run(cfg, sim, eng, t0 + 30, 30)
    return [s["rooms"][0] for s in states[-60:]]   # Last 15 s


def test_person_in_excluded_strip_is_not_detected(tmp_path):
    # Someone near the left wall, such as a neighbor on the other side.
    rooms = _privacy_run(tmp_path, (0.3, 2.0), shared_walls=["left"], shared_wall_margin=1.0)
    assert all(not any(p["x"] < 1.0 for p in r["persons"]) for r in rooms)
    assert rooms[-1]["excluded_links"], "Links along the shared wall should be excluded"
    # The heatmap is zero throughout the strip.
    img = np.array(rooms[-1]["image"]["data"]).reshape(rooms[-1]["image"]["ny"], -1)
    assert img[:, :5].max() == 0


def test_person_outside_strip_still_detected(tmp_path):
    rooms = _privacy_run(tmp_path, (3.0, 2.0), shared_walls=["left"], shared_wall_margin=1.0)
    hits = [r for r in rooms if any(abs(p["x"] - 3.0) < 1.0 and abs(p["y"] - 2.0) < 1.0 for p in r["persons"])]
    assert len(hits) > 0.7 * len(rooms)


def test_exclude_zone_via_api(house):
    from fastapi.testclient import TestClient
    from wifisense.web import Hub, create_app
    cfg, eng, sim, t0 = house
    client = TestClient(create_app(eng, Hub()))
    r = client.put("/api/rooms/woonkamer", json={"shared_walls": ["top"], "shared_wall_margin": 0.5,
                                                  "exclude_zones": [{"name": "buren", "x": 4, "y": 0, "width": 1, "depth": 4}]})
    assert r.status_code == 200
    room = cfg.room("woonkamer")
    assert room.is_excluded(2.0, 0.2) and room.is_excluded(4.5, 3.0) and not room.is_excluded(2.0, 2.0)
    assert client.put("/api/rooms/woonkamer", json={"shared_walls": ["noord"]}).status_code == 400


def test_layout_warnings(house):
    cfg, eng, sim, t0 = house
    eng.upsert_room({"shared_walls": ["left"]}, "woonkamer")
    eng.upsert_room({"width": 4.0}, "woonkamer")      # Nodes at x=5 are now outside the room.
    _run(cfg, sim, eng, t0, 2)
    w = next(r for r in eng.state["rooms"] if r["id"] == "woonkamer")["warnings"]
    assert any("outside the room" in m for m in w)
    assert any("shared wall" in m for m in w)
    cfg.language = "nl"
    _run(cfg, sim, eng, t0 + 2, 1)
    w = next(r for r in eng.state["rooms"] if r["id"] == "woonkamer")["warnings"]
    assert any("buiten de ruimte" in m for m in w)


# ------------------------------------------------- room shapes and floors
def test_l_shaped_room_from_boxes(house):
    from fastapi.testclient import TestClient
    from wifisense.web import Hub, create_app
    cfg, eng, sim, t0 = house
    c = TestClient(create_app(eng, Hub()))
    # L-shaped floor plan starting at (10, 2), with a 6x3 top and a 3x3 bottom left.
    r = c.post("/api/rooms/from-boxes", json={"name": "Hal", "floor": "Begane grond", "boxes": [
        {"x": 10, "y": 2, "width": 6, "depth": 3}, {"x": 10, "y": 5, "width": 3, "depth": 3}]})
    assert r.status_code == 200, r.text
    room = r.json()
    assert (room["plan_x"], room["plan_y"], room["width"], room["depth"]) == (10, 2, 6, 6)
    hal = cfg.room("hal")
    assert hal.contains(1, 1) and hal.contains(1, 5) and not hal.contains(5, 5)   # The cutout
    # One rectangle covering the entire room needs no explicit areas.
    r = c.put("/api/rooms/hal/shape", json={"boxes": [{"x": 10, "y": 2, "width": 6, "depth": 6}]})
    assert r.json()["areas"] == []


def test_shape_change_keeps_nodes_in_place(house):
    cfg, eng, sim, t0 = house
    room = cfg.room("woonkamer")
    n0 = room.nodes[0]
    abs_before = (room.plan_x + n0.x, room.plan_y + n0.y)
    # Expanding left and up moves the origin and shifts the room-local node coordinates.
    eng.set_room_shape("woonkamer", [{"x": room.plan_x - 1, "y": room.plan_y - 1,
                                      "width": room.width + 1, "depth": room.depth + 1}])
    room = cfg.room("woonkamer")
    n0 = room.nodes[0]
    assert (room.plan_x + n0.x, room.plan_y + n0.y) == pytest.approx(abs_before)


def test_no_detection_outside_room_shape(tmp_path):
    # The person stands in the missing bottom-right quadrant of a 5x4 L-shaped room.
    rooms = _privacy_run(tmp_path, (4.0, 3.2), areas=[{"x": 0, "y": 0, "width": 5, "depth": 2.5},
                                                      {"x": 0, "y": 2.5, "width": 2.5, "depth": 1.5}])
    assert all(not any(p["x"] > 2.6 and p["y"] > 2.6 for p in r["persons"]) for r in rooms)


def test_floor_crud(house):
    from fastapi.testclient import TestClient
    from wifisense.web import Hub, create_app
    cfg, eng, sim, t0 = house
    c = TestClient(create_app(eng, Hub()))
    r = c.post("/api/floors", json={"name": "Zolder"})
    assert r.status_code == 200 and r.json()["level"] == 2
    assert c.post("/api/floors", json={"name": "Zolder"}).status_code == 400
    assert c.post("/api/floors", json={"name": "Kelder", "level": -1}).json()["level"] == -1
    assert [f["name"] for f in c.get("/api/floors").json()][0] == "Kelder"
    # Renaming a floor updates its rooms.
    c.put("/api/floors/eerste_verdieping", json={"name": "1e verdieping"})
    assert cfg.room("slaapkamer").floor == "1e verdieping"
    assert c.delete("/api/floors/eerste_verdieping").status_code == 400   # Still contains a room
    assert c.delete("/api/floors/zolder").status_code == 200
    # The empty floor persists after a room update.
    c.post("/api/floors", json={"name": "Zolder"})
    eng.upsert_room({"width": 5.5}, "woonkamer")
    assert "Zolder" in [f.name for f in cfg.floors]


def test_language_and_legacy_posture_labels(house, tmp_path):
    import json as _j
    from wifisense.mqtt_ha import HomeAssistantMqtt
    from wifisense.posture import PostureModel
    cfg, eng, sim, t0 = house
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    for lang, word in (("en", "Presence"), ("nl", "Aanwezigheid")):
        cfg.language = lang
        ha = HomeAssistantMqtt(cfg, lambda *a: None)
        ha.client, ha.connected = FakeClient(), True
        ha._publish_discovery()
        payload = _j.loads(next(v for k, v in published.items() if k.endswith("/woonkamer_presence/config")))
        assert payload["name"] == word and payload["unique_id"].endswith("woonkamer_presence")
    # Legacy Dutch training labels are migrated.
    f = tmp_path / "samples.json"
    f.write_text(_j.dumps({"samples": [{"label": "zittend", "x": [0] * 7}, {"label": "staand", "x": [1] * 7}]}))
    assert PostureModel(f).counts() == {"sitting": 1, "standing": 1}


# -------------------------------------------------------------- breathing
def _breathing_run(tmp_path, posture=None, bpm=15.0, seconds=60):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "sources": {"simulator": {"enabled": True, "persons": 1}},
        "rooms": [{"name": "Kamer", "width": 5, "depth": 4}],
    })
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: None, seed=11, start=t0)
    p = sim.persons["kamer"][0]
    p.until = 1e12
    _run(cfg, sim, eng, t0, 30, calibrate_at=t0 + 3)       # empty room, calibrate
    if posture:
        _freeze(p, 2.5, 2.0, posture)
        p.breathing_bpm = bpm
    states = _run(cfg, sim, eng, t0 + 30, seconds)
    return [s["rooms"][0] for s in states]


def test_breathing_rate_of_still_person(tmp_path):
    rooms = _breathing_run(tmp_path, "sitting", bpm=15.0)
    late = rooms[-40:]                                       # last 10 s
    rates = [r["breathing_bpm"] for r in late if r["breathing_bpm"] is not None]
    assert len(rates) > 0.8 * len(late)
    assert abs(float(np.median(rates)) - 15.0) <= 2.0
    assert all(r["presence"] for r in late)


def test_no_breathing_for_moving_person_or_empty_room(tmp_path):
    moving = _breathing_run(tmp_path / "a", "walking")[-40:]
    assert sum(r["breathing_bpm"] is not None for r in moving) <= 0.1 * len(moving)
    empty = _breathing_run(tmp_path / "b", None)[-40:]
    assert all(r["breathing_bpm"] is None for r in empty)
    assert not any(r["presence"] for r in empty)


def test_breathing_in_home_assistant(house):
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, sim, t0 = house
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client, ha.connected = FakeClient(), True
    ha._publish_discovery()
    conf = json.loads(next(v for k, v in published.items() if k.endswith("/woonkamer_breathing_rate/config")))
    assert conf["unit_of_measurement"] == "breaths/min"
    _run(cfg, sim, eng, t0, 3)
    ha.publish(eng.state)
    assert "breathing_bpm" in json.loads(published["wifisense/room/woonkamer/state"])


# ------------------------------------------------------------------ falls
def _fall_setup(seed=2):
    from wifisense.evaluate import _advance, _sim_house
    cfg, eng, sim, t = _sim_house(1, seed, fall_detection=True)
    p = sim.persons["kamer"][0]
    p.until = t + 1e12
    t = _advance(cfg, eng, sim, t, 3)
    eng.start_calibration(20)
    t = _advance(cfg, eng, sim, t, 25)
    p.present, p.x, p.y = True, 3.0, 1.2
    p._new_target(t, 5, 4)
    p.target, p.until = (3.6, 1.4), 0
    t = _advance(cfg, eng, sim, t, 8)
    return cfg, eng, sim, p, t, _advance


def test_fall_is_detected_and_published_once():
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, sim, p, t, advance = _fall_setup()
    p.posture, p.target = "walking", (4.2, 1.6)   # still walking when it happens
    p.fall(t)
    t = advance(cfg, eng, sim, t, cfg.detection.fall_confirm_s + 10)
    room = eng.state["rooms"][0]
    assert room["possible_fall"] and room["fall"]["event_id"] == 1

    events = []

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            if topic.endswith("/event"):
                events.append(json.loads(payload))

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client, ha.connected = FakeClient(), True
    ha.publish(eng.state)
    ha.publish(eng.state)
    assert len(events) == 1 and events[0]["type"] == "fall"

    eng.reset_fall("kamer")
    advance(cfg, eng, sim, t, 1)
    assert not eng.state["rooms"][0]["possible_fall"]


@pytest.mark.parametrize("spot", [(1.2, 3.3), (3.5, 1.2)], ids=["on-couch", "on-floor-slowly"])
def test_lying_down_deliberately_is_not_a_fall(spot):
    cfg, eng, sim, p, t, advance = _fall_setup(seed=4)
    p.x, p.y, p.target = spot[0], spot[1], None
    # sit first, then lie down - the normal way to lie down
    p.posture, p.next_posture, p.transition_until, p.until = "sitting", "lying", t + 4, 1e12
    t = advance(cfg, eng, sim, t, cfg.detection.fall_confirm_s + 15)
    assert eng.state["rooms"][0]["fall_events"] == 0


def test_fall_detection_is_opt_in(house):
    cfg, eng, sim, t0 = house
    assert cfg.detection.fall_detection is False
    from wifisense.mqtt_ha import HomeAssistantMqtt
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client, ha.connected = FakeClient(), True
    ha._publish_discovery()
    assert not any("possible_fall" in k for k in published)


# ------------------------------------------------------------------ sleep
class _FakeTrack:
    def __init__(self, posture="lying", motion=0.0, breathing=None):
        self.posture, self.motion, self.breathing_bpm = posture, motion, breathing


def test_sleep_state_machine():
    from wifisense.sleep import ENTER_S, LEAVE_S, BedState, update
    s, wall = BedState(), 1_800_000_000.0
    t = 0.0
    for _ in range(int(ENTER_S) + 2):                       # lying in bed for > ENTER_S
        t += 1
        update(s, t, 1.0, wall + t, [_FakeTrack(breathing=14.0)], True, None)
    assert s.in_bed and s.breathing_bpm == 14.0
    for _ in range(90):                                     # tossing and turning
        t += 1
        update(s, t, 1.0, wall + t, [_FakeTrack(motion=3.0)], True, None)
    assert s.restlessness > 50
    for _ in range(60):                                     # out of sight, room still breathing
        t += 1
        update(s, t, 1.0, wall + t, [], True, 13.0)
    assert s.in_bed, "a still sleeper that drops out of tracking stays in bed"
    for _ in range(int(LEAVE_S) + 2):                       # really gone
        t += 1
        update(s, t, 1.0, wall + t, [], False, None)
    assert not s.in_bed and s.out_of_bed_count == 1
    update(s, t + 1, 1.0, wall + 24 * 3600, [], False, None)  # next evening
    assert s.out_of_bed_count == 0


def test_sleep_in_bed_zone_with_simulator(tmp_path):
    from wifisense.evaluate import _advance, _sim_house
    cfg, eng, sim, t = _sim_house(1, 6)
    cfg.rooms[0].zones.append(Zone(name="Bed", x=2.8, y=0.4, width=1.8, depth=2.0, bed=True))
    p = sim.persons["kamer"][0]
    p.until = t + 1e12
    t = _advance(cfg, eng, sim, t, 3)
    eng.start_calibration(20)
    t = _advance(cfg, eng, sim, t, 25)
    _freeze(p, 3.7, 1.4, "lying")
    t = _advance(cfg, eng, sim, t, 45)
    bed = next(z for z in eng.state["rooms"][0]["zones"] if z["name"] == "Bed")
    assert bed["bed"] and bed["allow_lying"] and bed["sleep"]["in_bed"]
    p.present = False                                        # leaves the room
    t = _advance(cfg, eng, sim, t, 45)
    bed = next(z for z in eng.state["rooms"][0]["zones"] if z["name"] == "Bed")
    assert not bed["sleep"]["in_bed"] and bed["sleep"]["out_of_bed_count"] == 1


def test_sleep_entities_in_home_assistant(house):
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, sim, t0 = house
    cfg.room("woonkamer").zones.append(Zone(name="Bed", x=0, y=0, width=2, depth=2, bed=True))
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client, ha.connected = FakeClient(), True
    ha._publish_discovery()
    keys = [k for k in published if "/woonkamer_zone_bed_" in k]
    assert {k.split("/")[-2] for k in keys} >= {"woonkamer_zone_bed_in_bed", "woonkamer_zone_bed_restlessness",
                                                "woonkamer_zone_bed_breathing", "woonkamer_zone_bed_out_of_bed"}


# ------------------------------------------------------------- body class
class _F:
    def __init__(self, high_rel, mid_rel, motion=0.0):
        self.high_rel, self.mid_rel, self.motion, self.has_height, self.static = high_rel, mid_rel, motion, True, 3.0


def test_body_class_votes():
    from wifisense.bodyclass import BodyVotes
    adult = BodyVotes()
    for _ in range(10):
        adult.add(_F(1.0, 1.0, motion=5.0), "walking")
    assert adult.decide()[0] == "adult"
    for _ in range(200):                      # lies down afterwards: only low links
        adult.add(_F(0.05, 0.1), "lying")
    assert adult.decide()[0] == "adult", "a person never turns into a pet"
    assert adult.counts_as_person("adult")

    child = BodyVotes()
    for _ in range(10):
        child.add(_F(0.3, 0.9, motion=4.0), "walking")
    assert child.decide()[0] == "child"

    pet = BodyVotes()
    for _ in range(3):
        pet.add(_F(0.02, 0.05), "standing")
    assert pet.decide()[0] == "unknown" and not pet.counts_as_person("unknown")
    for _ in range(20):
        pet.add(_F(0.02, 0.05), "standing", speed=0.8)
    assert pet.decide()[0] == "pet" and not pet.counts_as_person("pet")


@pytest.mark.parametrize("kind", ["adult", "pet"])
def test_body_class_in_simulator(tmp_path, kind):
    from wifisense.evaluate import _advance
    sc = {"enabled": True, "persons": int(kind == "adult"), "pets": int(kind == "pet")}
    cfg = Config.model_validate({"data_dir": str(tmp_path), "sources": {"simulator": sc},
                                 "rooms": [{"name": "Kamer", "width": 5, "depth": 4}]})
    prepare_config(cfg)
    eng = Engine(cfg)
    t = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: None, seed=2, start=t)
    t = _advance(cfg, eng, sim, t, 3)
    eng.start_calibration(25)
    t = _advance(cfg, eng, sim, t, 40)
    seen = collections.Counter()
    present = []

    def watch(now, st):
        room = st["rooms"][0]
        present.append(room["presence"])
        for q in room["persons"]:
            seen[q["body_class"]] += 1
    _advance(cfg, eng, sim, t, 120, watch)
    if kind == "adult":
        assert seen["adult"] > 0 and seen["pet"] == 0 and seen["child"] == 0
    else:
        assert seen["pet"] > 0 and seen["adult"] == 0
        assert sum(present) < 0.35 * len(present), "a pet alone should mostly not count as someone home"
        assert eng.state["rooms"][0]["count"] == 0 or not eng.state["rooms"][0]["presence"]


def test_body_class_in_home_assistant(house):
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, sim, t0 = house
    published = {}

    class FakeClient:
        def publish(self, topic, payload=None, retain=False):
            published[topic] = payload

    ha = HomeAssistantMqtt(cfg, lambda *a: None)
    ha.client, ha.connected = FakeClient(), True
    ha._publish_discovery()
    for cls in ("adults", "children", "pets"):
        assert any(k.endswith(f"/woonkamer_{cls}/config") for k in published)
    _run(cfg, sim, eng, t0, 3)
    ha.publish(eng.state)
    payload = json.loads(published["wifisense/room/woonkamer/state"])
    assert {"adults", "children", "pets"} <= set(payload)


def test_body_memory_keeps_class_for_returning_track():
    from wifisense.bodyclass import BodyMemory, BodyVotes
    mem = BodyMemory()
    mem.remember(2.0, 2.0, "adult", 0.9, now=100.0)
    assert mem.recall(2.5, 2.3, now=200.0)["cls"] == "adult"
    assert mem.recall(4.5, 2.0, now=200.0) is None            # elsewhere in the room
    assert mem.recall(2.0, 2.0, now=100.0 + 601) is None      # too old
    v = BodyVotes()
    BodyMemory.seed(v, "child")
    assert v.decide()[0] == "child"
    mem.remember(1.0, 1.0, "pet", 0.95, now=10.0)
    mem.clear()
    assert mem.recall(1.0, 1.0, now=11.0) is None


# ------------------------------------------------------------ performance
def test_low_performance_profile_defaults():
    cfg = Config.model_validate({"performance": "low", "rooms": [{"name": "A"}, {"name": "B", "cell_size": 0.2}],
                                 "detection": {"tick_hz": 3.0}})
    assert cfg.detection.tick_hz == 3.0                  # explicit setting wins
    assert cfg.detection.breathing_interval_s == 3.0
    assert cfg.room("a").cell_size == 0.3 and cfg.room("b").cell_size == 0.2
    assert Config.model_validate({}).detection.tick_hz == 4.0


def test_bench_smoke():
    from wifisense.bench import run
    r = run(rooms=1, nodes=4, duration=8, people=1, profile=False)
    assert r["packets_per_s"] > 0 and r["cpu_percent_of_one_core"] > 0 and r["peak_rss_mb"] > 0


# -------------------------------------------------------------- floor mode
def _floor_house(tmp_path, seed=1):
    from wifisense.evaluate import _advance
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "sources": {"simulator": {"enabled": True, "persons": 1, "floor_mode": True}},
                                 "rooms": [{"name": "Bedroom", "floor": "Upstairs", "width": 4, "depth": 3.5}]})
    prepare_config(cfg)
    eng = Engine(cfg)
    t = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: eng.sim_truth.__setitem__(r, p), seed=seed, start=t)
    t = _advance(cfg, eng, sim, t, 3)
    eng.start_calibration(25)
    t = _advance(cfg, eng, sim, t, 40)
    return cfg, eng, sim, t, _advance


def test_floor_mode_senses_rooms_without_own_nodes(tmp_path):
    cfg, eng, sim, t, advance = _floor_house(tmp_path)
    assert cfg.room("bedroom").nodes == [] and len(cfg.floors[0].nodes) == 4
    p = sim.persons["bedroom"][0]
    _freeze(p, 2.0, 1.8, "standing")
    t = advance(cfg, eng, sim, t, 30)
    room = eng.state["rooms"][0]
    assert room["presence"] and room["count"] == 1
    assert min(np.hypot(q["x"] - 2.0, q["y"] - 1.8) for q in room["persons"]) < 1.0
    floor = eng.state["floors"][0]
    assert floor["floor_mode"] and len(floor["nodes"]) == 4


def test_floor_layout_api(tmp_path):
    from fastapi.testclient import TestClient
    from wifisense.web import Hub, create_app
    cfg = Config.model_validate({"data_dir": str(tmp_path), "rooms": [{"name": "A", "floor": "G"}]})
    eng = Engine(cfg)
    c = TestClient(create_app(eng, Hub()))
    nodes = [{"id": "n1", "mac": "aa:00:00:00:00:01", "x": 0, "y": 0, "z": 0.5},
             {"id": "n2", "mac": "aa:00:00:00:00:02", "x": 5, "y": 4, "z": 1.7}]
    assert c.put("/api/floors/g/layout", json={"nodes": nodes}).status_code == 200
    assert cfg.floor_virtual_room(cfg.floors[0]) is not None
    assert Engine(cfg.model_copy(deep=True)).cfg.floors[0].nodes[1].mac == "aa:00:00:00:00:02"
    assert c.put("/api/floors/nope/layout", json={"nodes": nodes}).status_code == 400
