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
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ..config import Config, Node
from ..protocol import FLAG_FROM_AP, Sample, build_packet, parse_packet

log = logging.getLogger(__name__)

N_SUB = 64
NULL_SUB = {0, 1, 2, 3, 4, 5, 32, 59, 60, 61, 62, 63}

# Vertical body extent in meters and motion activity for each posture
BODY = {"walking": (0.0, 1.8, 1.0), "standing": (0.0, 1.8, 0.25),
        "sitting": (0.0, 1.25, 0.15), "lying": (0.3, 0.75, 0.06)}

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
AP_SAMPLE_INTERVAL_S = 0.1  # Default gateway ping rate in the ESP32 firmware.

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
    for i, r in enumerate(cfg.rooms):
        if not r.nodes:
            r.nodes = default_nodes(r.width, r.depth, i, prefix=r.id)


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

    def step(self, dt: float, now: float, w: float, d: float) -> None:
        r = self.rng
        if not self.present:
            if now > self.until:
                self.present, self.x, self.y = True, 0.3, d / 2  # Enter through the door.
                self._new_target(now, w, d)
            return
        if self.posture == "walking" and self.target:
            tx, ty = self.target
            dx, dy = tx - self.x, ty - self.y
            dist = np.hypot(dx, dy)
            if dist < 0.1:
                if r.random() < 0.12:     # Leave the room.
                    self.present, self.until = False, now + r.uniform(10, 30)
                    return
                self.posture = r.choice(["standing", "sitting", "sitting", "lying"])
                self.until = now + r.uniform(15, 45)
                self.target = None
            else:
                v = 0.8
                self.x += dx / dist * min(v * dt, dist)
                self.y += dy / dist * min(v * dt, dist)
        elif now > self.until:
            self._new_target(now, w, d)
        self.phase += r.normal(0, BODY[self.posture][2] * 0.8, N_SUB) * dt * 10

    def _new_target(self, now, w, d):
        self.posture = "walking"
        self.target = (self.rng.uniform(0.5, w - 0.5), self.rng.uniform(0.5, d - 0.5))


class Simulator:
    """Simulate all rooms. People stay in their assigned rooms, occasionally
    leaving and returning."""

    def __init__(self, cfg: Config, sink: Callable[[Sample], None],
                 truth: Callable[[str, list[dict]], None], seed: int = 1, start: float | None = None):
        self.cfg = cfg
        self.sink = sink
        self.truth = truth
        self.rng = np.random.default_rng(seed)
        self._ap_rng = np.random.default_rng(np.random.SeedSequence(seed, spawn_key=(1,)))
        start = time.monotonic() if start is None else start
        self.persons: dict[str, list[SimPerson]] = {r.id: [] for r in cfg.rooms}
        for i in range(cfg.sources.simulator.persons):
            room = cfg.rooms[i % len(cfg.rooms)]
            p = SimPerson(i + 1, self.rng.uniform(1, room.width - 1), self.rng.uniform(1, room.depth - 1), self.rng)
            # Keep the room empty for the first ~30 s to establish the automatic baseline.
            p.present, p.until = False, start + 35 + 8 * len(self.persons[room.id])
            self.persons[room.id].append(p)
        self._profiles: dict[tuple[str, str], tuple[np.ndarray, float]] = {}
        self._last_ap_sample: dict[str, float] = {}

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
        horiz = np.exp(-(excess / 0.25) ** 2)
        lo, hi, _ = BODY[p.posture]
        h = (a.z + b.z) / 2
        vert = 1.0 if lo <= h <= hi else float(np.exp(-((h - hi if h > hi else lo - h) / 0.2) ** 2))
        return float(horiz * vert)

    def sample(self, a: Node, b: Node, persons: list[SimPerson], *, from_ap: bool = False) -> bytes:
        prof, rssi0 = self._base(a.mac, b.mac)
        r = self._ap_rng if from_ap else self.rng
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
            act = BODY[p.posture][2]
            pattern = np.sin(k * 0.21 + p.x * 3.1 + p.y * 2.3 + (p.id * 1.7))
            amp *= 1 + 0.22 * infl * pattern + 0.35 * infl * act * np.sin(p.phase)
            rssi -= 5.0 * bl
        amp *= r.uniform(0.9, 1.1)                       # AGC
        amp += r.normal(0, 0.6, N_SUB)
        amp[list(NULL_SUB)] = 0
        amp = np.clip(amp, 0, 120)
        ph = r.uniform(0, 2 * np.pi, N_SUB)
        iq = np.empty(N_SUB * 2)
        iq[0::2] = amp * np.sin(ph)   # imag
        iq[1::2] = amp * np.cos(ph)   # real
        return build_packet(a.mac, b.mac, int(np.clip(rssi, -100, -10)), np.round(iq).clip(-127, 127),
                            flags=FLAG_FROM_AP if from_ap else 0)

    def step(self, now: float, dt: float) -> None:
        for room in self.cfg.rooms:
            persons = self.persons[room.id]
            for p in persons:
                p.step(dt, now, room.width, room.depth)
            nodes = [n for n in room.nodes if n.mac.startswith(SIM_MAC_PREFIX)]
            for a in nodes:
                for b in nodes:
                    if a is not b:
                        s = parse_packet(self.sample(a, b, persons), now)
                        if s:
                            self.sink(s)
            ap = room.access_point
            if ap and now - self._last_ap_sample.get(room.id, -np.inf) >= AP_SAMPLE_INTERVAL_S - 1e-6:
                self._last_ap_sample[room.id] = now
                for node in nodes:
                    if node.mac != ap.mac:
                        s = parse_packet(self.sample(ap, node, persons, from_ap=True), now)
                        if s:
                            self.sink(s)
            self.truth(room.id, [{"id": p.id, "x": round(p.x, 2), "y": round(p.y, 2), "posture": p.posture}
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
