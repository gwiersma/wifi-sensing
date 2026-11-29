"""Generate the reference table for the occupancy estimator from the simulator.

    python -m wifisense.occupancy_train [--seeds 1 2 3 4] [--seconds 240] [--out occupancy_model.json]
    python -m wifisense.occupancy_train --evaluate --seeds 11 12   # score a table on held-out seeds

Each run is one 5 x 4 m room with two nodes (one low, one high, diagonal), with
or without the router as an extra transmitter, and 0-4 simulated people. Every
2 s the engine's own occupancy features are recorded with the true count.
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import tempfile

import numpy as np

from .config import Config, Node
from .engine import Engine
from .evaluate import _advance
from .occupancy import CLASSES, FEATURES, STEP_S
from .sources.simulator import Simulator, prepare_config

DEFAULT_OUT = pathlib.Path(__file__).with_name("occupancy_model.json")


def two_node_engine(persons: int, seed: int, router: bool) -> tuple[Config, Engine]:
    cfg = Config.model_validate({
        "data_dir": tempfile.mkdtemp(prefix="wifisense-occ-"),
        "sources": {"simulator": {"enabled": True, "persons": persons}},
        "rooms": [{"name": "Room", "width": 5, "depth": 4}],
    })
    prepare_config(cfg)
    r = cfg.rooms[0]
    lo = next(n for n in r.nodes if n.z < 1)
    hi = next(n for n in r.nodes if n.z > 1)
    r.nodes = [Node(id="a", mac=lo.mac, x=0.0, y=0.0, z=0.5), Node(id="b", mac=hi.mac, x=5.0, y=4.0, z=1.7)]
    if router:   # router in the hallway, outside the room
        r.access_point = Node(id="router", mac="02:51:aa:00:00:01", x=2.5, y=-2.0, z=2.0)
    return cfg, Engine(cfg)


def run(persons: int, seed: int, router: bool, seconds: float, on_step) -> None:
    """Simulate one run; call on_step(now, room_runtime, true_count, state) every STEP_S."""
    cfg, eng = two_node_engine(persons, seed, router)
    t = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r_, p: None, seed=seed, start=t)
    for p in sim.persons["room"]:
        p.until = t + 30          # everyone is home soon after the start
    t = _advance(cfg, eng, sim, t, 3)
    eng.start_calibration(25)
    t = _advance(cfg, eng, sim, t, 40)
    rt = eng.rooms["room"]
    nxt = [0.0]

    def obs(now, state):
        if now < nxt[0]:
            return
        nxt[0] = now + STEP_S
        on_step(now, rt, sum(1 for p in sim.persons["room"] if p.present), state)
    _advance(cfg, eng, sim, t, seconds, obs)


def collect(seeds, seconds: float, people=(0, 1, 2, 3, 4)) -> tuple[list, list]:
    X, y = [], []
    for seed in seeds:
        for persons in people:
            router = (seed + persons) % 2 == 0
            def on_step(now, rt, truth, state):
                if rt.occupancy_features is not None:
                    X.append([round(v, 4) for v in rt.occupancy_features])
                    y.append(min(truth, 2))
            run(persons, seed, router, seconds, on_step)
            print(f"seed {seed} persons {persons} router {router}: {len(y)} rows", flush=True)
    return X, y


def evaluate(seeds, seconds: float) -> dict:
    """Score the shipped estimator through the full engine on held-out seeds."""
    hits = collections.defaultdict(lambda: [0, 0])
    for seed in seeds:
        for persons in (0, 1, 2, 3, 4):
            def on_step(now, rt, truth, state):
                room = state["rooms"][0]
                occ = room["occupancy"]
                if occ is None:
                    return
                want = CLASSES[min(truth, 2)]
                h = hits[f"class {want}"]; h[0] += occ["class"] == want; h[1] += 1
                h = hits["presence"]; h[0] += room["presence"] == (truth > 0); h[1] += 1
                h = hits[f"count {min(truth, 2)}{'+' if truth >= 2 else ''}"]
                h[0] += min(room["count"], 2) == min(truth, 2); h[1] += 1
            run(persons, seed, (seed + persons) % 2 == 0, seconds, on_step)
    return {k: round(a / n, 3) for k, (a, n) in sorted(hits.items()) if n}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4])
    ap.add_argument("--seconds", type=float, default=240.0)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--evaluate", action="store_true")
    a = ap.parse_args()
    if a.evaluate:
        print(json.dumps(evaluate(a.seeds, a.seconds), indent=2))
        return
    X, y = collect(a.seeds, a.seconds)
    a.out.write_text(json.dumps({"features": list(FEATURES), "classes": list(CLASSES), "k": 25,
                                 "source": f"simulator, 2 nodes, seeds {a.seeds}, {a.seconds:.0f} s/run",
                                 "X": X, "y": y}, separators=(",", ":")))
    print(f"wrote {a.out} ({len(y)} rows, {collections.Counter(y)})")


if __name__ == "__main__":
    main()
