"""Estimate posture for each person.

A standing person blocks low (~0.5 m) and high (~1.5 m) links. A seated person
mostly blocks low and mid-height links, and a person lying down blocks almost
exclusively low links. Motion intensity and speed distinguish walking from
standing still.

The heuristic works immediately. To adapt to a room, record examples in the
web interface, such as sitting on a couch. These train a k-nearest-neighbors
classifier that overrides the heuristic.
"""
from __future__ import annotations

import json
import threading
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

POSTURES = ["walking", "standing", "sitting", "lying"]
LEGACY_LABELS = {"lopend": "walking", "staand": "standing", "zittend": "sitting", "liggend": "lying"}


@dataclass
class PostureFeatures:
    motion: float        # Local motion intensity
    static: float        # Local disturbance from stationary presence
    low: float           # Disturbance on nearby low links
    high: float          # Disturbance on nearby high links
    speed: float         # Tracker speed in m/s
    has_height: bool     # Whether both low and high links are nearby

    @property
    def high_ratio(self) -> float:
        return self.high / (self.low + self.high + 1e-6)

    def vector(self) -> np.ndarray:
        tot = self.motion + self.static + 1e-6
        return np.array([
            np.log1p(self.motion), np.log1p(self.static), self.motion / tot,
            np.log1p(self.low), np.log1p(self.high), self.high_ratio,
            min(self.speed, 2.0),
        ], dtype=float)


def heuristic(f: PostureFeatures) -> tuple[str, float]:
    moving = f.speed > 0.35 or (f.motion > 3.0 and f.motion > 1.5 * f.static)
    if moving:
        return "walking", min(0.9, 0.5 + f.speed)
    if f.has_height and (f.low + f.high) > 0.5:
        r = f.high_ratio
        if r > 0.42:
            return "standing", 0.5 + min(0.4, (r - 0.42))
        if r > 0.18:
            return "sitting", 0.55
        return "lying", 0.5 + min(0.4, (0.18 - r) * 2)
    # Without height information, small movements such as gestures or breathing
    # with little displacement usually indicate sitting.
    if f.motion > 1.5:
        return "standing", 0.35
    return "sitting", 0.35


class PostureModel:
    def __init__(self, path: Path, k: int = 5):
        self.path = path
        self.k = k
        self.lock = threading.Lock()
        self.samples: list[tuple[str, list[float]]] = []
        self._X: np.ndarray | None = None
        self._y: list[str] = []
        self._mu = self._sd = None
        self.load()

    # ---------------------------------------------------------- persistence
    def load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                # Older versions stored Dutch labels.
                self.samples = [(LEGACY_LABELS.get(s["label"], s["label"]), s["x"])
                                for s in data.get("samples", [])]
            except (ValueError, KeyError):
                self.samples = []
        self._fit()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"samples": [{"label": l, "x": x} for l, x in self.samples]}
        self.path.write_text(json.dumps(data))

    # -------------------------------------------------------------- training
    def add(self, label: str, f: PostureFeatures) -> None:
        with self.lock:
            self.samples.append((label, f.vector().tolist()))
            self._fit()

    def clear(self) -> None:
        with self.lock:
            self.samples = []
            self._fit()
        self.save()

    def counts(self) -> dict[str, int]:
        return dict(Counter(l for l, _ in self.samples))

    @property
    def trained(self) -> bool:
        return self._X is not None

    def _fit(self) -> None:
        labels = {l for l, _ in self.samples}
        if len(self.samples) < 2 * self.k or len(labels) < 2:
            self._X = None
            return
        X = np.array([x for _, x in self.samples], dtype=float)
        self._mu, self._sd = X.mean(axis=0), X.std(axis=0) + 1e-6
        self._X = (X - self._mu) / self._sd
        self._y = [l for l, _ in self.samples]

    # ------------------------------------------------------------ prediction
    def predict(self, f: PostureFeatures) -> tuple[str, float, str]:
        """Return (posture, confidence, method)."""
        with self.lock:
            if self._X is not None:
                v = (f.vector() - self._mu) / self._sd
                d = np.linalg.norm(self._X - v, axis=1)
                idx = np.argsort(d)[: self.k]
                votes = Counter(self._y[i] for i in idx)
                label, n = votes.most_common(1)[0]
                return label, n / len(idx), "getraind"
        label, conf = heuristic(f)
        return label, conf, "heuristiek"


def features_dict(f: PostureFeatures) -> dict:
    d = asdict(f)
    d["high_ratio"] = f.high_ratio
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in d.items()}
