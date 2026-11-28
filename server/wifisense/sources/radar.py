"""Optional mmWave radar per room, read from Home Assistant / ESPHome over MQTT.

A radar (HLK-LD2410, HLK-LD2450, Seeed MR60BHA2, ...) runs on an ESP with
ESPHome. We do not talk to the radar directly: we subscribe to the MQTT state
topics of its entities, either published by Home Assistant's `mqtt_statestream`
integration or by ESPHome's own MQTT client. See the README for both setups.

What the radar is used for:

1. Presence evidence. `RoomRuntime.process` treats "radar sees someone" as one
   more piece of presence evidence. It never creates tracks, and a radar target
   whose (estimated) position falls in an excluded area or outside the room is
   ignored, just like WiFi detections there.
2. Vital signs. Heart rate (and breathing rate) are shown only when a radar
   reports them. They are never derived from WiFi CSI.
3. Teacher mode (opt-in per room). When the radar sees exactly one person at a
   known distance and angle and WiFi tracks exactly one person near that spot,
   store the WiFi features with radar-derived labels (see `RadarTeacher`).
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..config import Config, Radar, Room, slug
from ..posture import LEGACY_LABELS, POSTURES, PostureModel

log = logging.getLogger(__name__)

TRUE_STATES = {"on", "true", "1", "detected", "home", "occupied", "yes"}
FALSE_STATES = {"off", "false", "0", "clear", "not_home", "not_occupied", "no"}
BOOL_FIELDS = {"presence"}
TEXT_FIELDS = {"posture"}
DISTANCE_SCALE = {"m": 1.0, "cm": 0.01, "mm": 0.001}


def parse_value(kind: str, payload: bytes | str):
    """Convert an MQTT state payload into a bool, float or posture label, or None
    when the entity is unavailable/unknown or the payload makes no sense."""
    text = payload.decode(errors="replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    text = text.strip().strip('"').strip()
    low = text.lower()
    if low in ("", "unavailable", "unknown", "none", "null"):
        return None
    if kind in BOOL_FIELDS:
        if low in TRUE_STATES:
            return True
        if low in FALSE_STATES:
            return False
        try:
            return float(low) > 0     # e.g. a target count used as presence
        except ValueError:
            return None
    if kind in TEXT_FIELDS:
        label = LEGACY_LABELS.get(low, low)
        return label if label in POSTURES else None
    try:
        v = float(text)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


@dataclass
class RadarReading:
    """Latest value per field with the time (radar store clock) it arrived."""

    values: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)

    def get(self, name: str):
        return self.values.get(name)

    def age(self, name: str, now: float) -> float:
        return now - self.updated[name] if name in self.updated else math.inf


class RadarStore:
    """Thread-safe latest state of every configured radar, keyed by room id."""

    def __init__(self, cfg: Config, clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.clock = clock
        self.lock = threading.Lock()
        self._readings: dict[str, RadarReading] = {}

    def topics(self) -> dict[str, list[tuple[str, str]]]:
        """Return {state topic: [(room id, field), ...]} for all rooms with a radar."""
        out: dict[str, list[tuple[str, str]]] = {}
        for room in self.cfg.rooms:
            if room.radar is None:
                continue
            for name, ent in room.radar.entities().items():
                out.setdefault(ent.topic(room.radar.statestream_prefix), []).append((room.id, name))
        return out

    def handle(self, topic: str, payload: bytes | str) -> bool:
        """Store a state message. Return whether the topic belongs to a radar."""
        targets = self.topics().get(topic)
        if not targets:
            return False
        now = self.clock()
        with self.lock:
            for room_id, name in targets:
                r = self._readings.setdefault(room_id, RadarReading())
                r.values[name] = parse_value(name, payload)
                r.updated[name] = now
        return True

    def reading(self, room_id: str) -> RadarReading:
        with self.lock:
            r = self._readings.get(room_id)
            return RadarReading(dict(r.values), dict(r.updated)) if r else RadarReading()


# ------------------------------------------------------------- geometry
def target_position(radar: Radar, reading: RadarReading,
                    assume_boresight: bool = False) -> tuple[float, float] | None:
    """Room-local (x, y) of the radar's target, or None if unknown.

    Needs a distance. Without an angle the target is only placed on the
    radar's centre line when `assume_boresight` is set (used for the privacy
    check of single-target radars such as the LD2410)."""
    dist = reading.get("distance")
    if dist is None:
        return None
    angle = reading.get("angle")
    if angle is None:
        if not assume_boresight:
            return None
        angle = 0.0
    d = max(0.0, dist) * DISTANCE_SCALE[radar.distance_unit]
    a = math.radians(radar.position.heading + angle)
    return radar.position.x + d * math.cos(a), radar.position.y + d * math.sin(a)


def presence_evidence(room: Room, reading: RadarReading) -> bool:
    """Return whether the radar is presence evidence for this room.

    Privacy comes first: when the radar reports a distance, its target is
    placed in the room (on the centre line if there is no angle) and ignored
    when that spot is excluded or outside the room."""
    if room.radar is None or reading.get("presence") is not True:
        return False
    count = reading.get("target_count")
    if count is not None and count < 1:
        return False
    pos = target_position(room.radar, reading, assume_boresight=True)
    return pos is None or not room.is_blocked(*pos)


def vitals(room: Room, reading: RadarReading, now: float) -> tuple[float | None, float | None]:
    """Return (heart rate, breathing rate) from the radar, or None when unknown,
    stale, or the radar says nobody is there."""
    if room.radar is None or reading.get("presence") is False:
        return None, None
    timeout = room.radar.vitals_timeout_s

    def fresh(name: str) -> float | None:
        v = reading.get(name)
        return round(v, 1) if v is not None and v > 0 and reading.age(name, now) <= timeout else None
    return fresh("heart_rate"), fresh("breathing")


# --------------------------------------------------------------- teacher
class RadarTeacher:
    """Turn radar observations into training data for the WiFi model.

    Each sample is taken only when, in one room with `radar.teacher: true`:
    the radar reports presence and (if it has a target counter) exactly one
    target, at a known distance *and* angle, in a non-excluded spot; WiFi
    tracks exactly one person within `teacher_match_m` of it. At most one
    sample per `teacher_interval_s`.

    Labels come from the radar only:
    - `posture_entity`, when the radar (or an HA template) reports a posture;
    - otherwise "walking" when the radar target itself moves faster than
      `WALK_SPEED` m/s (from successive radar positions);
    - otherwise no posture label: common radars (LD2410/LD2450) cannot tell
      standing from sitting or lying, so we do not guess.

    Every sample is stored as a position sample (WiFi position, radar position
    and the WiFi posture features) in `radar_samples.json`; that is how the
    position error of WiFi tracking can be measured. Samples with a posture
    label are also added to the kNN posture model (`PostureModel.add`)."""

    WALK_SPEED = 0.35          # m/s, same threshold the posture heuristic uses
    SPEED_WINDOW_S = 2.0
    MAX_SAMPLES = 5000

    def __init__(self, path: Path):
        self.path = path
        self.samples: list[dict] = []
        self._last: dict[str, float] = {}
        self._trail: dict[str, deque] = {}
        self.load()

    def load(self) -> None:
        if self.path.exists():
            try:
                self.samples = list(json.loads(self.path.read_text()).get("samples", []))
            except (ValueError, AttributeError):
                self.samples = []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"samples": self.samples[-self.MAX_SAMPLES:]}))

    def radar_speed(self, room_id: str, pos: tuple[float, float], now: float) -> float:
        trail = self._trail.setdefault(room_id, deque())
        trail.append((now, pos))
        while trail and now - trail[0][0] > self.SPEED_WINDOW_S:
            trail.popleft()
        t0, p0 = trail[0]
        return math.hypot(pos[0] - p0[0], pos[1] - p0[1]) / (now - t0) if now - t0 >= 0.5 else 0.0

    def step(self, room: Room, reading: RadarReading, tracks: list, model: PostureModel,
             now: float) -> dict | None:
        """Store a sample when the conditions hold; return it, or None."""
        radar = room.radar
        if radar is None or not radar.teacher:
            return None
        pos = target_position(radar, reading) if reading.get("presence") is True else None
        if pos is None:
            self._trail.pop(room.id, None)
            return None
        speed = self.radar_speed(room.id, pos, now)
        count = reading.get("target_count")
        if (count is not None and round(count) != 1) or room.is_blocked(*pos):
            return None
        if len(tracks) != 1 or tracks[0].pf is None:
            return None
        if now - self._last.get(room.id, -math.inf) < radar.teacher_interval_s:
            return None
        t = tracks[0]
        error = math.hypot(t.x - pos[0], t.y - pos[1])
        if error > radar.teacher_match_m:
            return None
        label = reading.get("posture") or ("walking" if speed >= self.WALK_SPEED else None)
        self._last[room.id] = now
        sample = {"room": room.id, "label": label, "wifi": [round(t.x, 3), round(t.y, 3)],
                  "radar": [round(pos[0], 3), round(pos[1], 3)], "error_m": round(error, 3),
                  "x": [round(v, 5) for v in t.pf.vector().tolist()]}
        self.samples.append(sample)
        del self.samples[:-self.MAX_SAMPLES]
        if label:
            model.add(label, t.pf)
            model.save()
        try:
            self.save()
        except OSError as e:
            log.warning("Could not save radar samples: %s", e)
        return sample

    def summary(self, room_id: str) -> dict:
        mine = [s for s in self.samples if s.get("room") == room_id]
        errors = sorted(s["error_m"] for s in mine if "error_m" in s)
        return {"samples": len(mine), "labelled": sum(1 for s in mine if s.get("label")),
                "median_error_m": errors[len(errors) // 2] if errors else None}


# ------------------------------------------------------------------ MQTT
class RadarMqtt:
    """Subscribe to the radar state topics on the broker from `cfg.mqtt`."""

    def __init__(self, cfg: Config, store: RadarStore):
        import paho.mqtt.client as mqtt

        self.cfg = cfg.mqtt
        self.store = store
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=f"{slug(self.cfg.base_topic)}-radar")
        if self.cfg.username:
            self.client.username_pw_set(self.cfg.username, self.cfg.password)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect
        self.connected = False
        self._subscribed: set[str] = set()

    def start(self) -> None:
        self.client.connect_async(self.cfg.host, int(self.cfg.port), keepalive=30)
        self.client.loop_start()
        log.info("Radar: subscribing to %d state topics on %s:%s",
                 len(self.store.topics()), self.cfg.host, self.cfg.port)

    def stop(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()

    def resubscribe(self) -> None:
        """Follow radar config changes (layout listener)."""
        if not self.connected:
            return
        wanted = set(self.store.topics())
        for topic in self._subscribed - wanted:
            self.client.unsubscribe(topic)
        for topic in wanted - self._subscribed:
            self.client.subscribe(topic)
        self._subscribed = wanted

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            log.error("Radar: MQTT connection refused: %s", reason_code)
            return
        self.connected = True
        self._subscribed = set()
        self.resubscribe()

    def _on_message(self, client, userdata, msg) -> None:
        try:
            self.store.handle(msg.topic, msg.payload)
        except Exception as e:  # noqa: BLE001
            log.warning("Radar message on %s failed: %s", msg.topic, e)

    def _on_disconnect(self, *args) -> None:
        self.connected = False
