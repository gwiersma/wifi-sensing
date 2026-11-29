"""Combine link measurements to estimate people, posture, and presence in each room."""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .config import Area, Config, Floor, Node, Room
from .activity import ActivityMap
from .i18n import t as tr
from .link import Baseline, Link, LinkScore
from .posture import POSTURES, PostureFeatures, PostureModel, features_dict
from .protocol import Sample
from .tomography import Tomography

log = logging.getLogger(__name__)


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

    @property
    def speed(self) -> float:
        return float(np.hypot(self.vx, self.vy))

    @property
    def quality(self) -> float:
        return self.hits / max(self.age, 1)


class Tracker:
    def __init__(self, hold_s: float, gate: float = 1.3, merge: float = 0.5):
        self.hold_s, self.gate, self.merge = hold_s, gate, merge
        self.tracks: list[Track] = []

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
                self.tracks.append(Track(self._free_id(), p.x, p.y, now, now, p.strength))
        # Drop stale or one-off tracks and merge overlapping tracks.
        # Drop tracks that have gone stale or never stabilized.
        self.tracks = [t for t in self.tracks if now - t.last_seen < self.hold_s
                       and not (t.hits < 3 and now - t.created > 2.0)
                       and not (t.quality < 0.3 and t.age > 8)]
        keep: list[Track] = []
        for t in sorted(self.tracks, key=lambda t: (-t.hits, t.id)):
            if all(np.hypot(t.x - k.x, t.y - k.y) > self.merge for k in keep):
                keep.append(t)
        self.tracks = keep
        # Keep tracks that were seen often enough or remained stable long enough.
        # This retains a seated person's track if detection briefly drops out.
        return [t for t in self.tracks if t.hits >= 3 and (t.quality >= 0.5 or t.hits >= 40)]

    def reset(self) -> None:
        self.tracks = []


# -------------------------------------------------------------- per room
class RoomRuntime:
    def __init__(self, cfg: Config, room: Room):
        self.cfg = cfg
        self.room = room
        det = cfg.detection
        self.tomo = Tomography(room.width, room.depth, room.cell_size,
                               det.link_ellipse_width, det.regularization)
        self.tracker = Tracker(det.person_hold_s, merge=det.min_person_distance * 0.6)
        self.presence = False
        self.last_evidence = 0.0
        self.tracks: list[Track] = []
        self.img = np.zeros((self.tomo.ny, self.tomo.nx))
        self.keys: list[tuple[str, str]] = []
        self.excluded_keys: list[tuple[str, str]] = []
        self.count = 0
        self.motion_level = 0.0
        self.activity = ActivityMap(room.width, room.depth)
        self._last_t: float | None = None

    @property
    def positions(self) -> dict[str, Node]:
        return self.cfg.room_positions(self.room)

    def process(self, now: float, scores: dict[tuple, LinkScore], posture: PostureModel,
                calibrating: bool) -> None:
        det = self.cfg.detection
        pos = self.positions
        candidates = [k for k in scores if k[0] in pos and k[1] in pos]
        # Ignore links that pass mostly through an excluded area.
        self.excluded_keys = [k for k in candidates if self._link_excluded(pos[k[0]], pos[k[1]])]
        self.keys = [k for k in candidates if k not in self.excluded_keys]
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
            t.votes.append((label, conf))
            tally: Counter = Counter()
            for l, c in t.votes:
                tally[l] += c
            t.posture = tally.most_common(1)[0][0]
            t.confidence = float(np.mean([c for l, c in t.votes if l == t.posture]))
            t.method, t.features, t.pf = method, features_dict(pf), pf

        # Cap activity map updates at 2 s per tick to avoid counting stalls.
        dt = 0.0 if self._last_t is None else min(now - self._last_t, 2.0)
        self._last_t = now
        if dt > 0:
            for t in self.tracks:
                self.activity.add(t.x, t.y, t.posture, dt)

        # Apply presence hysteresis when people are detected or many links are strongly disturbed.
        room_scores = [scores[k].total for k in self.keys]
        strong = sum(1 for s in room_scores if s > 3.0)
        evidence = bool(self.tracks) or (room_scores and strong >= max(2, len(room_scores) // 4))
        if evidence and not calibrating:
            self.last_evidence = now
        self.presence = self.last_evidence > 0 and (now - self.last_evidence) < det.person_hold_s
        self.count = len(self.tracks) if self.tracks else (1 if self.presence else 0)
        self.motion_level = float(np.mean([scores[k].motion for k in self.keys])) if self.keys else 0.0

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
        if r.nodes and len(self.positions) < 3:
            out.append(tr(lang, "warn.few_nodes"))
        return out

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
        det = self.cfg.detection
        p = (t.x, t.y)
        acc = {k: [0.0, 0.0] for k in ("m", "s", "lo", "hi")}
        lo_w = hi_w = 0.0
        for k in self.keys:
            a, b = pos[k[0]], pos[k[1]]
            w = self.tomo.link_proximity((a.x, a.y), (b.x, b.y), p)
            if w < 0.05:
                continue
            sc = scores[k]
            for key, val in (("m", sc.motion), ("s", sc.static)):
                acc[key][0] += w * val
                acc[key][1] += w
            h = (a.z + b.z) / 2
            if h <= det.low_link_max_height:
                acc["lo"][0] += w * sc.total
                acc["lo"][1] += w
                lo_w += w
            elif h >= det.high_link_min_height:
                acc["hi"][0] += w * sc.total
                acc["hi"][1] += w
                hi_w += w
        mean = lambda v: v[0] / v[1] if v[1] > 0 else 0.0  # noqa: E731
        return PostureFeatures(motion=mean(acc["m"]), static=mean(acc["s"]), low=mean(acc["lo"]),
                               high=mean(acc["hi"]), speed=t.speed, has_height=lo_w > 0.3 and hi_w > 0.3)

    def state(self, now: float, sim_truth: list[dict] | None) -> dict:
        r = self.room
        persons = [{
            "id": t.id, "label": f"Persoon {t.id}", "x": round(t.x, 2), "y": round(t.y, 2),
            "posture": t.posture, "confidence": round(t.confidence, 2), "method": t.method,
            "speed": round(t.speed, 2), "vx": round(t.vx, 2), "vy": round(t.vy, 2),
            "strength": round(t.strength, 2), "features": t.features,
        } for t in sorted(self.tracks, key=lambda t: t.id)]
        zones = []
        for z in r.zones:
            n = sum(1 for p in persons if z.contains(p["x"], p["y"]))
            zones.append({"name": z.name, "x": z.x, "y": z.y, "width": z.width, "depth": z.depth,
                          "count": n, "occupied": n > 0})
        vmax = max(float(self.img.max()), self.cfg.detection.presence_threshold * 2)
        return {
            "id": r.id, "name": r.name, "floor": r.floor,
            "width": r.width, "depth": r.depth, "plan_x": r.plan_x, "plan_y": r.plan_y,
            "presence": self.presence, "count": self.count, "motion_level": round(self.motion_level, 2),
            "persons": persons,
            "posture_counts": {p: sum(1 for x in persons if x["posture"] == p) for p in POSTURES},
            "zones": zones,
            "nodes": [{"id": n.id, "mac": n.mac, "x": n.x, "y": n.y, "z": n.z}
                      for n in self.positions.values()],
            "access_point": r.access_point.model_dump() if r.access_point else None,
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
        self.posture = PostureModel(self.data_dir / "posture_samples.json", k=self.det.knn_k)
        self.calibration: dict | None = None
        self.away = False
        self._empty_since: float | None = None
        self._last_calibrated: dict[str, str] = {}
        self._last_auto_tick: float | None = None
        self._last_auto_epoch: float | None = None
        self.recording: dict | None = None
        self._stored_baselines: dict[str, dict] = {}
        self.sim_truth: dict[str, list[dict]] = {}
        self.started = time.monotonic()
        self._load_layout()
        self._load_baselines()
        self._load_calibration_times()
        self.rooms: dict[str, RoomRuntime] = {r.id: RoomRuntime(cfg, r) for r in cfg.rooms}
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
            self._save_layout()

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
            rt = RoomRuntime(self.cfg, room)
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
        link = Link(tx, rx, buffer_s=max(6.0, self.det.window_s * 2))
        stored = self._stored_baselines.get(f"{tx}>{rx}")
        if stored:
            link.n_sub = stored.get("n_sub")
            if stored.get("mask") is not None:
                link.valid_mask = np.array(stored["mask"], dtype=bool)
            link.baseline = Baseline.from_dict(stored["baseline"])
        return link

    # -------------------------------------------------------------- ingest
    def ingest(self, s: Sample) -> None:
        with self.lock:
            link = self.links.get((s.tx, s.rx))
            if link is None:
                link = self.links[(s.tx, s.rx)] = self._new_link(s.tx, s.rx)
                log.info("New link %s -> %s (%d subcarriers)", s.tx, s.rx, len(s.amplitude))
            link.add(s)
            self.node_seen[s.rx] = s.t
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

    def clear_training(self) -> None:
        self.posture.clear()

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
        for key, link in self.links.items():
            if now - link.last_t > det.link_timeout_s:
                continue
            if link._calib is not None:
                link.collect_calibration(now, det.window_s)
                if not automatic:
                    continue
            f = link.features(now, det.window_s)
            if f is None:
                continue
            sc = link.score(f)
            scores[key] = sc
            if not automatic:
                link.update_auto_baseline(f, sc, det.tick_hz, det.baseline_adapt_s)

        calibrating = self.calibration is not None and not automatic
        if calibrating and now >= self.calibration["until"]:
            self._finish_calibration()

        for rt in self.rooms.values():
            rt.process(now, scores, self.posture, calibrating)
        if not calibrating:
            self._update_auto_calibration(now)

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
    def _build_state(self, now: float, scores: dict) -> dict:
        positions = self.cfg.all_positions()
        names = {mac: entries[0][1].id for mac, entries in positions.items()}
        rooms = [rt.state(now, self.sim_truth.get(rt.room.id)) for rt in self.rooms.values()]
        for r in rooms:
            r["last_calibration"] = self._last_calibrated.get(r["id"])

        floors = []
        for f in self.cfg.floors:
            fr = [r for r in rooms if r["floor"] == f.name]
            floors.append({"id": f.id, "name": f.name, "level": f.level,
                           "rooms": [r["id"] for r in fr],
                           "presence": any(r["presence"] for r in fr),
                           "count": sum(r["count"] for r in fr)})

        links = []
        for (tx, rx), l in self.links.items():
            sc = scores.get((tx, rx))
            link_rooms = [rt.room.id for rt in self.rooms.values()
                          if tx in rt.positions and rx in rt.positions]
            links.append({
                "tx": tx, "rx": rx, "tx_name": names.get(tx, tx), "rx_name": names.get(rx, rx),
                "rooms": link_rooms, "online": now - l.last_t <= self.det.link_timeout_s,
                "rate": round(l.rate_hz, 1), "subcarriers": l.n_sub,
                "rssi": round(l.samples[-1][2], 1) if l.samples else None,
                "calibrated": bool(l.baseline and l.baseline.calibrated),
                "baseline": l.baseline is not None,
                "motion": round(sc.motion, 2) if sc else None,
                "static": round(sc.static, 2) if sc else None,
                "score": round(sc.total, 2) if sc else None,
            })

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
