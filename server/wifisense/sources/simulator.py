"""Simulate realistic CSI packets for a room with people.

Use the simulator to test the container, Home Assistant integration, and web
interface without hardware. Simulated and real ESP32 packets use the same
parser.
"""
from __future__ import annotations

import asyncio
import logging
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ..config import Config, Node
from ..protocol import (
    BREATH_MAX_ROWS, BREATH_TOP_K, FeatureSample, Sample, build_feature_packet, build_packet, parse_packet,
)

log = logging.getLogger(__name__)

N_SUB = 64
BREATH_DEPTH = 0.04   # relative amplitude modulation by breathing at full influence
NULL_SUB = {0, 1, 2, 3, 4, 5, 32, 59, 60, 61, 62, 63}

# Vertical body extent in meters and motion activity for each posture
BODY = {"walking": (0.0, 1.8, 1.0), "standing": (0.0, 1.8, 0.25),
        "sitting": (0.0, 1.25, 0.15), "lying": (0.3, 0.75, 0.06),
        # a fall: about a second of violent motion, then lying on the floor
        "falling": (0.0, 1.0, 3.0), "fallen": (0.0, 0.4, 0.06)}
# what the detector is expected to call each simulated state
TRUTH_POSTURE = {"falling": "lying", "fallen": "lying"}
# body kinds: height scale of the BODY ranges, and cross-section (how much of a
# link's Fresnel zone the body fills) relative to an adult
KIND_HEIGHT = {"adult": 1.0, "child": 0.68}       # child ~1.2 m standing
KIND_SIZE = {"adult": 1.0, "child": 0.7, "pet": 0.3}

NODE_LAYOUT = [
    # Alternate low nodes at outlet height and high nodes at shelf or cabinet height.
    ("low-1", 0.0, 0.0, 0.5),
    ("high-1", 1.0, 0.0, 1.7),
    ("low-2", 1.0, 0.5, 0.5),
    ("high-2", 1.0, 1.0, 1.7),
    ("low-3", 0.0, 1.0, 0.5),
    ("high-3", 0.0, 0.5, 1.7),
]

SIM_MAC_PREFIX = "02:51"

# Demo house for configurations without rooms with nodes
DEMO_ROOMS = [
    {"name": "Living room", "floor": "Ground floor", "width": 6.0, "depth": 4.5, "plan_x": 0, "plan_y": 0,
     "zones": [{"name": "Couch", "x": 0.3, "y": 2.8, "width": 2.5, "depth": 1.4}]},
    {"name": "Kitchen", "floor": "Ground floor", "width": 3.5, "depth": 4.5, "plan_x": 6.0, "plan_y": 0},
    {"name": "Bedroom", "floor": "First floor", "width": 4.0, "depth": 3.5, "plan_x": 0, "plan_y": 0,
     "zones": [{"name": "Bed", "x": 1.0, "y": 1.0, "width": 2.0, "depth": 1.6}]},
]


def default_nodes(width: float, depth: float, room_index: int = 0, prefix: str = "sim") -> list[Node]:
    return [Node(id=f"{prefix}-{i}", mac=f"{SIM_MAC_PREFIX}:{room_index:02x}:00:00:{j + 1:02x}",
                 x=fx * width, y=fy * depth, z=z)
            for j, (i, fx, fy, z) in enumerate(NODE_LAYOUT)]


def prepare_config(cfg: Config) -> None:
    """Fill in a demo house or simulated nodes where the configuration needs them."""
    if not cfg.rooms_configured:   # Use the demo house when no rooms are configured.
        demo = Config.model_validate({"rooms": DEMO_ROOMS})
        cfg.rooms, cfg.floors = demo.rooms, demo.floors
    if cfg.sources.simulator.floor_mode:
        # Floor mode: rooms get no nodes; each floor gets four nodes at its corners,
        # alternating low (0.5 m) and high (1.7 m).
        for fi, f in enumerate(cfg.floors):
            rooms = [r for r in cfg.rooms if r.floor == f.name]
            if not rooms or len(f.nodes) >= 2:
                continue
            w = max(r.plan_x + r.width for r in rooms)
            d = max(r.plan_y + r.depth for r in rooms)
            corners = [(0.0, 0.0, 0.5), (w, 0.0, 1.7), (w, d, 0.5), (0.0, d, 1.7)]
            f.nodes = [Node(id=f"{f.id}-{j + 1}", mac=f"{SIM_MAC_PREFIX}:f{fi:01x}:00:00:{j + 1:02x}", x=x, y=y, z=z)
                       for j, (x, y, z) in enumerate(corners)]
            for r in rooms:
                r.nodes = []
        return
    for i, r in enumerate(cfg.rooms):
        if not r.nodes:
            r.nodes = default_nodes(r.width, r.depth, i, prefix=r.id)


class _Shifted:
    """A simulated person seen in floor coordinates (room position + plan offset)."""

    def __init__(self, person, dx: float, dy: float):
        self._p, self._dx, self._dy = person, dx, dy

    def __getattr__(self, name):
        return getattr(self._p, name)

    @property
    def x(self) -> float:
        return self._p.x + self._dx

    @property
    def y(self) -> float:
        return self._p.y + self._dy


@dataclass
class SimPerson:
    id: int
    x: float
    y: float
    rng: np.random.Generator
    posture: str = "walking"
    target: tuple[float, float] | None = None
    until: float = 0.0
    present: bool = True
    phase: np.ndarray = field(default_factory=lambda: np.zeros(N_SUB))
    breathing_bpm: float = 15.0   # breathing rate while not walking
    kind: str = "adult"           # adult | child | pet
    pet_height: float = 0.35
    next_posture: str | None = None   # posture after a transition (e.g. sitting -> lying)
    transition_until: float = 0.0
    fall_time: float | None = None

    def body_range(self) -> tuple[float, float]:
        if self.kind == "pet":
            return 0.0, self.pet_height
        lo, hi, _ = BODY[self.posture]
        k = KIND_HEIGHT[self.kind]
        return lo * k, hi * k

    @property
    def truth_posture(self) -> str:
        return TRUTH_POSTURE.get(self.posture, self.posture)

    def fall(self, now: float) -> None:
        """Simulate a fall: ~0.8 s of violent motion, then lying still on the floor."""
        self.present, self.target, self.until = True, None, 1e12
        self.posture, self.next_posture, self.transition_until = "falling", "fallen", now + 0.8
        self.fall_time = now

    def step(self, dt: float, now: float, w: float, d: float) -> None:
        r = self.rng
        if not self.present:
            if now > self.until:
                self.present, self.x, self.y = True, 0.3, d / 2  # Enter through the door.
                self._new_target(now, w, d)
            return
        if self.next_posture and now >= self.transition_until:
            self.posture, self.next_posture = self.next_posture, None
        if self.posture == "walking" and self.target:
            tx, ty = self.target
            dx, dy = tx - self.x, ty - self.y
            dist = np.hypot(dx, dy)
            if dist < 0.1:
                if r.random() < (0.03 if self.kind == "pet" else 0.12):     # Leave the room.
                    self.present, self.until = False, now + r.uniform(10, 30)
                    return
                if self.kind == "pet":       # pets rest, or wander off again quickly
                    self.posture, self.until, self.target = "standing", now + r.uniform(3, 15), None
                    return
                self.posture = r.choice(["standing", "sitting", "sitting", "lying"])
                self.until = now + r.uniform(15, 45)
                if self.posture == "lying":
                    # people lie down slowly: sit first, then lie down
                    self.posture, self.next_posture = "sitting", "lying"
                    self.transition_until = now + r.uniform(3, 6)
                self.target = None
            else:
                v = 1.2 if self.kind == "pet" else 0.8
                self.x += dx / dist * min(v * dt, dist)
                self.y += dy / dist * min(v * dt, dist)
        elif now > self.until and self.next_posture is None:
            self._new_target(now, w, d)
        self.phase += r.normal(0, BODY[self.posture][2] * 0.8, N_SUB) * dt * 10

    def _new_target(self, now, w, d):
        self.posture = "walking"
        self.target = (self.rng.uniform(0.5, w - 0.5), self.rng.uniform(0.5, d - 0.5))


@dataclass
class _FeatureWindow:
    end: float
    duration: float
    valid_mask: np.ndarray | None = None
    variability: np.ndarray | None = None
    profiles: list[np.ndarray] = field(default_factory=list)
    rssis: list[float] = field(default_factory=list)
    breathing: deque[tuple[float, np.ndarray]] = field(default_factory=lambda: deque(maxlen=BREATH_MAX_ROWS))
    next_breath: float = 0.0

    def add(self, s: Sample) -> None:
        if self.valid_mask is None:
            self.valid_mask = s.amplitude > 1.0
        a = s.amplitude[self.valid_mask]
        profile = a / max(float(a.mean()), 1e-6)
        self.profiles.append(profile)
        self.rssis.append(s.rssi)
        if s.t >= self.next_breath - 1e-7:
            if not self.next_breath:
                self.next_breath = s.t
            while self.next_breath <= s.t + 1e-7:
                self.next_breath += 0.2
            self.breathing.append((max(self.end - s.t, 0.0), profile))

    def packet(self, tx: str, rx: str) -> bytes:
        p = np.stack(self.profiles)
        variance = p.var(axis=0)
        if self.variability is None:
            self.variability = variance.copy()
        else:
            self.variability += 0.05 * (variance - self.variability)
        if self.breathing:
            ages, rows = zip(*self.breathing)
            channels = np.argsort(-self.variability, kind="stable")[:BREATH_TOP_K]
            breathing = np.stack(rows)[:, channels]
        else:
            ages, channels, breathing = (), np.empty(0, int), np.empty((0, 0))
        sample = FeatureSample(
            tx, rx, self.end, False, self.duration, len(p), float(np.mean(self.rssis)),
            float(np.std(self.rssis)), self.valid_mask, p.mean(axis=0), variance,
            channels, np.array(ages), breathing,
        )
        self.end += self.duration
        self.profiles.clear()
        self.rssis.clear()
        self.breathing.clear()
        return build_feature_packet(sample)


class Simulator:
    """Simulate all rooms. People stay in their assigned rooms, occasionally
    leaving and returning."""

    def __init__(self, cfg: Config, sink: Callable[[Sample | FeatureSample], None],
                 truth: Callable[[str, list[dict]], None], seed: int = 1, start: float | None = None,
                 *, datagram_sink: Callable[[bytes, float], None] | None = None):
        self.cfg = cfg
        self.sink = sink
        self.datagram_sink = datagram_sink or self._receive
        self.truth = truth
        self.rng = np.random.default_rng(seed)
        start = time.monotonic() if start is None else start
        self.persons: dict[str, list[SimPerson]] = {r.id: [] for r in cfg.rooms}
        sc = cfg.sources.simulator
        kinds = ["adult"] * sc.persons + ["child"] * sc.children + ["pet"] * sc.pets
        for i in range(len(kinds)):
            room = cfg.rooms[i % len(cfg.rooms)]
            kind = kinds[i]
            p = SimPerson(i + 1, self.rng.uniform(1, room.width - 1), self.rng.uniform(1, room.depth - 1), self.rng,
                          kind=kind)
            p.breathing_bpm = float(self.rng.uniform(*{"adult": (10, 20), "child": (18, 28), "pet": (20, 40)}[kind]))
            p.pet_height = float(self.rng.uniform(0.25, 0.6))
            # Keep the room empty for the first ~30 s to establish the automatic baseline.
            p.present, p.until = False, start + 35 + 8 * len(self.persons[room.id])
            self.persons[room.id].append(p)
        self._feature_windows: dict[tuple[str, str], _FeatureWindow] = {}
        self._start = start
        self._profiles: dict[tuple[str, str], tuple[np.ndarray, float]] = {}

    def _base(self, tx: str, rx: str) -> tuple[np.ndarray, float]:
        key = (tx, rx)
        if key not in self._profiles:
            r = np.random.default_rng(zlib.crc32(f"{tx}{rx}".encode()))
            k = np.arange(N_SUB)
            prof = 22 + 7 * np.sin(k * r.uniform(0.05, 0.3) + r.uniform(0, 6)) \
                + 4 * np.sin(k * r.uniform(0.3, 0.9) + r.uniform(0, 6))
            prof[list(NULL_SUB)] = 0
            self._profiles[key] = (prof, r.uniform(-62, -45))
        return self._profiles[key]

    @staticmethod
    def _block(a: Node, b: Node, p: SimPerson) -> float:
        """Return how much person p blocks link a-b (0–1)."""
        ax, ay, bx, by = a.x, a.y, b.x, b.y
        dist = max(np.hypot(bx - ax, by - ay), 0.1)
        excess = np.hypot(p.x - ax, p.y - ay) + np.hypot(p.x - bx, p.y - by) - dist
        size = KIND_SIZE[p.kind]
        horiz = size * np.exp(-(excess / (0.25 * np.sqrt(size))) ** 2)
        lo, hi = p.body_range()
        # height of the link where it passes the person
        abx, aby = bx - ax, by - ay
        frac = min(1.0, max(0.0, ((p.x - ax) * abx + (p.y - ay) * aby) / max(abx * abx + aby * aby, 1e-9)))
        h = a.z + frac * (b.z - a.z)
        vert = 1.0 if lo <= h <= hi else float(np.exp(-((h - hi if h > hi else lo - h) / 0.2) ** 2))
        return float(horiz * vert)

    def sample(self, a: Node, b: Node, persons: list[SimPerson], now: float = 0.0, flags: int = 0) -> bytes:
        prof, rssi0 = self._base(a.mac, b.mac)
        r = self.rng
        amp = prof.copy()
        rssi = rssi0 + r.normal(0, 0.7)
        k = np.arange(N_SUB)
        for p in persons:
            if not p.present:
                continue
            bl = self._block(a, b, p)
            # Include a small multipath effect off the direct path.
            near = 0.15 * np.exp(-np.hypot(p.x - (a.x + b.x) / 2, p.y - (a.y + b.y) / 2) / 1.5)
            infl = bl + near
            if infl < 1e-3:
                continue
            act = BODY[p.posture][2] * (1.5 if p.kind == "pet" else 1.0)
            pattern = np.sin(k * 0.21 + p.x * 3.1 + p.y * 2.3 + (p.id * 1.7))
            infl *= KIND_SIZE[p.kind] if bl < 1e-3 else 1.0
            amp *= 1 + 0.22 * infl * pattern + 0.35 * infl * act * np.sin(p.phase)
            if p.posture not in ("walking", "falling"):
                # Chest motion (~5 mm) changes path lengths slightly; each subcarrier
                # sees it with its own sign and strength.
                breath = np.sin(2 * np.pi * p.breathing_bpm / 60.0 * now + p.id)
                amp *= 1 + BREATH_DEPTH * infl * breath * np.cos(k * 0.37 + p.id * 2.1)
            rssi -= 5.0 * bl
        amp *= r.uniform(0.9, 1.1)                       # AGC
        amp += r.normal(0, 0.6, N_SUB)
        amp[list(NULL_SUB)] = 0
        amp = np.clip(amp, 0, 120)
        ph = r.uniform(0, 2 * np.pi, N_SUB)
        iq = np.empty(N_SUB * 2)
        iq[0::2] = amp * np.sin(ph)   # imag
        iq[1::2] = amp * np.cos(ph)   # real
        return build_packet(a.mac, b.mac, int(np.clip(rssi, -100, -10)), np.round(iq).clip(-127, 127), flags=flags)

    def _receive(self, packet: bytes, now: float) -> None:
        s = parse_packet(packet, now)
        if s is not None:
            self.sink(s)

    def _summarize(self, packet: bytes, now: float) -> None:
        s = parse_packet(packet, now)
        if not isinstance(s, Sample):
            return
        key = (s.tx, s.rx)
        window = self._feature_windows.get(key)
        if window is None:
            duration = self.cfg.sources.simulator.feature_window_ms / 1000
            window = self._feature_windows[key] = _FeatureWindow(self._start + duration, duration)
        if now > window.end + 1e-7:
            if window.profiles:
                self.datagram_sink(window.packet(*key), now)
            while now > window.end + 1e-7:
                window.end += window.duration
        window.add(s)
        if now >= window.end - 1e-7:
            self.datagram_sink(window.packet(*key), now)

    def step(self, now: float, dt: float) -> None:
        for room in self.cfg.rooms:
            persons = self.persons[room.id]
            for p in persons:
                p.step(dt, now, room.width, room.depth)
            nodes = [n for n in room.nodes if n.mac.startswith(SIM_MAC_PREFIX)]
            for a in nodes:
                for b in nodes:
                    if a is not b:
                        packet = self.sample(a, b, persons, now)
                        if self.cfg.sources.simulator.features:
                            self._summarize(packet, now)
                        else:
                            self.datagram_sink(packet, now)
            ap = room.access_point
            if ap is not None and ap.mac.startswith(SIM_MAC_PREFIX):
                # the router answers the nodes' pings: extra AP -> node links (~10 Hz)
                self._ap_tick = getattr(self, "_ap_tick", 0) + 1
                if self._ap_tick % 2 == 0:
                    for b in nodes:
                        packet = self.sample(ap, b, persons, now, flags=1)
                        if self.cfg.sources.simulator.features:
                            self._summarize(packet, now)
                        else:
                            self.datagram_sink(packet, now)
            self._emit_truth(room, persons)
        self._floor_links(now)

    def _floor_links(self, now: float) -> None:
        """Floor mode: links between floor nodes see everyone on that floor."""
        for f in self.cfg.floors:
            nodes = [n for n in f.nodes if n.mac.startswith(SIM_MAC_PREFIX)]
            if len(nodes) < 2:
                continue
            people = [_Shifted(p, r.plan_x, r.plan_y) for r in self.cfg.rooms if r.floor == f.name
                      for p in self.persons[r.id]]
            for a in nodes:
                for b in nodes:
                    if a is not b:
                        packet = self.sample(a, b, people, now)
                        if self.cfg.sources.simulator.features:
                            self._summarize(packet, now)
                        else:
                            self.datagram_sink(packet, now)

    def _emit_truth(self, room, persons) -> None:
        self.truth(room.id, [{"id": p.id, "x": round(p.x, 2), "y": round(p.y, 2), "posture": p.truth_posture,
                              "fallen": p.fall_time is not None, "kind": p.kind,
                              "breathing_bpm": None if p.posture in ("walking", "falling")
                              else round(p.breathing_bpm, 1)}
                             for p in persons if p.present])

    async def run(self) -> None:
        rate = self.cfg.sources.simulator.rate_hz
        log.info("Simulator running with %d people in %d rooms at %.0f Hz",
                 sum(map(len, self.persons.values())), len(self.cfg.rooms), rate)
        last = time.monotonic()
        while True:
            await asyncio.sleep(1.0 / rate)
            now = time.monotonic()
            self.step(now, now - last)
            last = now
