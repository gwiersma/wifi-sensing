"""mmWave radar as an optional source (#15): config, fusion, vitals, teacher."""
import json
import math
from types import SimpleNamespace

import pytest

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.posture import PostureFeatures, PostureModel
from wifisense.sources.radar import RadarMqtt, RadarReading, RadarTeacher, parse_value, target_position
from wifisense.sources.simulator import Simulator, prepare_config

RADAR = {
    "presence_entity": "binary_sensor.radar_presence",
    "distance_entity": {"entity": "sensor.radar_distance",
                        "state_topic": "radar-kamer/sensor/target_distance/state"},
    "angle_entity": "sensor.radar_angle",
    "target_count_entity": "sensor.radar_targets",
    "posture_entity": "sensor.radar_posture",
    "heart_rate_entity": "sensor.radar_heart_rate",
    "breathing_entity": "sensor.radar_breathing",
    # On the top wall in the middle, facing into the room (+y).
    "position": {"x": 2.5, "y": 0.0, "z": 1.2, "heading": 90},
}


class Msg:
    def __init__(self, topic, payload):
        self.topic, self.payload = topic, payload


class FakeClient:
    def __init__(self):
        self.published, self.subscribed = {}, []

    def publish(self, topic, payload=None, retain=False):
        self.published[topic] = payload

    def subscribe(self, topic):
        self.subscribed.append(topic)

    def unsubscribe(self, topic):
        self.subscribed.remove(topic)


def _engine(tmp_path, **room_extra):
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Kamer", "width": 5, "depth": 4, "radar": RADAR, **room_extra},
                  {"name": "Gang", "width": 2, "depth": 4}],
    })
    eng = Engine(cfg)
    clock = SimpleNamespace(t=0.0)
    eng.radar.clock = lambda: clock.t
    return cfg, eng, clock


def _feed(eng, **values):
    """Deliver radar values as MQTT messages through the real subscriber."""
    rm = RadarMqtt(eng.cfg, eng.radar)
    topics = {name: e.topic("homeassistant") for name, e in eng.cfg.room("kamer").radar.entities().items()}
    for name, v in values.items():
        rm._on_message(None, None, Msg(topics[name], str(v).encode()))


# ------------------------------------------------------------------ config
def test_radar_config_parsing_and_topics():
    cfg = Config.model_validate({"rooms": [{"name": "Kamer", "radar": RADAR}, {"name": "Gang"}]})
    radar = cfg.room("kamer").radar
    assert cfg.room("gang").radar is None                    # Optional, backward compatible
    assert radar.presence_entity.topic(radar.statestream_prefix) == \
        "homeassistant/binary_sensor/radar_presence/state"    # HA mqtt_statestream layout
    assert radar.distance_entity.topic("homeassistant") == "radar-kamer/sensor/target_distance/state"
    assert radar.position.heading == 90 and radar.distance_unit == "cm" and radar.teacher is False
    assert set(radar.entities()) == {"presence", "distance", "angle", "target_count", "posture",
                                     "heart_rate", "breathing"}
    # Round trip through layout.json (model_dump) keeps the radar.
    again = Config.model_validate({"rooms": [r.model_dump() for r in cfg.rooms]})
    assert again.room("kamer").radar == radar
    minimal = Config.model_validate({"rooms": [{"name": "A", "radar": {
        "presence_entity": {"state_topic": "esp/binary_sensor/presence/state"}}}]})
    assert minimal.rooms[0].radar.presence_entity.topic("x") == "esp/binary_sensor/presence/state"
    with pytest.raises(ValueError, match="domain.object_id"):
        Config.model_validate({"rooms": [{"name": "A", "radar": {"presence_entity": "presence"}}]})


def test_parse_values():
    assert parse_value("presence", b"ON") is True and parse_value("presence", b"off") is False
    assert parse_value("presence", b"unavailable") is None
    assert parse_value("heart_rate", b"72.5") == 72.5 and parse_value("heart_rate", b"unknown") is None
    assert parse_value("posture", b"Sitting") == "sitting" and parse_value("posture", b"zittend") == "sitting"
    assert parse_value("posture", b"dancing") is None


def test_layout_json_keeps_radar_from_config(tmp_path):
    cfg, eng, _ = _engine(tmp_path)
    eng.upsert_room({"width": 5.5}, "kamer")         # Writes layout.json with the radar.
    data = json.loads((tmp_path / "layout.json").read_text())
    for r in data["rooms"]:
        r.pop("radar", None)                         # Older layout.json without radars
    (tmp_path / "layout.json").write_text(json.dumps(data))
    cfg2 = Config.model_validate({"data_dir": str(tmp_path), "rooms": [{"name": "Kamer", "radar": RADAR}]})
    assert Engine(cfg2).cfg.room("kamer").radar is not None


def test_radar_mqtt_subscribes_to_state_topics(tmp_path):
    cfg, eng, _ = _engine(tmp_path)
    rm = RadarMqtt(cfg, eng.radar)
    rm.client = FakeClient()
    rm.connected = True
    rm.resubscribe()
    assert "homeassistant/binary_sensor/radar_presence/state" in rm.client.subscribed
    assert "radar-kamer/sensor/target_distance/state" in rm.client.subscribed
    eng.upsert_room({"radar": None}, "kamer")
    rm.resubscribe()
    assert rm.client.subscribed == []


# ------------------------------------------------------------------ fusion
def test_radar_keeps_room_present_without_creating_tracks(tmp_path):
    cfg, eng, _ = _engine(tmp_path)
    st = eng.tick(10.0)
    assert not st["rooms"][0]["presence"]
    _feed(eng, presence="on", distance=200, angle=0)
    for t in range(20, 80, 5):                       # Far longer than person_hold_s
        st = eng.tick(float(t))
        room = st["rooms"][0]
        assert room["presence"] and room["persons"] == [] and room["radar"]["evidence"]
    assert not st["rooms"][1]["presence"]            # Only the radar's own room
    _feed(eng, presence="off")
    st = eng.tick(80.0 + cfg.detection.person_hold_s + 1)
    assert not st["rooms"][0]["presence"]


def test_radar_presence_in_excluded_zone_is_ignored(tmp_path):
    # Shared top wall: the first 0.75 m in front of the radar is excluded.
    cfg, eng, _ = _engine(tmp_path, shared_walls=["top"])
    _feed(eng, presence="on", distance=50, angle=0)  # 0.5 m away: inside the strip
    assert not eng.tick(10.0)["rooms"][0]["presence"]
    _feed(eng, distance=900)                         # 9 m: outside the room (through the wall)
    assert not eng.tick(11.0)["rooms"][0]["presence"]
    _feed(eng, distance=200)                         # 2 m into the room: allowed
    assert eng.tick(12.0)["rooms"][0]["presence"]


def test_target_position_geometry():
    cfg = Config.model_validate({"rooms": [{"name": "K", "radar": RADAR}]})
    radar = cfg.rooms[0].radar
    r = RadarReading(values={"distance": 200.0, "angle": 30.0})
    x, y = target_position(radar, r)
    assert math.isclose(x, 2.5 + 2 * math.cos(math.radians(120))) and math.isclose(y, 2 * math.sin(math.radians(120)))
    assert target_position(radar, RadarReading(values={"distance": 200.0})) is None
    assert target_position(radar, RadarReading(values={"distance": 200.0}), assume_boresight=True) == \
        pytest.approx((2.5, 2.0))


# ------------------------------------------------------------- heart rate
def test_heart_rate_only_from_radar_in_state_and_mqtt(tmp_path):
    from wifisense.mqtt_ha import HomeAssistantMqtt
    cfg, eng, clock = _engine(tmp_path)
    _feed(eng, presence="on", heart_rate="64", breathing="14")
    st = eng.tick(10.0)
    kamer, gang = st["rooms"]
    assert kamer["heart_rate_bpm"] == 64 and kamer["heart_rate_source"] == "radar"
    assert kamer["radar"]["breathing_bpm"] == 14
    assert gang["heart_rate_bpm"] is None and gang["heart_rate_source"] is None and gang["radar"] is None

    for lang, name in (("en", "Heart rate (radar)"), ("nl", "Hartslag (radar)")):
        cfg.language = lang
        ha = HomeAssistantMqtt(cfg, lambda *a: None)
        ha.client, ha.connected = FakeClient(), True
        ha._publish_discovery()
        pub = ha.client.published
        conf = json.loads(next(v for k, v in pub.items() if k.endswith("/kamer_heart_rate/config")))
        assert conf["name"] == name and conf["unit_of_measurement"] == "bpm"
        assert any(k.endswith("/kamer_radar_breathing_rate/config") for k in pub)
        assert not any(k.endswith("/gang_heart_rate/config") for k in pub)   # No radar, no heart rate
    ha.publish(st)
    payload = json.loads(ha.client.published["wifisense/room/kamer/state"])
    assert payload["heart_rate_bpm"] == 64 and payload["heart_rate_source"] == "radar"
    assert payload["radar_breathing_bpm"] == 14
    assert json.loads(ha.client.published["wifisense/room/gang/state"])["heart_rate_bpm"] is None

    clock.t = 10_000.0                               # Stale vitals are hidden
    assert eng.tick(20.0)["rooms"][0]["heart_rate_bpm"] is None
    _feed(eng, heart_rate="70", presence="off")      # Nobody there: no heart rate either
    assert eng.tick(21.0)["rooms"][0]["heart_rate_bpm"] is None


# ---------------------------------------------------------------- teacher
def _track(x, y, motion=0.5):
    pf = PostureFeatures(motion=motion, static=2.0, low=1.0, high=0.5, speed=0.0, has_height=True)
    return SimpleNamespace(x=x, y=y, pf=pf)


def test_teacher_stores_labelled_and_position_samples(tmp_path):
    cfg = Config.model_validate({"rooms": [{"name": "Kamer", "width": 5, "depth": 4,
                                            "radar": {**RADAR, "teacher": True}}]})
    room = cfg.rooms[0]
    model = PostureModel(tmp_path / "posture_samples.json")
    teacher = RadarTeacher(tmp_path / "radar_samples.json")
    seen = {"presence": True, "distance": 200.0, "angle": 0.0, "target_count": 1.0}  # -> (2.5, 2.0)

    # Radar reports a posture: labelled sample into the kNN training.
    s = teacher.step(room, RadarReading(values={**seen, "posture": "sitting"}), [_track(2.6, 2.2)], model, 0.0)
    assert s["label"] == "sitting" and s["radar"] == [2.5, 2.0] and model.counts() == {"sitting": 1}
    assert json.loads((tmp_path / "posture_samples.json").read_text())["samples"][0]["label"] == "sitting"
    # Rate limited per room.
    assert teacher.step(room, RadarReading(values={**seen, "posture": "sitting"}), [_track(2.6, 2.2)], model, 1.0) is None
    # No posture from the radar and a still target: position-only sample, kNN untouched.
    s = teacher.step(room, RadarReading(values=seen), [_track(2.6, 2.2)], model, 10.0)
    assert s["label"] is None and model.counts() == {"sitting": 1}
    # Skipped: two radar targets, two WiFi tracks, WiFi track far away, no angle, excluded spot.
    for i, (vals, tracks) in enumerate([
            ({**seen, "target_count": 2.0}, [_track(2.5, 2.0)]),
            (seen, [_track(2.5, 2.0), _track(1.0, 1.0)]),
            (seen, [_track(0.5, 3.5)]),
            ({k: v for k, v in seen.items() if k != "angle"}, [_track(2.5, 2.0)])]):
        assert teacher.step(room, RadarReading(values=vals), tracks, model, 100.0 + 10 * i) is None
    room.shared_walls = ["top"]
    room.shared_wall_margin = 2.5
    assert teacher.step(room, RadarReading(values=seen), [_track(2.5, 2.0)], model, 200.0) is None
    room.shared_walls = []
    assert len(json.loads((tmp_path / "radar_samples.json").read_text())["samples"]) == 2
    assert teacher.summary("kamer") == {"samples": 2, "labelled": 1, "median_error_m": pytest.approx(0.224, abs=1e-3)}

    # A radar target that moves is labelled "walking" (from radar positions only).
    # The first steps see two WiFi tracks (skipped) but still build up the radar trail.
    for t, d in zip((300.0, 300.5, 301.0, 301.5, 302.0), (100, 150, 200, 250, 300)):
        tracks = [_track(2.5, d / 100)] + ([_track(0.5, 0.5)] if t < 302.0 else [])
        s = teacher.step(room, RadarReading(values={**seen, "distance": float(d)}), tracks, model, t)
    assert s["label"] == "walking" and model.counts()["walking"] == 1


def test_teacher_off_by_default(tmp_path):
    cfg = Config.model_validate({"rooms": [{"name": "Kamer", "radar": RADAR}]})
    teacher = RadarTeacher(tmp_path / "radar_samples.json")
    model = PostureModel(tmp_path / "p.json")
    r = RadarReading(values={"presence": True, "distance": 200.0, "angle": 0.0, "posture": "standing"})
    assert teacher.step(cfg.rooms[0], r, [_track(2.5, 2.0)], model, 0.0) is None
    assert model.counts() == {}


def test_teacher_end_to_end_with_simulated_wifi(tmp_path):
    """The radar sees the simulated person; the engine stores WiFi features with the radar's label."""
    cfg = Config.model_validate({
        "data_dir": str(tmp_path),
        "sources": {"simulator": {"enabled": True, "persons": 1}},
        "rooms": [{"name": "Kamer", "width": 5, "depth": 4, "radar": {**RADAR, "teacher": True}}],
    })
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: None, seed=5, start=t0)
    p = sim.persons["kamer"][0]
    p.until = 1e12
    t, dt, n = t0, 1 / 20, 0
    while t < t0 + 30:                               # Calibrate the empty room.
        t += dt
        n += 1
        sim.step(t, dt)
        if n == 60:
            eng.start_calibration(20)
        if n % 5 == 0:
            eng.tick(t)
    p.present, p.x, p.y, p.posture, p.target, p.until = True, 3.0, 2.5, "standing", None, 1e12
    # Radar on the top wall at (2.5, 0) facing +y: target at distance/angle of (3.0, 2.5).
    dist = math.hypot(0.5, 2.5) * 100
    angle = math.degrees(math.atan2(2.5, 0.5)) - 90
    _feed(eng, presence="on", distance=f"{dist:.1f}", angle=f"{angle:.2f}", target_count="1", posture="standing")
    while t < t0 + 70:
        t += dt
        n += 1
        sim.step(t, dt)
        if n % 5 == 0:
            st = eng.tick(t)
    summary = st["rooms"][0]["radar"]["teacher"]
    assert summary["samples"] >= 3 and summary["labelled"] == summary["samples"]
    assert summary["median_error_m"] < cfg.room("kamer").radar.teacher_match_m
    assert eng.posture.counts().get("standing", 0) == summary["labelled"]
    assert json.loads((tmp_path / "radar_samples.json").read_text())["samples"]
