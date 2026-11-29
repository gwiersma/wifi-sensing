"""Combine link measurements to estimate people, posture, and presence in each room."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .config import Area, Config, Floor, FloorPlan, Node, Room
from .activity import ActivityMap
from .bodyclass import BodyMemory, BodyVotes
from .breathing import estimate
from .sleep import BedState, update as sleep_update

BED_MARGIN = 0.6   # m around a bed zone that still counts as in bed
from .i18n import t as tr
from .link import Baseline, Link, LinkScore
from .occupancy import LABELS as OCCUPANCY_LABELS, HomeSamples, OccupancyEstimator, room_features
from .posture import POSTURES, PostureFeatures, PostureModel, features_dict
from .protocol import FeatureSample, Sample
from .sources.radar import RadarStore, RadarTeacher, presence_evidence, vitals
from .tomography import Tomography

log = logging.getLogger(__name__)

FLOOR_PLAN_FORMATS = ("png", "jpg", "svg")
_SAFE_FLOOR_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


# ------------------------------------------------------------------ tracker
@dataclass
class Track:
    id: int
    x: float
    y: float
    created: float
    last_seen: float
    strength: float
    hits: int = 1
    age: int = 1          # Number of updates since creation
    vx: float = 0.0
    vy: float = 0.0
    votes: deque = field(default_factory=lambda: deque(maxlen=10))
    posture: str = "standing"
    confidence: float = 0.0
    method: str = "heuristiek"
    features: dict = field(default_factory=dict)
    pf: PostureFeatures | None = None
    body: BodyVotes = field(default_factory=BodyVotes)
    body_class: str = "unknown"
    body_conf: float = 0.0
    breathing_bpm: float | None = None
    breathing_conf: float = 0.0
    still_since: float | None = None
    raw: deque = field(default_factory=lambda: deque(maxlen=200))  # (time, raw label, local motion)
    fall_state: str | None = None    # None | "candidate" | "confirmed"
    fall_since: float = 0.0

    @property
    def speed(self) -> float:
        return float(np.hypot(self.vx, self.vy))

    @property
    def motion(self) -> float:
        return self.pf.motion if self.pf is not None else 0.0

    @property
    def quality(self) -> float:
        return self.hits / max(self.age, 1)


class Tracker:
    def __init__(self, hold_s: float, gate: float = 1.3, merge: float = 0.5):
        self.hold_s, self.gate, self.merge = hold_s, gate, merge
        self.tracks: list[Track] = []
        self.lost: list[tuple[float, Track]] = []   # recently dropped tracks

    def _free_id(self) -> int:
        used = {t.id for t in self.tracks}
        i = 1
        while i in used:
            i += 1
        return i

    def update(self, peaks, now: float) -> list[Track]:
        for t in self.tracks:
            t.age += 1
        # Greedy matching across all pairs, shortest distances first.
        pairs = sorted(((np.hypot(p.x - t.x, p.y - t.y), ti, pi)
                        for ti, t in enumerate(self.tracks) for pi, p in enumerate(peaks)),
                       key=lambda x: x[0])
        used_t, used_p = set(), set()
        for d, ti, pi in pairs:
            if d > self.gate or ti in used_t or pi in used_p:
                continue
            used_t.add(ti)
            used_p.add(pi)
            t, p = self.tracks[ti], peaks[pi]
            dt = max(now - t.last_seen, 1e-3)
            nx, ny = t.x + 0.5 * (p.x - t.x), t.y + 0.5 * (p.y - t.y)
            t.vx = 0.7 * t.vx + 0.3 * (nx - t.x) / dt
            t.vy = 0.7 * t.vy + 0.3 * (ny - t.y) / dt
            t.x, t.y = nx, ny
            t.last_seen, t.strength, t.hits = now, p.strength, t.hits + 1
        for ti, t in enumerate(self.tracks):
            if ti not in used_t:   # Reduce speed and strength for unmatched tracks.
                t.vx *= 0.5
                t.vy *= 0.5
                t.strength *= 0.9
        for pi, p in enumerate(peaks):
            if pi not in used_p:
                new = Track(self._free_id(), p.x, p.y, now, now, p.strength)
                self._inherit(new, now)
                self.tracks.append(new)
        # Drop stale or one-off tracks and merge overlapping tracks.
        # Drop tracks that have gone stale or never stabilized.
        alive = [t for t in self.tracks if now - t.last_seen < self.hold_s
                 and not (t.hits < 3 and now - t.created > 2.0)
                 and not (t.quality < 0.3 and t.age > 8)]
        for t in self.tracks:
            if t not in alive and t.hits >= 3:
                self.lost.append((now, t))
        self.lost = [(ts, t) for ts, t in self.lost if now - ts < 4.0]
        self.tracks = alive
        keep: list[Track] = []
        for t in sorted(self.tracks, key=lambda t: (-t.hits, t.id)):
            if all(np.hypot(t.x - k.x, t.y - k.y) > self.merge for k in keep):
                keep.append(t)
        self.tracks = keep
        # Keep tracks that were seen often enough or remained stable long enough.
        # This retains a seated person's track if detection briefly drops out.
        return [t for t in self.tracks if t.hits >= 3 and (t.quality >= 0.5 or t.hits >= 40)]

    def _inherit(self, new: Track, now: float) -> None:
        """A track that reappears where one was just lost is probably the same
        person: keep its posture history so transitions (e.g. a fall) stay visible."""
        near = [(np.hypot(t.x - new.x, t.y - new.y), ts, t) for ts, t in self.lost]
        near = [n for n in near if n[0] < 1.0]
        if not near:
            return
        _d, ts, old = min(near, key=lambda n: n[0])
        new.raw.extend(old.raw)
        new.votes.extend(old.votes)
        new.fall_state, new.fall_since = old.fall_state, old.fall_since
        new.body = old.body
        new.body_class, new.body_conf = old.body_class, old.body_conf
        self.lost = [(s, t) for s, t in self.lost if t is not old]

    def reset(self) -> None:
        self.tracks = []
        self.lost = []


# -------------------------------------------------------------- per room
OCCUPANCY_MAX_NODES = 2          # rooms/floors with this many nodes get the occupancy estimate
OCCUPANCY_MIN_CONFIDENCE = 0.6


class RoomRuntime:
    def __init__(self, cfg: Config, room: Room, radar: RadarStore | None = None):
        self.cfg = cfg
        self.room = room
        self.radar = radar   # Optional mmWave radar readings (extra presence evidence only)
        det = cfg.detection
        self.tomo = Tomography(room.width, room.depth, room.cell_size,
                               det.link_ellipse_width, det.regularization)
        self.tracker = Tracker(det.person_hold_s, merge=det.min_person_distance * 0.6)
        self.presence = False
        self.last_evidence = 0.0
        self.tracks: list[Track] = []
        self.img = np.zeros((self.tomo.ny, self.tomo.nx))
        self.keys: list[tuple[str, str]] = []
        self.ap_keys: list[tuple[str, str]] = []   # router links used as evidence only
        self.excluded_keys: list[tuple[str, str]] = []
        self.count = 0
        self.motion_level = 0.0
        self.activity = ActivityMap(room.width, room.depth)
        self.breathing_bpm: float | None = None
        self.breathing_conf = 0.0
        self._breath_at = 0.0
        self._room_breath_at = 0.0
        self._room_still_since = 0.0
        self.fall_active = False
        self.fall_events = 0
        self.fall_info: dict | None = None
        self.fall_candidates: list[dict] = []
        self.class_counts = {"adult": 0, "child": 0, "pet": 0}
        self.body_memory = BodyMemory()
        self.occupancy = OccupancyEstimator()
        self.occupancy_features: list[float] | None = None
        self.quiet_since: float | None = None   # completely quiet room (see room auto-calibration)
        self._floor_cells = None
        self._fall_reset_at = float("-inf")
        self._last_tick = 0.0
        self.beds: dict[str, BedState] = {}
        self._bed_t: float | None = None
        self.wall_clock = time.time        # overridable in tests
        self._last_t: float | None = None

    @property
    def positions(self) -> dict[str, Node]:
        return self.cfg.room_positions(self.room)

    def process(self, now: float, scores: dict[tuple, LinkScore], posture: PostureModel,
                calibrating: bool, links: dict | None = None) -> None:
        self._last_tick = now
        det = self.cfg.detection
        pos = self.positions
        candidates = [k for k in scores if k[0] in pos and k[1] in pos]
        # Ignore links that pass mostly through an excluded area.
        self.excluded_keys = [k for k in candidates if self._link_excluded(pos[k[0]], pos[k[1]])]
        self.keys = [k for k in candidates if k not in self.excluded_keys]
        self.ap_keys = self._ap_evidence_keys(scores, links)
        evidence_keys = self.keys + self.ap_keys
        segments = [((pos[a].x, pos[a].y), (pos[b].x, pos[b].y)) for a, b in self.keys]
        y = np.array([scores[k].total for k in self.keys])
        mask = self._exclusion_mask()
        self.img, peaks = self.tomo.detect(segments, y, det.presence_threshold,
                                           det.min_person_distance, det.max_persons,
                                           relative=det.secondary_peak_ratio, sigma=det.person_sigma,
                                           mask=mask)
        peaks = [p for p in peaks if not self.room.is_blocked(p.x, p.y)]
        self.tracks = [] if calibrating else self.tracker.update(peaks, now)

        for t in self.tracks:
            pf = self._posture_features(t, scores, pos)
            label, conf, method = posture.predict(pf)
            t.raw.append((now, label, pf.motion))
            t.votes.append((label, conf))
            tally: Counter = Counter()
            for l, c in t.votes:
                tally[l] += c
            t.posture = tally.most_common(1)[0][0]
            t.confidence = float(np.mean([c for l, c in t.votes if l == t.posture]))
            t.method, t.features, t.pf = method, features_dict(pf), pf
            t.body.add(pf, label, t.speed)
            t.body_class, t.body_conf = t.body.decide()
            if t.body_class == "unknown":
                mem = self.body_memory.recall(t.x, t.y, now)
                if mem is not None:
                    BodyMemory.seed(t.body, mem["cls"])
                    t.body_class, t.body_conf = t.body.decide()
            elif t.body_conf >= 0.7:
                self.body_memory.remember(t.x, t.y, t.body_class, t.body_conf, now)

        # Cap activity map updates at 2 s per tick to avoid counting stalls.
        dt = 0.0 if self._last_t is None else min(now - self._last_t, 2.0)
        self._last_t = now
        if dt > 0:
            for t in self.tracks:
                self.activity.add(t.x, t.y, t.posture, dt)

        # Apply presence hysteresis when people are detected or many links are strongly disturbed.
        if any(scores[k].motion > 2.0 for k in evidence_keys) or any(t.speed > 0.2 for t in self.tracks):
            self._room_still_since = now
        if links is not None and not calibrating:
            self._update_breathing(now, links, pos)
        if not calibrating and self.cfg.detection.fall_detection:
            self._update_falls(now)
        if not calibrating:
            self._update_beds(now)

        room_scores = [scores[k].total for k in evidence_keys]
        strong = sum(1 for s in room_scores if s > 3.0)
        occupancy = self._update_occupancy(now, scores, calibrating)
        # Breathing is the strongest proof that a motionless person is still there.
        # A radar is extra evidence; it never creates tracks and respects exclusions.
        # Pets are tracked but are not "someone home": only people count as evidence.
        humans = [t for t in self.tracks if t.body.counts_as_person(t.body_class)]
        only_pets = bool(self.tracks) and not humans
        evidence = (bool(humans)
                    or (not only_pets and room_scores and strong >= max(2, len(room_scores) // 4))
                    or (not only_pets and self.breathing_bpm is not None) or self.radar_presence()
                    or (not only_pets and occupancy is not None and occupancy["class"] != "empty"
                        and occupancy["confidence"] >= OCCUPANCY_MIN_CONFIDENCE))
        if evidence and not calibrating:
            self.last_evidence = now
        self.presence = self.last_evidence > 0 and (now - self.last_evidence) < det.person_hold_s
        if not self.presence and not self.tracks:
            self.body_memory.clear()      # everyone left: new arrivals may be someone else
        self.count = len(humans) if humans else (1 if self.presence else 0)
        if (self.presence and occupancy is not None and occupancy["class"] == "several"
                and occupancy["confidence"] >= OCCUPANCY_MIN_CONFIDENCE):
            # two nodes can't separate people on their one line; the disturbance level can
            self.count = max(self.count, 2)
        self.class_counts = {c: sum(1 for t in self.tracks if t.body_class == c) for c in ("adult", "child", "pet")}
        self.motion_level = float(np.mean([scores[k].motion for k in self.keys])) if self.keys else 0.0
        quiet = (not calibrating and not self.presence and not self.tracks and self.breathing_bpm is None
                 and bool(evidence_keys) and all(scores[k].motion == 0.0 for k in evidence_keys))
        self.quiet_since = (self.quiet_since if self.quiet_since is not None else now) if quiet else None

    def _ap_evidence_keys(self, scores: dict, links: dict | None) -> list:
        """Router -> node links of this room's nodes that aren't room links already."""
        r = self.room
        if (not self.cfg.detection.use_ap_links or links is None or r.access_point is not None
                or r.shared_walls or r.exclude_zones):
            return []
        mine = {n.mac.lower() for n in r.nodes}
        return [k for k in scores if k[1] in mine and k not in self.keys
                and k in links and links[k].from_ap]

    def sparse(self) -> bool:
        """Rooms with at most two nodes: too few for tomography to separate people."""
        return 0 < len(self.room.nodes) <= OCCUPANCY_MAX_NODES

    def _update_occupancy(self, now: float, scores: dict, calibrating: bool) -> dict | None:
        """Running empty/one/several estimate for sparse rooms (see occupancy.py)."""
        if not self.sparse():
            self.occupancy_features = None
            return None
        keys = self.keys + self.ap_keys
        self.occupancy_features = room_features([scores[k].total for k in keys],
                                                [scores[k].motion for k in keys])
        if calibrating:
            self.occupancy.reset()
            return None
        self.occupancy.update(now, self.occupancy_features)
        return self.occupancy.estimate()

    def radar_presence(self) -> bool:
        """Radar presence evidence; ignored when its target is in an excluded spot."""
        if self.radar is None or self.room.radar is None:
            return False
        return presence_evidence(self.room, self.radar.reading(self.room.id))

    def warnings(self) -> list[str]:
        """Return room setup problems for the user to resolve."""
        r, out = self.room, []
        lang = self.cfg.language
        tol = 0.05
        for n in r.nodes:
            if not r.contains(n.x, n.y, tol):
                out.append(tr(lang, "warn.node_outside", node=n.id, x=n.x, y=n.y))
            elif r.is_excluded(n.x, n.y):
                out.append(tr(lang, "warn.node_excluded", node=n.id))
        if len(r.nodes) == OCCUPANCY_MAX_NODES:
            out.append(tr(lang, "warn.two_nodes"))
        elif 0 < len(r.nodes) < 3:
            out.append(tr(lang, "warn.few_nodes"))
        return out

    # ---------------------------------------------------------------- falls
    UPRIGHT = ("standing", "walking")

    @staticmethod
    def _effective(raw):
        """Raw labels with 'walking' without motion (tracker jitter) marked as noise."""
        return [(ts, "noise" if lab == "walking" and m < 1.0 else lab, m) for ts, lab, m in raw]

    @classmethod
    def _share(cls, raw, since: float, labels) -> float:
        recent = [lab for (ts, lab, _m) in cls._effective(raw) if ts >= since]
        return sum(lab in labels for lab in recent) / len(recent) if recent else 0.0

    def _sudden_drop(self, t: Track, now: float) -> float | None:
        """Start of the current lying period if it followed an upright posture
        quickly, after movement, and without a deliberate sitting phase."""
        det = self.cfg.detection
        raw = self._effective(t.raw)
        if len(raw) < 8 or self._share(t.raw, now - 2.0, ("lying",)) < 0.75:
            return None
        ups = [ts for ts, lab, _m in raw if lab in self.UPRIGHT]
        if not ups:
            return None
        last_up = ups[-1]
        lying_after = [ts for ts, lab, _m in raw if lab == "lying" and ts > last_up]
        if not lying_after:
            return None
        first_lying = lying_after[0]
        if first_lying - last_up > det.fall_max_transition_s:
            return None
        tick = 1.0 / det.tick_hz
        sitting = tick * sum(1 for ts, lab, _m in raw if lab == "sitting" and last_up < ts <= first_lying + 1.0)
        if sitting >= det.fall_min_sitting_s:
            return None
        burst = max((m for ts, _lab, m in raw if last_up - 3.0 <= ts <= first_lying), default=0.0)
        if burst < det.fall_min_burst:
            return None
        return first_lying

    def _update_falls(self, now: float) -> None:
        """Falls are tracked per location, not per track: during and after a fall
        the tracker may switch tracks or lose the person (lying on the floor only
        touches low links), but the place where it happened stays the same."""
        det = self.cfg.detection
        radius = 1.2

        def near(c, t):
            return np.hypot(t.x - c["x"], t.y - c["y"]) < radius

        # 1. new candidates from tracks that just dropped to the floor
        for t in self.tracks:
            if any(z.lying_ok and z.contains(t.x, t.y) for z in self.room.zones):
                continue
            if any(near(c, t) for c in self.fall_candidates):
                continue
            start = self._sudden_drop(t, now)
            # a reset acknowledges everything that happened before it
            if start is not None and start > self._fall_reset_at:
                self.fall_candidates.append({"since": start, "x": t.x, "y": t.y, "person": t.id,
                                             "down": 0, "ticks": 0, "confirmed": False})

        # 2. follow up each candidate
        keep = []
        for c in self.fall_candidates:
            close = [t for t in self.tracks if near(c, t)]
            got_up = any(self._share(t.raw, now - 3.0, self.UPRIGHT) >= 0.6 for t in close)
            own = next((t for t in self.tracks if t.id == c["person"]), None)
            walked_away = own is not None and not near(c, own)
            if got_up or walked_away or not self.presence:
                continue                                   # cancelled / resolved
            c["ticks"] += 1
            others_moving = any(self._share(t.raw, now - 2.0, self.UPRIGHT) >= 0.5 for t in self.tracks)
            out_of_sight = not close and own is None and not others_moving
            if out_of_sight or any(self._share(t.raw, now - 1.0, ("lying",)) >= 0.5 for t in close):
                c["down"] += 1                             # lying there, or out of sight
            if not c["confirmed"] and now - c["since"] >= det.fall_confirm_s:
                if c["down"] / max(c["ticks"], 1) < det.fall_min_down_share:
                    continue                               # mostly not lying: drop it
                c["confirmed"] = True
                self.fall_events += 1
                self.fall_info = {"person": c["person"], "x": round(c["x"], 2), "y": round(c["y"], 2),
                                  "event_id": self.fall_events}
            keep.append(c)
        self.fall_candidates = keep
        for t in self.tracks:
            states = [("confirmed" if c["confirmed"] else "candidate") for c in keep if near(c, t)]
            t.fall_state = "confirmed" if "confirmed" in states else (states[0] if states else None)
        self.fall_active = any(c["confirmed"] for c in keep)

    def reset_fall(self) -> None:
        self.fall_active = False
        self.fall_candidates = []
        self._fall_reset_at = self._last_tick
        for t in self.tracks:
            t.fall_state = None

    # ---------------------------------------------------------------- sleep
    def _update_beds(self, now: float) -> None:
        dt = 0.0 if self._bed_t is None else min(now - self._bed_t, 2.0)
        self._bed_t = now
        wall = self.wall_clock()
        for z in self.room.zones:
            if not z.bed:
                continue
            state = self.beds.setdefault(z.name, BedState())
            # lying people are localised less precisely (only low links reach them)
            occupants = [t for t in self.tracks if z.contains(t.x, t.y, margin=BED_MARGIN)]
            sleep_update(state, now, dt, wall, occupants, self.presence, self.breathing_bpm)

    # ------------------------------------------------------------ breathing
    def _update_breathing(self, now: float, links: dict, pos: dict) -> None:
        """Estimate breathing per still person, and room-wide when nobody is tracked."""
        det = self.cfg.detection
        if now - self._breath_at < det.breathing_interval_s:
            return
        self._breath_at = now
        thr = det.breathing_min_confidence

        min_window = 20.0

        def run(weighted_keys, still_for):
            # Only analyse the period since the last movement: walking before it
            # (or someone leaving) would otherwise dominate or fake the spectrum.
            window = min(det.breathing_window_s, still_for)
            if window < min_window:
                return None
            series = [(links[k].breathing_series(now, window), w)
                      for k, w in weighted_keys if k in links]
            return estimate([(x, w) for x, w in series if x is not None])

        best = None
        for t in self.tracks:
            if t.speed > 0.2 or t.posture == "walking":
                t.breathing_bpm, t.breathing_conf, t.still_since = None, 0.0, None
                continue
            if t.still_since is None:
                t.still_since = now
            near = []
            for k in self.keys:
                a, b = pos[k[0]], pos[k[1]]
                w = self.tomo.link_proximity((a.x, a.y), (b.x, b.y), (t.x, t.y), sigma=0.6)
                if w > 0.2:
                    near.append((k, w))
            est = run(near, now - t.still_since) if near else None
            if est is None or est.confidence < thr:
                t.breathing_bpm, t.breathing_conf = None, est.confidence if est else 0.0
                continue
            t.breathing_bpm = est.bpm if t.breathing_bpm is None else 0.6 * t.breathing_bpm + 0.4 * est.bpm
            t.breathing_conf = est.confidence
            if best is None or t.breathing_conf > best[1]:
                best = (t.breathing_bpm, t.breathing_conf)

        # A room that has been empty for a while only needs an occasional check.
        room_check_due = self.presence or now - self._room_breath_at >= 5 * det.breathing_interval_s
        if best is None and room_check_due and not any(t.speed > 0.2 for t in self.tracks):
            self._room_breath_at = now
            # Nobody tracked (or tracks without breathing): look at the whole room.
            est = run([(k, 1.0) for k in self.keys], now - self._room_still_since) if self.keys else None
            if est is not None and est.confidence >= thr:
                best = (est.bpm, est.confidence)
        self.breathing_bpm, self.breathing_conf = best if best else (None, 0.0)

    def _exclusion_rects_key(self) -> tuple:
        r = self.room
        return (tuple((z.x, z.y, z.width, z.depth) for z in r.exclusion_rects()),
                tuple((a.x, a.y, a.width, a.depth) for a in r.areas))

    def _exclusion_mask(self) -> np.ndarray | None:
        """Return a tomography grid mask with True for cells excluded from detection."""
        key = self._exclusion_rects_key()
        if not any(key):
            return None
        if getattr(self, "_mask_key", None) != key:
            c = self.tomo.centers
            self._mask = np.array([self.room.is_blocked(x, y) for x, y in c])
            self._mask_key = key
        return self._mask

    def _link_excluded(self, a: Node, b: Node, max_fraction: float = 0.5) -> bool:
        r = self.room
        if not r.exclude_zones and not r.shared_walls and not r.areas:
            return False
        ts = np.linspace(0, 1, 21)
        # Ignore links that pass mostly through an excluded area or outside the room,
        # such as across the cutout of an L-shaped room.
        inside = sum(r.is_excluded(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y))
                     or not r.contains(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y), tol=0.05) for t in ts)
        return inside / len(ts) > max_fraction

    def _posture_features(self, t: Track, scores, pos) -> PostureFeatures:
        """Disturbance near the person per height band.

        A link from a low to a high node passes the person at an intermediate
        height, so each link is binned by its height at the point closest to the
        person, not by the average of its two nodes."""
        det = self.cfg.detection
        p = np.array((t.x, t.y))
        acc = {k: [0.0, 0.0] for k in ("m", "s", "lo", "mid", "hi")}
        for k in self.keys:
            a, b = pos[k[0]], pos[k[1]]
            w = self.tomo.link_proximity((a.x, a.y), (b.x, b.y), (t.x, t.y))
            if w < 0.05:
                continue
            sc = scores[k]
            for key, val in (("m", sc.motion), ("s", sc.static)):
                acc[key][0] += w * val
                acc[key][1] += w
            ab = np.array((b.x - a.x, b.y - a.y))
            frac = float(np.clip((p - (a.x, a.y)) @ ab / max(ab @ ab, 1e-9), 0.0, 1.0))
            h = a.z + frac * (b.z - a.z)
            band = "lo" if h <= det.low_link_max_height else "hi" if h >= det.high_link_min_height else "mid"
            acc[band][0] += w * sc.total
            acc[band][1] += w
        mean = lambda v: v[0] / v[1] if v[1] > 0 else 0.0  # noqa: E731
        return PostureFeatures(motion=mean(acc["m"]), static=mean(acc["s"]), low=mean(acc["lo"]),
                               high=mean(acc["hi"]), speed=t.speed,
                               has_height=acc["lo"][1] > 0.3 and acc["hi"][1] > 0.3,
                               mid=mean(acc["mid"]), has_mid=acc["mid"][1] > 0.3)

    # ----------------------------------------------------------- floor mode
    def uses_floor(self) -> bool:
        """Rooms without their own nodes are sensed by their floor (floor mode)."""
        return len(self.room.nodes) < 2

    def apply_floor(self, floor: "RoomRuntime", now: float) -> None:
        """Take this room's share of a floor-wide sensing result."""
        r = self.room
        ox, oy = r.plan_x, r.plan_y

        def inside(x: float, y: float) -> bool:
            return r.contains(x - ox, y - oy, tol=0.05)

        self.tracks = [replace(t, x=t.x - ox, y=t.y - oy) for t in floor.tracks if inside(t.x, t.y)]
        humans = [t for t in self.tracks if t.body.counts_as_person(t.body_class)]
        if humans:
            self.last_evidence = now
        det = self.cfg.detection
        self.presence = self.last_evidence > 0 and (now - self.last_evidence) < det.person_hold_s
        if not self.presence and not self.tracks:
            self.body_memory.clear()
        self.count = len(humans) if humans else (1 if self.presence else 0)
        self.class_counts = {c: sum(1 for t in self.tracks if t.body_class == c) for c in ("adult", "child", "pet")}
        self.motion_level = max((t.motion for t in self.tracks), default=0.0)
        rates = [t.breathing_bpm for t in self.tracks if t.breathing_bpm is not None]
        self.breathing_bpm = rates[0] if rates else None
        self.breathing_conf = max((t.breathing_conf for t in self.tracks), default=0.0)
        # falls and beds: the floor runtime tracks them in floor coordinates
        mine = [c for c in floor.fall_candidates if inside(c["x"], c["y"])]
        self.fall_candidates = [{**c, "x": c["x"] - ox, "y": c["y"] - oy} for c in mine]
        confirmed = [c for c in self.fall_candidates if c["confirmed"]]
        if confirmed and not self.fall_active:
            self.fall_events += 1
            c = confirmed[0]
            self.fall_info = {"person": c["person"], "x": round(c["x"], 2), "y": round(c["y"], 2),
                              "event_id": self.fall_events}
        self.fall_active = bool(confirmed)
        prefix = f"{r.id}::"
        for name, bed in floor.beds.items():
            if name.startswith(prefix):
                self.beds[name[len(prefix):]] = bed
        # heat map: sample the floor image at this room's grid cells
        if self._floor_cells is None or self._floor_cells[0] is not floor.tomo:
            c = self.tomo.centers
            fx = np.clip(((c[:, 0] + ox) / floor.room.width * floor.tomo.nx).astype(int), 0, floor.tomo.nx - 1)
            fy = np.clip(((c[:, 1] + oy) / floor.room.depth * floor.tomo.ny).astype(int), 0, floor.tomo.ny - 1)
            self._floor_cells = (floor.tomo, fy, fx)
        _t, fy, fx = self._floor_cells
        self.img = floor.img[fy, fx].reshape(self.tomo.ny, self.tomo.nx)
        self.keys = []
        self.ap_keys = []

    def state(self, now: float, sim_truth: list[dict] | None) -> dict:
        r = self.room
        persons = [{
            "id": t.id, "label": f"Person {t.id}", "x": round(t.x, 2), "y": round(t.y, 2),
            "posture": t.posture, "confidence": round(t.confidence, 2), "method": t.method,
            "speed": round(t.speed, 2), "vx": round(t.vx, 2), "vy": round(t.vy, 2),
            "breathing_bpm": None if t.breathing_bpm is None else round(t.breathing_bpm, 1),
            "breathing_confidence": round(t.breathing_conf, 2),
            "fall_state": t.fall_state,
            "body_class": t.body_class, "body_confidence": t.body_conf,
            # counts as a person for presence/count (undecided tracks need human evidence first)
            "counted": t.body.counts_as_person(t.body_class),
            "strength": round(t.strength, 2), "features": t.features,
        } for t in sorted(self.tracks, key=lambda t: t.id)]
        zones = []
        for z in r.zones:
            n = sum(1 for p in persons if z.contains(p["x"], p["y"]))
            zone = {"name": z.name, "x": z.x, "y": z.y, "width": z.width, "depth": z.depth,
                    "count": n, "occupied": n > 0, "allow_lying": z.lying_ok, "bed": z.bed}
            if z.bed:
                zone["sleep"] = self.beds.setdefault(z.name, BedState()).as_dict()
            zones.append(zone)
        vmax = max(float(self.img.max()), self.cfg.detection.presence_threshold * 2)
        return {
            "id": r.id, "name": r.name, "floor": r.floor,
            "width": r.width, "depth": r.depth, "plan_x": r.plan_x, "plan_y": r.plan_y,
            "presence": self.presence, "count": self.count, "motion_level": round(self.motion_level, 2),
            "occupancy": self.occupancy.estimate() if self.sparse() and not self.uses_floor() else None,
            "adults": self.class_counts["adult"], "children": self.class_counts["child"],
            "pets": self.class_counts["pet"],
            "breathing_bpm": None if self.breathing_bpm is None else round(self.breathing_bpm, 1),
            "breathing_confidence": round(self.breathing_conf, 2),
            "possible_fall": self.fall_active, "fall": self.fall_info if self.fall_active else None,
            "fall_events": self.fall_events,
            "persons": persons,
            "posture_counts": {p: sum(1 for x in persons if x["posture"] == p) for p in POSTURES},
            "zones": zones,
            "nodes": [{"id": n.id, "mac": n.mac, "x": n.x, "y": n.y, "z": n.z}
                      for n in self.positions.values()],
            "links": [f"{a}>{b}" for a, b in self.keys],
            "excluded_links": [f"{a}>{b}" for a, b in getattr(self, "excluded_keys", [])],
            "shared_walls": list(r.shared_walls), "shared_wall_margin": r.shared_wall_margin,
            "exclude_zones": [z.model_dump() for z in r.exclude_zones],
            "exclusions": [z.model_dump() for z in r.exclusion_rects()],
            "areas": [a.model_dump() for a in r.area_rects()],
            "warnings": self.warnings(),
            "image": {"nx": self.tomo.nx, "ny": self.tomo.ny, "max": round(vmax, 2),
                      "data": np.round(self.img / vmax * 255).astype(int).ravel().tolist()},
            "simulation": sim_truth,
        }


# ------------------------------------------------------------------- engine
class Engine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.det = cfg.detection
        self.data_dir = Path(cfg.data_dir)
        self.lock = threading.RLock()
        self.links: dict[tuple[str, str], Link] = {}
        self.node_seen: dict[str, float] = {}
        self.node_channel: dict[str, int] = {}   # rx MAC -> last reported WiFi channel
        self._health_since: dict[tuple, float] = {}   # health condition -> first time seen
        self.node_ap: dict[str, str] = {}        # rx MAC -> BSSID of the AP it hears
        self.posture = PostureModel(self.data_dir / "posture_samples.json", k=self.det.knn_k)
        self.occupancy_samples = HomeSamples(self.data_dir / "occupancy_samples.json")
        self.occupancy_recording: dict | None = None
        self.radar = RadarStore(cfg)
        self.radar_teacher = RadarTeacher(self.data_dir / "radar_samples.json")
        self.calibration: dict | None = None
        self.away = False
        self._empty_since: float | None = None
        self._last_calibrated: dict[str, str] = {}
        self._room_auto_at: dict[str, float] = {}
        self._last_auto_tick: float | None = None
        self._last_auto_epoch: float | None = None
        self.recording: dict | None = None
        self._stored_baselines: dict[str, dict] = {}
        self.sim_truth: dict[str, list[dict]] = {}
        self.started = time.monotonic()
        self._load_layout()
        self._load_baselines()
        self._load_calibration_times()
        self.rooms: dict[str, RoomRuntime] = {r.id: RoomRuntime(cfg, r, self.radar) for r in cfg.rooms}
        self.floor_runtimes: dict[str, RoomRuntime] = {}
        self._floor_key: str | None = None
        self._load_activity()
        self._activity_saved = time.monotonic()
        self.layout_listeners: list = []   # Called after layout changes
        self.state: dict = {}

    # ------------------------------------------------------------ layout
    def known_macs(self) -> set[str]:
        return set(self.cfg.all_positions()) | set(self.node_seen)

    def _load_layout(self) -> None:
        """Load the web interface layout, which takes precedence over config.yaml.

        v1: {"rooms": {room_id: [nodes]}}          node positions only
        v2: {"version": 2, "floors": [...], "rooms": [...]}  complete layout
        """
        p = self.data_dir / "layout.json"
        if not p.exists():
            return
        try:
            data = json.loads(p.read_text())
            if data.get("version") == 2:
                fresh = Config.model_validate({"floors": data.get("floors", []), "rooms": data["rooms"]})
                # Radars are configured in config.yaml; keep them when the saved layout has none.
                radars = {r.id: r.radar for r in self.cfg.rooms if r.radar}
                for r in fresh.rooms:
                    r.radar = r.radar or radars.get(r.id)
                self.cfg.rooms, self.cfg.floors = fresh.rooms, fresh.floors
            else:
                for room_id, nodes in data.get("rooms", {}).items():
                    room = self.cfg.room(room_id)
                    if room:
                        room.nodes = [Node.model_validate(n) for n in nodes]
            log.info("Loaded layout from %s", p)
        except (ValueError, KeyError) as e:
            log.warning("Could not load layout: %s", e)

    def _save_layout(self) -> None:
        self._empty_since = None
        if self.calibration and self.calibration["automatic"]:
            self._cancel_calibration()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        data = {"version": 2,
                "floors": [f.model_dump() for f in self.cfg.floors],
                "rooms": [r.model_dump() for r in self.cfg.rooms]}
        (self.data_dir / "layout.json").write_text(json.dumps(data, indent=2))
        for cb in self.layout_listeners:
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("Layout listener failed")

    # ----------------------------------------------------------- floor mode
    def _floor_names(self) -> set[str]:
        return {frt.room.floor for frt in self.floor_runtimes.values()}

    def _sync_floor_runtimes(self) -> None:
        """(Re)build floor runtimes when floor nodes or room shapes change."""
        virtual = {f.id: self.cfg.floor_virtual_room(f) for f in self.cfg.floors}
        virtual = {k: v for k, v in virtual.items() if v is not None}
        key = json.dumps({k: v.model_dump() for k, v in virtual.items()}, sort_keys=True)
        if key == self._floor_key:
            return
        self._floor_key = key
        old = self.floor_runtimes
        self.floor_runtimes = {}
        for fid, room in virtual.items():
            rt = RoomRuntime(self.cfg, room, self.radar)
            prev = old.get(fid)
            if prev is not None and (prev.room.width, prev.room.depth) == (room.width, room.depth):
                rt.tracker, rt.body_memory = prev.tracker, prev.body_memory
            if prev is not None:
                rt.occupancy = prev.occupancy
            self.floor_runtimes[fid] = rt
        for rt in self.rooms.values():
            rt._floor_cells = None

    @staticmethod
    def _rooms_by_link_disturbance(frt: "RoomRuntime", members: list, scores: dict) -> list:
        """Floor mode fallback when the floor is occupied but nobody can be located:
        the room(s) through which most of the disturbed link length runs."""
        pos = frt.positions
        weight = {rt.room.id: 0.0 for rt in members}
        ts = np.linspace(0.0, 1.0, 21)
        for k in frt.keys:
            sc = scores.get(k)
            if sc is None or sc.total <= 1.0:
                continue
            a, b = pos[k[0]], pos[k[1]]
            for rt in members:
                r = rt.room
                inside = sum(r.contains(a.x + t * (b.x - a.x) - r.plan_x, a.y + t * (b.y - a.y) - r.plan_y)
                             for t in ts) / len(ts)
                weight[r.id] += sc.total * inside
        best = max(weight.values(), default=0.0)
        if best <= 0:
            return []
        return [rt for rt in members if weight[rt.room.id] >= 0.6 * best]

    def set_floor_layout(self, floor_id: str, nodes: list[dict]) -> None:
        """Place nodes for floor mode (floor coordinates)."""
        with self.lock:
            floor = self._floor(floor_id)
            if floor is None:
                raise ValueError(f"Unknown floor {floor_id!r}")
            floor.nodes = [Node.model_validate(n) for n in nodes]
            self._save_layout()

    def set_layout(self, room_id: str, nodes: list[dict]) -> None:
        with self.lock:
            room = self.cfg.room(room_id)
            if room is None:
                raise ValueError(f"Unknown room {room_id!r}")
            room.nodes = [Node.model_validate(n) for n in nodes]
            self._save_layout()
            self.rooms[room.id].tracker.reset()

    def _refresh_floors(self) -> None:
        """Add floors referenced only by rooms and retain empty floors."""
        fresh = Config.model_validate({"floors": [f.model_dump() for f in self.cfg.floors],
                                       "rooms": [r.model_dump() for r in self.cfg.rooms]})
        self.cfg.floors = fresh.floors

    # ------------------------------------------------------------- floors
    def _floor(self, key: str) -> Floor | None:
        return next((f for f in self.cfg.floors if key in (f.id, f.name)), None)

    def upsert_floor(self, data: dict, floor_id: str | None = None) -> Floor:
        """Create a floor or update its name and level. Renaming also updates its rooms."""
        with self.lock:
            old = self._floor(floor_id) if floor_id else None
            if floor_id and old is None:
                raise ValueError(f"Unknown floor {floor_id!r}")
            merged = {**(old.model_dump() if old else {}), **data}
            if old:
                merged["id"] = old.id
            elif "level" not in merged:
                merged["level"] = max((f.level for f in self.cfg.floors), default=-1) + 1
            floor = Floor.model_validate(merged)
            clash = self._floor(floor.name)
            if clash is not None and clash is not old:
                raise ValueError(f"Floor {floor.name!r} already exists")
            if not old and self._floor(floor.id):
                raise ValueError(f"Floor {floor.id!r} already exists")
            if old:
                for r in self.cfg.rooms:
                    if r.floor == old.name:
                        r.floor = floor.name
                self.cfg.floors[self.cfg.floors.index(old)] = floor
            else:
                self.cfg.floors.append(floor)
            self.cfg.floors.sort(key=lambda f: f.level)
            self._save_layout()
            return floor

    def delete_floor(self, floor_id: str) -> None:
        with self.lock:
            floor = self._floor(floor_id)
            if floor is None:
                raise ValueError(f"Unknown floor {floor_id!r}")
            if any(r.floor == floor.name for r in self.cfg.rooms):
                raise ValueError("Move or delete the remaining rooms before deleting this floor")
            self.cfg.floors.remove(floor)
            if _SAFE_FLOOR_ID.fullmatch(floor.id):
                self._remove_floor_plan_files(floor.id)
            self._save_layout()

    # ----------------------------------------------------------- floor plans
    def _plan_floor(self, floor_id: str) -> Floor:
        """Return the floor for a floor plan request. Raise KeyError for an
        unknown floor and ValueError when its ID is not a safe file name."""
        floor = self._floor(floor_id)
        if floor is None:
            raise KeyError(f"Unknown floor {floor_id!r}")
        if not _SAFE_FLOOR_ID.fullmatch(floor.id):
            raise ValueError(f"Floor ID {floor.id!r} cannot be used as a file name")
        return floor

    def _floor_plan_dir(self) -> Path:
        return self.data_dir / "floorplans"

    def _remove_floor_plan_files(self, floor_id: str) -> None:
        for fmt in FLOOR_PLAN_FORMATS:
            (self._floor_plan_dir() / f"{floor_id}.{fmt}").unlink(missing_ok=True)

    def floor_plan_file(self, floor_id: str) -> tuple[Path, str] | None:
        """Return the stored image path and format of a floor, or None without an image."""
        floor = self._plan_floor(floor_id)
        fmt = floor.plan.format if floor.plan else None
        if fmt not in FLOOR_PLAN_FORMATS:
            return None
        path = self._floor_plan_dir() / f"{floor.id}.{fmt}"
        return (path, fmt) if path.is_file() else None

    def set_floor_plan_image(self, floor_id: str, fmt: str, data: bytes) -> Floor:
        """Store an already validated image and keep the existing calibration."""
        if fmt not in FLOOR_PLAN_FORMATS:
            raise ValueError(f"Unsupported floor plan format {fmt!r}")
        with self.lock:
            floor = self._plan_floor(floor_id)
            folder = self._floor_plan_dir()
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / f".{floor.id}.upload"
            tmp.write_bytes(data)
            self._remove_floor_plan_files(floor.id)
            tmp.replace(folder / f"{floor.id}.{fmt}")
            old = floor.plan or FloorPlan()
            floor.plan = old.model_copy(update={"format": fmt, "version": old.version + 1})
            self._save_layout()
            return floor

    def delete_floor_plan(self, floor_id: str) -> Floor:
        """Remove the image and its calibration from a floor."""
        with self.lock:
            floor = self._plan_floor(floor_id)
            self._remove_floor_plan_files(floor.id)
            floor.plan = None
            self._save_layout()
            return floor

    def set_floor_plan_calibration(self, floor_id: str, data: dict) -> Floor:
        """Update the position, scale, rotation, or opacity of a floor plan.
        Omitted fields retain their values."""
        with self.lock:
            floor = self._plan_floor(floor_id)
            old = floor.plan or FloorPlan()
            merged = {**old.model_dump(), **{k: v for k, v in data.items() if k not in ("format", "version")}}
            floor.plan = FloorPlan.model_validate(merged)
            self._save_layout()
            return floor

    # -------------------------------------------------------------- shape
    def set_room_shape(self, room_id: str | None, boxes: list[dict], extra: dict | None = None) -> Room:
        """Set the room shape from rectangles in floor-plan coordinates in meters.

        Use the bounding rectangle for the room and adjust node and zone
        coordinates to keep them in place on the floor plan. Pass room_id=None
        to create a room, and include at least 'name' in extra in that case."""
        if not boxes:
            raise ValueError("At least one rectangle is required")
        areas = [Area.model_validate(b) for b in boxes]
        x0 = min(a.x for a in areas)
        y0 = min(a.y for a in areas)
        x1 = max(a.x + a.width for a in areas)
        y1 = max(a.y + a.depth for a in areas)
        with self.lock:
            old = self.cfg.room(room_id) if room_id else None
            if room_id and old is None:
                raise ValueError(f"Unknown room {room_id!r}")
            dx = x0 - (old.plan_x if old else x0)
            dy = y0 - (old.plan_y if old else y0)

            def shift(items):
                return [{**i.model_dump(), "x": round(i.x - dx, 3), "y": round(i.y - dy, 3)} for i in items]

            local = [Area(x=round(a.x - x0, 3), y=round(a.y - y0, 3), width=a.width, depth=a.depth) for a in areas]
            full = len(local) == 1 and local[0].x == 0 and local[0].y == 0
            data = {**(extra or {}),
                    "plan_x": round(x0, 3), "plan_y": round(y0, 3),
                    "width": round(x1 - x0, 3), "depth": round(y1 - y0, 3),
                    "areas": [] if full else [a.model_dump() for a in local]}
            if old:
                data.update(nodes=shift(old.nodes), zones=shift(old.zones), exclude_zones=shift(old.exclude_zones))
                if old.access_point:
                    data["access_point"] = shift([old.access_point])[0]
            return self.upsert_room(data, room_id)

    def upsert_room(self, data: dict, room_id: str | None = None) -> Room:
        """Create a room (room_id=None) or update its name, floor, dimensions,
        floor-plan position, zones, and optionally nodes."""
        with self.lock:
            old = self.cfg.room(room_id) if room_id else None
            if room_id and old is None:
                raise ValueError(f"Unknown room {room_id!r}")
            merged = {**(old.model_dump() if old else {}), **data}
            if old:
                merged["id"] = old.id          # Keep the ID stable when renaming the room.
            room = Room.model_validate(merged)
            if not old and self.cfg.room(room.id):
                raise ValueError(f"Room {room.id!r} already exists")
            if room.width <= 0.5 or room.depth <= 0.5:
                raise ValueError("Room must be at least 0.5 x 0.5 m")
            if old:
                self.cfg.rooms[self.cfg.rooms.index(old)] = room
            else:
                self.cfg.rooms.append(room)
            self._refresh_floors()
            prev = self.rooms.get(room.id)
            rt = RoomRuntime(self.cfg, room, self.radar)
            if prev and (prev.room.width, prev.room.depth, prev.room.cell_size) == \
                    (room.width, room.depth, room.cell_size):
                rt.tracker, rt.activity = prev.tracker, prev.activity
            self.rooms[room.id] = rt
            self._save_layout()
            return room

    def delete_room(self, room_id: str) -> None:
        with self.lock:
            room = self.cfg.room(room_id)
            if room is None:
                raise ValueError(f"Unknown room {room_id!r}")
            if len(self.cfg.rooms) == 1:
                raise ValueError("The last room cannot be deleted")
            self.cfg.rooms.remove(room)
            self.rooms.pop(room.id, None)
            self._refresh_floors()
            self._save_layout()

    # ----------------------------------------------------------- activity
    def _load_activity(self) -> None:
        p = self.data_dir / "activity.json"
        if not p.exists():
            return
        try:
            data = json.loads(p.read_text())
            for rid, d in data.items():
                if rid in self.rooms:
                    self.rooms[rid].activity.load(d)
        except (ValueError, KeyError) as e:
            log.warning("Could not load activity map: %s", e)

    def save_activity(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        data = {rid: rt.activity.to_dict() for rid, rt in self.rooms.items()}
        (self.data_dir / "activity.json").write_text(json.dumps(data))

    def room_activity(self, room_id: str) -> dict:
        rt = self._runtime(room_id)
        return {**rt.activity.image(), "suggestions": rt.activity.suggest_zones(lang=self.cfg.language)}

    def reset_activity(self, room_id: str) -> None:
        rt = self._runtime(room_id)
        rt.activity = ActivityMap(rt.room.width, rt.room.depth)
        self.save_activity()

    def _runtime(self, room_id: str) -> RoomRuntime:
        room = self.cfg.room(room_id)
        if room is None:
            raise ValueError(f"Unknown room {room_id!r}")
        return self.rooms[room.id]

    # ---------------------------------------------------------- baselines
    def _load_baselines(self) -> None:
        p = self.data_dir / "baseline.json"
        if p.exists():
            try:
                self._stored_baselines = json.loads(p.read_text())
                log.info("Loaded baselines for %d links", len(self._stored_baselines))
            except ValueError:
                self._stored_baselines = {}

    def _save_baselines(self) -> None:
        out = dict(self._stored_baselines)
        for (tx, rx), l in self.links.items():
            if l.baseline and l.baseline.calibrated:
                out[f"{tx}>{rx}"] = {
                    "baseline": l.baseline.to_dict(),
                    "mask": None if l.valid_mask is None else l.valid_mask.tolist(),
                    "n_sub": l.n_sub,
                }
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "baseline.json").write_text(json.dumps(out))
        self._stored_baselines = out

    def _new_link(self, tx: str, rx: str) -> Link:
        link = Link(tx, rx, buffer_s=max(6.0, self.det.window_s * 2, self.det.breathing_window_s + 5))
        stored = self._stored_baselines.get(f"{tx}>{rx}")
        if stored:
            link.n_sub = stored.get("n_sub")
            if stored.get("mask") is not None:
                link.valid_mask = np.array(stored["mask"], dtype=bool)
            link.baseline = Baseline.from_dict(stored["baseline"])
        return link

    # -------------------------------------------------------------- ingest
    def ingest(self, s: Sample | FeatureSample) -> None:
        with self.lock:
            link = self.links.get((s.tx, s.rx))
            if link is None:
                link = self.links[(s.tx, s.rx)] = self._new_link(s.tx, s.rx)
                width = len(s.valid_mask) if isinstance(s, FeatureSample) else len(s.amplitude)
                log.info("New link %s -> %s (%d subcarriers)", s.tx, s.rx, width)
            link.add(s)
            self.node_seen[s.rx] = s.t
            if s.channel:
                self.node_channel[s.rx] = s.channel
            if s.from_ap:
                self.node_ap[s.rx] = s.tx
            if not s.from_ap:
                self.node_seen[s.tx] = s.t

    # ------------------------------------------------------------ commands
    def _room_macs(self, room_id: str | None) -> set[str] | None:
        if not room_id:
            return None
        room = self.cfg.room(room_id)
        if room is None:
            raise ValueError(f"Unknown room {room_id!r}")
        return set(self.cfg.room_positions(room))

    def _load_calibration_times(self) -> None:
        try:
            data = json.loads((self.data_dir / "calibration.json").read_text())
            self._last_calibrated = data["rooms"]
            self._last_auto_epoch = data["last_auto_epoch"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError) as exc:
            log.warning("Could not load calibration times: %s", exc)

    def _save_calibration_times(self) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path = self.data_dir / "calibration.json"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"rooms": self._last_calibrated, "last_auto_epoch": self._last_auto_epoch}))
            temporary.replace(path)
        except OSError as exc:
            log.warning("Could not save calibration times: %s", exc)

    def set_away(self, away: bool) -> None:
        with self.lock:
            self.away = away
            if not away:
                self._empty_since = None
                if self.calibration and self.calibration["automatic"]:
                    self._cancel_calibration()

    def _cancel_calibration(self) -> None:
        for link in self.links.values():
            link._calib = None
        self.calibration = None
        self._empty_since = None

    def start_calibration(self, duration_s: float = 30.0, room_id: str | None = None) -> None:
        """Calibrate the empty-room baseline for all rooms or one room."""
        with self.lock:
            macs = self._room_macs(room_id)
            self._cancel_calibration()
            for (tx, rx), l in self.links.items():
                if macs is None or (tx in macs and rx in macs):
                    l.start_calibration()
            # Start the timer on the next tick using its timestamp.
            self.calibration = {"duration": duration_s, "until": None, "room": room_id, "automatic": False}
            log.info("Calibration started (%.0f s, %s). Keep the room empty.",
                     duration_s, room_id or "all rooms")

    def _finish_calibration(self) -> None:
        updated = {key for key, link in self.links.items() if link._calib is not None and link.finish_calibration()}
        room = self.cfg.room(self.calibration["room"])
        self.calibration = None
        self._save_baselines()
        timestamp = datetime.now(timezone.utc).isoformat()
        for rt in self.rooms.values():
            if room is None or rt.room.id == room.id:
                rt.tracker.reset()
                positions = rt.positions
                if any(a in positions and b in positions for a, b in updated):
                    self._last_calibrated[rt.room.id] = timestamp
        self._save_calibration_times()
        log.info("Calibration complete: %d links", len(updated))

    def _update_room_auto_calibration(self, now: float) -> None:
        """Recalibrate a room that has been completely quiet for a long time.

        Automatic calibration of the whole house needs Home Assistant's "away"
        state, which many homes don't set; a stale baseline then lingers all day.
        The measurement never pauses: the new baseline is the last ~30 s of
        motion-free features, so someone walking in is seen as usual."""
        cfg = self.cfg.calibration
        if cfg.room_auto_after_s <= 0:
            return
        for rt in self.rooms.values():
            if rt.uses_floor() or rt.quiet_since is None or now - rt.quiet_since < cfg.room_auto_after_s:
                continue
            last = self._room_auto_at.get(rt.room.id)
            if last is not None and now - last < cfg.room_auto_interval_h * 3600:
                continue
            self._room_auto_at[rt.room.id] = now
            updated = [k for k in rt.keys + rt.ap_keys
                       if k in self.links and self.links[k].rebaseline_from_quiet()]
            if not updated:
                continue
            self._save_baselines()
            self._last_calibrated[rt.room.id] = datetime.now(timezone.utc).isoformat()
            self._save_calibration_times()
            log.info("Room %s recalibrated automatically after %d min of quiet (%d links)",
                     rt.room.name, (now - rt.quiet_since) / 60, len(updated))

    def _drift_hold_keys(self) -> set:
        """Links that must not follow drift: rooms (or floors) where someone may be
        still, i.e. breathing was found or someone is in bed (previous tick)."""
        hold = set()
        for rt in [*self.rooms.values(), *self.floor_runtimes.values()]:
            if rt.breathing_bpm is not None or any(b.in_bed for b in rt.beds.values()):
                hold.update(rt.keys)
                hold.update(rt.ap_keys)
        return hold

    def _update_auto_calibration(self, now: float) -> None:
        empty = self.away and self.rooms and all(
            not rt.presence and any(self.links[key].baseline is not None for key in rt.keys)
            for rt in self.rooms.values()
        )
        if self.calibration:
            if self.calibration["automatic"]:
                if not empty:
                    self._cancel_calibration()
                    log.info("Automatic calibration canceled because the house is no longer confirmed empty")
                elif now >= self.calibration["until"]:
                    self._finish_calibration()
            return
        if not empty:
            self._empty_since = None
            return
        if self._empty_since is None:
            self._empty_since = now
        cfg = self.cfg.calibration
        interval = cfg.auto_interval_h * 3600
        if self._last_auto_tick is not None:
            cooling_down = now - self._last_auto_tick < interval
        else:
            cooling_down = self._last_auto_epoch is not None and time.time() - self._last_auto_epoch < interval
        if cooling_down or now - self._empty_since < cfg.auto_after_s:
            return
        for key in {key for rt in self.rooms.values() for key in rt.keys}:
            self.links[key].start_calibration()
        self.calibration = {"duration": 30.0, "until": now + 30.0, "room": None, "automatic": True}
        self._last_auto_tick, self._last_auto_epoch = now, time.time()
        self._save_calibration_times()
        log.info("Automatic calibration started")

    def start_recording(self, label: str, duration_s: float = 15.0, room_id: str | None = None) -> None:
        if label not in POSTURES:
            raise ValueError(f"Unknown posture {label!r}")
        if room_id and self.cfg.room(room_id) is None:
            raise ValueError(f"Unknown room {room_id!r}")
        with self.lock:
            self.recording = {"label": label, "duration": duration_s, "until": None, "n": 0,
                              "room": self.cfg.room(room_id).id if room_id else None}

    def reset_fall(self, room_id: str) -> None:
        with self.lock:
            self._runtime(room_id).reset_fall()

    def clear_training(self) -> None:
        self.posture.clear()

    # ------------------------------------------------- occupancy (2-node rooms)
    def start_occupancy_recording(self, room_id: str, label: str, duration_s: float = 120.0) -> None:
        """Record labelled empty/one/several samples in a two-node room (see occupancy.py)."""
        if label not in OCCUPANCY_LABELS:
            raise ValueError(f"Unknown occupancy label {label!r}")
        room = self.cfg.room(room_id)
        if room is None:
            raise ValueError(f"Unknown room {room_id!r}")
        with self.lock:
            rt = self.rooms.get(room.id)
            if rt is None or not rt.sparse() or rt.uses_floor():
                raise ValueError("Occupancy learning is for rooms with two nodes")
            self.occupancy_recording = {"room": room.id, "label": label, "duration": duration_s,
                                        "until": None, "n": 0}

    def clear_occupancy_samples(self, room_id: str) -> None:
        with self.lock:
            self.occupancy_samples.clear(room_id)

    def _update_occupancy_recording(self, now: float) -> None:
        rec = self.occupancy_recording
        if rec is None:
            return
        if rec["until"] is None:
            rec["until"], rec["next"] = now + rec["duration"], now
        rt = self.rooms.get(rec["room"])
        if now >= rec["until"] or rt is None:
            self.occupancy_recording = None
            try:
                self.occupancy_samples.save()
            except OSError as e:
                log.warning("Could not save occupancy samples: %s", e)
            log.info("Occupancy recording '%s' in %s complete: %d samples", rec["label"], rec["room"], rec["n"])
            return
        if now >= rec["next"] and rt.occupancy_features is not None:
            rec["next"] = now + 2.0
            self.occupancy_samples.add(rt.room.id, rt.occupancy_features, rec["label"])
            rec["n"] += 1

    # ---------------------------------------------------------------- tick
    def tick(self, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        with self.lock:
            return self._tick(now)

    def _tick(self, now: float) -> dict:
        det = self.det
        for timer in (self.calibration, self.recording):
            if timer and timer["until"] is None:
                timer["until"] = now + timer["duration"]

        automatic = self.calibration is not None and self.calibration["automatic"]
        scores: dict[tuple, LinkScore] = {}
        hold = self._drift_hold_keys()
        for key, link in self.links.items():
            if now - link.last_t > det.link_timeout_s:
                continue
            f = link.features(now, det.window_s)
            if f is None:
                continue
            if link._calib is not None:
                link.collect_calibration(f)
                if not automatic:
                    continue
            sc = link.score(f)
            scores[key] = sc
            link.note_quiet(f, sc)
            if not automatic:
                link.update_auto_baseline(f, sc, det.tick_hz, det.baseline_adapt_s,
                                          now, det.drift_after_s, key not in hold)

        calibrating = self.calibration is not None and not automatic
        if calibrating and now >= self.calibration["until"]:
            self._finish_calibration()

        for rt in self.rooms.values():
            rt.occupancy.model = self.occupancy_samples.model_for(rt.room.id)
            if not (rt.uses_floor() and rt.room.floor in self._floor_names()):
                rt.process(now, scores, self.posture, calibrating, self.links)
        self._sync_floor_runtimes()
        for frt in self.floor_runtimes.values():
            frt.process(now, scores, self.posture, calibrating, self.links)
            members = [rt for rt in self.rooms.values() if rt.room.floor == frt.room.floor and rt.uses_floor()]
            for rt in members:
                rt.apply_floor(frt, now)
            if frt.presence and not any(rt.tracks for rt in members) and not calibrating:
                for rt in self._rooms_by_link_disturbance(frt, members, scores):
                    rt.last_evidence = now
                    rt.presence, rt.count = True, max(rt.count, 1)
        if not calibrating:
            self._update_auto_calibration(now)
            self._update_room_auto_calibration(now)

        if not calibrating:
            for rt in self.rooms.values():
                if rt.room.radar and rt.room.radar.teacher:
                    self.radar_teacher.step(rt.room, self.radar.reading(rt.room.id), rt.tracks,
                                            self.posture, now)

        if not calibrating:
            self._update_occupancy_recording(now)

        if self.recording:
            rec = self.recording
            if now >= rec["until"]:
                self.posture.save()
                log.info("Recording '%s' complete: %d samples", rec["label"], rec["n"])
                self.recording = None
            else:
                cands = [t for rt in self.rooms.values() if rec["room"] in (None, rt.room.id)
                         for t in rt.tracks if t.pf is not None]
                if cands:
                    self.posture.add(rec["label"], max(cands, key=lambda t: t.strength).pf)
                    rec["n"] += 1

        self.state = self._build_state(now, scores)
        if now - self._activity_saved > 60:
            self._activity_saved = now
            try:
                self.save_activity()
            except OSError as e:
                log.warning("Could not save activity map: %s", e)
        return self.state

    # --------------------------------------------------------------- state
    def _radar_state(self, rt: RoomRuntime) -> dict:
        """Radar fields of a room's state. Heart rate only ever comes from a radar."""
        room = rt.room
        if room.radar is None:
            return {"heart_rate_bpm": None, "heart_rate_source": None, "radar": None}
        reading = self.radar.reading(room.id)
        hr, br = vitals(room, reading, self.radar.clock())
        return {
            "heart_rate_bpm": hr, "heart_rate_source": "radar" if hr is not None else None,
            "radar": {"presence": reading.get("presence"), "evidence": rt.radar_presence(),
                      "breathing_bpm": br, "position": room.radar.position.model_dump(),
                      "teacher": self.radar_teacher.summary(room.id) if room.radar.teacher else None},
        }

    def _channel_warnings(self, macs, scope: str) -> list[str]:
        """Warn when nodes of one room/floor are on different channels or APs."""
        lang = self.cfg.language
        out = []
        channels = sorted({self.node_channel[m] for m in macs if m in self.node_channel})
        if len(channels) > 1:
            out.append(tr(lang, f"warn.{scope}channels", channels=" / ".join(map(str, channels))))
        aps = sorted({self.node_ap[m] for m in macs if m in self.node_ap})
        if len(aps) > 1:
            out.append(tr(lang, f"warn.{scope}aps", aps=" / ".join(aps)))
        return out

    def _link_health(self, l, online: bool) -> dict:
        """Per-link setup health from existing data: offline, weak signal or low packet rate."""
        rssi = None if l.last_rssi is None else round(l.last_rssi, 1)
        rate = round(l.rate_hz, 1) if online else 0.0
        if not online:
            status = "offline"
        elif rssi is not None and rssi < self.det.weak_rssi_dbm:
            status = "weak_signal"
        elif rate < self.det.low_rate_hz:
            status = "low_rate"
        else:
            status = "ok"
        return {"status": status, "rssi": rssi, "rate": rate}

    def _health_warnings(self, now: float, links: list[dict], names: dict) -> dict[str, list[str]]:
        """Room warnings for weak / slow links and offline nodes, once they held for health_debounce_s."""
        lang = self.cfg.language
        active: dict[tuple, tuple[str, str, dict]] = {}   # debounce key -> (room, message key, args)
        for l in links:
            h = l["health"]
            ap = self.links[(l["tx"], l["rx"])].from_ap
            if h["status"] not in ("weak_signal", "low_rate"):
                continue
            for rt in self.rooms.values():
                if l["rx"] in rt.positions and (l["tx"] in rt.positions or ap):
                    active[(rt.room.id, h["status"], l["tx"], l["rx"])] = (
                        rt.room.id, "warn.link_weak" if h["status"] == "weak_signal" else "warn.link_slow",
                        {"tx": l["tx_name"], "rx": l["rx_name"], "rssi": h["rssi"], "rate": h["rate"]})
        # Only the room's own nodes: an access point or monitor is never "seen" as a node.
        for mac, seen in [(n.mac.lower(), self.node_seen.get(n.mac.lower()))
                          for rt in self.rooms.values() for n in rt.room.nodes]:
            if seen is None or now - seen > self.det.link_timeout_s:
                for rt in self.rooms.values():
                    if mac in rt.positions:
                        active[(rt.room.id, "offline", mac, "")] = (
                            rt.room.id, "warn.node_offline", {"node": names.get(mac, mac)})
        since = {k: self._health_since.get(k, now) for k in active}
        self._health_since = since
        out: dict[str, list[str]] = {}
        for k, (room_id, key, args) in active.items():
            if now - since[k] >= self.det.health_debounce_s:
                out.setdefault(room_id, []).append(tr(lang, key, **args))
        return out

    def _floor_occupancy(self, f: Floor) -> dict | None:
        frt = self.floor_runtimes.get(f.id)
        return frt.occupancy.estimate() if frt is not None and frt.sparse() else None

    def _build_state(self, now: float, scores: dict) -> dict:
        positions = self.cfg.all_positions()
        names = {mac: entries[0][1].id for mac, entries in positions.items()}
        rooms = [rt.state(now, self.sim_truth.get(rt.room.id)) for rt in self.rooms.values()]
        orec = self.occupancy_recording
        for r, rt in zip(rooms, self.rooms.values()):
            r["occupancy_learning"] = None if not rt.sparse() or rt.uses_floor() else {
                "counts": self.occupancy_samples.counts(rt.room.id),
                "recording": orec["label"] if orec and orec["room"] == rt.room.id else None,
                "remaining": (max(0.0, round(orec["until"] - now)) if orec["until"] is not None else orec["duration"])
                if orec and orec["room"] == rt.room.id else 0,
            }
            r.update(self._radar_state(rt))
            r["last_calibration"] = self._last_calibrated.get(r["id"])
            r["warnings"] = r["warnings"] + self._channel_warnings(rt.positions, "")

        floors = []
        for f in self.cfg.floors:
            fr = [r for r in rooms if r["floor"] == f.name]
            floors.append({"id": f.id, "name": f.name, "level": f.level,
                           "rooms": [r["id"] for r in fr],
                           "presence": any(r["presence"] for r in fr),
                           "count": sum(r["count"] for r in fr),
                           "plan": f.plan.model_dump() if f.plan else None,
                           "nodes": [n.model_dump() for n in f.nodes],
                           "floor_mode": f.id in self.floor_runtimes,
                           "occupancy": self._floor_occupancy(f),
                           "warnings": self._channel_warnings([n.mac.lower() for n in f.nodes], "floor_")
                           if f.id in self.floor_runtimes else []})

        links = []
        for (tx, rx), l in self.links.items():
            sc = scores.get((tx, rx))
            link_rooms = [rt.room.id for rt in self.rooms.values()
                          if tx in rt.positions and rx in rt.positions]
            links.append({
                "tx": tx, "rx": rx, "tx_name": names.get(tx, tx), "rx_name": names.get(rx, rx),
                "rooms": link_rooms, "online": now - l.last_t <= self.det.link_timeout_s,
                "rate": round(l.rate_hz, 1) if now - l.last_t <= self.det.link_timeout_s else 0.0, "subcarriers": l.n_sub,
                "rssi": None if l.last_rssi is None else round(l.last_rssi, 1),
                "health": self._link_health(l, now - l.last_t <= self.det.link_timeout_s),
                "calibrated": bool(l.baseline and l.baseline.calibrated),
                "baseline": l.baseline is not None,
                "motion": round(sc.motion, 2) if sc else None,
                "static": round(sc.static, 2) if sc else None,
                "score": round(sc.total, 2) if sc else None,
            })

        health_warnings = self._health_warnings(now, links, names)
        for r in rooms:
            r["health_warnings"] = health_warnings.get(r["id"], [])
            r["warnings"] = r["warnings"] + r["health_warnings"]
        online = {mac: now - t <= self.det.link_timeout_s for mac, t in self.node_seen.items()}
        ap_macs = {l.tx for l in self.links.values() if l.from_ap}
        unknown = sorted(m for m, t in self.node_seen.items()
                         if m not in positions and m not in ap_macs and now - t < 60)
        cal, rec = self.calibration, self.recording
        remaining = lambda t: round(t["until"] - now, 1) if t and t["until"] else 0  # noqa: E731
        all_persons = [p for r in rooms for p in r["persons"]]
        return {
            "time": time.time(),
            "uptime": round(now - self.started, 1),
            "presence": any(r["presence"] for r in rooms),
            "count": sum(r["count"] for r in rooms),
            "posture_counts": {p: sum(1 for x in all_persons if x["posture"] == p) for p in POSTURES},
            "floors": floors,
            "rooms": rooms,
            "online": online,
            "nodes_meta": {m: {"channel": self.node_channel.get(m), "ap": self.node_ap.get(m)}
                           for m in self.node_seen if m in self.node_channel or m in self.node_ap},
            "unknown_nodes": unknown,
            "links": links,
            "calibration": {
                "active": cal is not None, "room": cal["room"] if cal else None,
                "automatic": cal["automatic"] if cal else False, "away": self.away,
                "remaining": remaining(cal),
                "calibrated_links": sum(1 for l in self.links.values() if l.baseline and l.baseline.calibrated),
                "total_links": len(self.links),
            },
            "training": {
                "recording": rec["label"] if rec else None, "room": rec["room"] if rec else None,
                "remaining": remaining(rec), "counts": self.posture.counts(),
                "trained": self.posture.trained,
            },
        }
