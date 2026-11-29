"""Room occupancy class for sparse rooms: empty, one person, or several.

With only two nodes a room has effectively one measurement line, and the
tomography cannot separate two people on it: the tracker then reports one.
The overall amount of disturbance can tell them apart. Two people disturb more
links, for more of the time, than one person does. This estimator looks at
three cheap room-level numbers every 2 s:

- mean link score of the room's links,
- max link score,
- motion level (mean motion z-score).

It classifies them with k-nearest neighbours against a reference table, and
sums the log-probabilities over the last minute. The table ships with the package
(``occupancy_model.json``) and is generated from the simulator by
``python -m wifisense.occupancy_train``. It should be checked against real
recordings; that's why the UI calls this an estimate.

Simulator cross-validation (2 nodes + router, 0-4 people, held-out seeds):
empty ~95 %, one ~86 %, several ~87 %, presence ~98 %. Three or more people
are not distinguished from two: the class is "several".
"""
from __future__ import annotations

import json
import logging
import os
from collections import deque
from importlib import resources

import numpy as np

log = logging.getLogger(__name__)

CLASSES = ("empty", "one", "several")
FEATURES = ("mean_score", "max_score", "motion")
STEP_S = 2.0
WINDOW_S = 60.0
MIN_STEPS = 5                 # ~10 s of evidence before giving an estimate
PROBA_FLOOR = 0.02            # one odd step can't veto a class


def room_features(totals: list[float], motions: list[float]) -> list[float] | None:
    """The estimator's input from one tick of the room's link scores."""
    if not totals:
        return None
    return [float(np.mean(totals)), float(np.max(totals)), float(np.mean(motions))]


class OccupancyModel:
    """k-NN over a standardized reference table, with class-prior balancing."""

    def __init__(self, X, y, k: int = 25, weights=None):
        X = np.asarray(X, dtype=float)
        self.X = X
        self.y = np.asarray(y, dtype=int)
        self.w = np.ones(len(self.y)) if weights is None else np.asarray(weights, dtype=float)
        self.mu, self.sd = X.mean(axis=0), X.std(axis=0) + 1e-9
        self.Z = (X - self.mu) / self.sd
        self.k = min(k, len(self.y))
        prior = np.bincount(self.y, weights=self.w, minlength=len(CLASSES)) / self.w.sum()
        self.inv_prior = 1.0 / np.maximum(prior, 1e-9)

    @classmethod
    def load(cls, path=None) -> "OccupancyModel":
        if path is None:
            text = resources.files("wifisense").joinpath("occupancy_model.json").read_text()
        else:
            with open(path) as f:
                text = f.read()
        d = json.loads(text)
        return cls(d["X"], d["y"], d.get("k", 25))

    def proba(self, features) -> np.ndarray:
        z = (np.asarray(features, dtype=float) - self.mu) / self.sd
        d = ((self.Z - z) ** 2).sum(axis=1)
        idx = np.argpartition(d, self.k - 1)[:self.k]
        p = np.bincount(self.y[idx], weights=self.w[idx], minlength=len(CLASSES)) * self.inv_prior
        return p / p.sum()

    def with_samples(self, X, y, weight: float) -> "OccupancyModel":
        """This table plus labelled samples from the user's own room, weighted."""
        return OccupancyModel(np.vstack([self.X, np.asarray(X, dtype=float)]),
                              np.concatenate([self.y, np.asarray(y, dtype=int)]), self.k,
                              np.concatenate([self.w, np.full(len(y), weight)]))


_default: OccupancyModel | None = None
_missing = False


def default_model() -> OccupancyModel | None:
    """The shipped reference table, or None when it isn't there (while training it)."""
    global _default, _missing
    if _default is None and not _missing:
        try:
            _default = OccupancyModel.load()
        except (OSError, ValueError, KeyError) as e:
            _missing = True
            log.warning("No occupancy model (%s); the empty/one/several estimate is off", e)
    return _default


LABELS = {name: i for i, name in enumerate(CLASSES)}
HOME_WEIGHT = 4.0            # one sample from the user's own room counts as four simulator rows
HOME_MAX_PER_ROOM = 3000


class HomeSamples:
    """Labelled occupancy samples recorded in the user's own rooms.

    Stored locally in ``occupancy_samples.json`` (three numbers per sample, no
    raw signals). With samples, a room's estimator uses the shipped simulator
    table plus these, weighted ``HOME_WEIGHT``; without, the shipped table."""

    def __init__(self, path):
        self.path = path
        self.rooms: dict[str, dict[str, list]] = {}
        self._models: dict[str, OccupancyModel | None] = {}
        try:
            with open(path) as f:
                data = json.load(f)
            for rid, d in data.get("rooms", {}).items():
                n = min(len(d.get("X", [])), len(d.get("y", [])))
                self.rooms[rid] = {"X": list(d["X"][:n]), "y": [int(v) for v in d["y"][:n]]}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("Could not load %s: %s", path, e)

    def add(self, room_id: str, features: list[float], label: str) -> None:
        d = self.rooms.setdefault(room_id, {"X": [], "y": []})
        d["X"].append([round(float(v), 4) for v in features])
        d["y"].append(LABELS[label])
        del d["X"][:-HOME_MAX_PER_ROOM], d["y"][:-HOME_MAX_PER_ROOM]
        self._models.pop(room_id, None)

    def clear(self, room_id: str) -> None:
        self.rooms.pop(room_id, None)
        self._models.pop(room_id, None)
        self.save()

    def counts(self, room_id: str) -> dict[str, int]:
        y = self.rooms.get(room_id, {}).get("y", [])
        return {c: sum(1 for v in y if v == i) for c, i in LABELS.items()}

    def save(self) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w") as f:
            json.dump({"version": 1, "rooms": self.rooms}, f, separators=(",", ":"))
        os.replace(tmp, self.path)

    def model_for(self, room_id: str) -> OccupancyModel | None:
        """The model for this room, or None to use the shipped default."""
        if room_id not in self._models:
            d = self.rooms.get(room_id)
            base = default_model()
            if not d or not d["y"]:
                self._models[room_id] = None
            elif base is None:
                self._models[room_id] = OccupancyModel(d["X"], d["y"], k=min(25, len(d["y"])))
            else:
                self._models[room_id] = base.with_samples(d["X"], d["y"], HOME_WEIGHT)
        return self._models[room_id]


class OccupancyEstimator:
    """Per-room running estimate over the last minute."""

    def __init__(self, model: OccupancyModel | None = None):
        self.model = model
        self.steps: deque[tuple[float, np.ndarray]] = deque()
        self._next = float("-inf")

    def update(self, now: float, features: list[float] | None) -> None:
        # Age out old evidence on every call, also without new features: when the
        # links go silent (nodes unplugged) the estimate must not freeze.
        while self.steps and now - self.steps[0][0] > WINDOW_S:
            self.steps.popleft()
        if features is None or now < self._next:
            return
        model = self.model or default_model()
        if model is None:
            return
        self._next = now + STEP_S
        logp = np.log(np.maximum(model.proba(features), PROBA_FLOOR))
        self.steps.append((now, logp))

    def reset(self) -> None:
        self.steps.clear()
        self._next = float("-inf")

    def estimate(self) -> dict | None:
        """{"class", "confidence", "probabilities"} or None without enough evidence."""
        if len(self.steps) < MIN_STEPS:
            return None
        total = np.sum([lp for _, lp in self.steps], axis=0)
        # tempered softmax: steps are strongly correlated, so don't treat them as independent
        p = np.exp((total - total.max()) / len(self.steps) * 3.0)
        p /= p.sum()
        best = int(np.argmax(total))
        return {"class": CLASSES[best], "confidence": round(float(p[best]), 2),
                "probabilities": {c: round(float(v), 2) for c, v in zip(CLASSES, p)}}
