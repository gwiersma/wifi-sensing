"""Compare detections against simulator ground truth.

    python -m wifisense.evaluate --persons 1 2 3 --duration 300

Run faster than real time using a simulated clock. Calibrate the empty room,
then record the following metrics on each tick.

  * Presence accuracy (yes or no for each room)
  * Exact count accuracy and the distribution of count errors
  * Median position error in meters for the nearest detection
  * Posture accuracy and a confusion matrix
"""
from __future__ import annotations

import argparse
import collections
import tempfile

import numpy as np

from .config import Config, Node
from .engine import Engine
from .posture import POSTURES
from .sources.simulator import Simulator, prepare_config


class Accuracy:
    def __init__(self):
        self.stats = collections.Counter()
        self.errors: list[float] = []
        self.confusion = collections.Counter()

    def observe(self, room: dict, truth: list[dict]) -> None:
        stats = self.stats
        stats["ticks"] += 1
        stats["presence_ok"] += room["presence"] == bool(truth)
        stats["count_ok"] += room["count"] == len(truth)
        stats[f"occupancy{len(truth)}"] += 1
        stats[f"exact{len(truth)}"] += room["count"] == len(truth)
        stats[f"diff{room['count'] - len(truth):+d}"] += 1
        for person in truth:
            if not room["persons"]:
                break
            closest = min(room["persons"], key=lambda p: np.hypot(p["x"] - person["x"], p["y"] - person["y"]))
            distance = np.hypot(closest["x"] - person["x"], closest["y"] - person["y"])
            self.errors.append(distance)
            if distance < 1.0:
                stats["posture_n"] += 1
                stats["posture_ok"] += closest["posture"] == person["posture"]
                self.confusion[(person["posture"], closest["posture"])] += 1

    def report(self) -> dict:
        stats = self.stats
        ticks = max(stats["ticks"], 1)
        occupancy = {int(k.removeprefix("occupancy")): n for k, n in stats.items() if k.startswith("occupancy")}
        return {
            "presence": stats["presence_ok"] / ticks,
            "count_exact": stats["count_ok"] / ticks,
            "exact_by_occupancy": {n: stats[f"exact{n}"] / occupancy[n] for n in sorted(occupancy)},
            "count_diff": {k[4:]: v / ticks for k, v in sorted(stats.items()) if k.startswith("diff")},
            "location_median_m": float(np.median(self.errors)) if self.errors else None,
            "posture": stats["posture_ok"] / max(stats["posture_n"], 1),
            "confusion": self.confusion,
        }


def evaluate(persons: int, duration: float, seed: int = 1, rooms: list[dict] | None = None,
             warmup: float = 60.0, *, two_nodes: bool = False, with_access_point: bool = False,
             **detection) -> dict:
    raw = {"data_dir": tempfile.mkdtemp(prefix="wifisense-eval-"),
           "sources": {"simulator": {"enabled": True, "persons": persons}},
           "detection": detection,
           "rooms": rooms or [{"name": "Kamer", "width": 5, "depth": 4}]}
    cfg = Config.model_validate(raw)
    prepare_config(cfg)
    if two_nodes:
        for room in cfg.rooms:
            if len(room.nodes) < 2:
                raise ValueError(f"{room.name} needs at least two nodes for the two-node evaluation")
            first, opposite = room.nodes[0], room.nodes[len(room.nodes) // 2]
            room.nodes = [first, opposite]
    if with_access_point:
        for index, room in enumerate(cfg.rooms):
            if room.access_point is None:
                mac = (b"\x02\x52" + index.to_bytes(4, "big")).hex(":")
                room.access_point = Node(id="access-point", mac=mac, x=room.width * 0.2, y=room.depth * 0.9, z=1.4)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: eng.sim_truth.__setitem__(r, p), seed=seed, start=t0)
    rate = cfg.sources.simulator.rate_hz
    dt = 1 / rate
    tick_every = max(1, int(round(rate / cfg.detection.tick_hz)))

    accuracy = Accuracy()
    t, n = t0, 0
    calibrated = False
    while t < t0 + duration:
        t += dt
        n += 1
        sim.step(t, dt)
        if not calibrated and t >= t0 + 5:      # Rooms are empty for the first ~35 s of the simulation.
            eng.start_calibration(25)
            calibrated = True
        if n % tick_every:
            continue
        st = eng.tick(t)
        if t < t0 + warmup:
            continue
        for room in st["rooms"]:
            accuracy.observe(room, eng.sim_truth[room["id"]])
    return {"persons": persons, **accuracy.report()}


def print_report(r: dict, heading: str) -> None:
    loc = f"{r['location_median_m']:.2f} m" if r["location_median_m"] is not None else "–"
    diffs = ", ".join(f"{k}: {v:.0%}" for k, v in r["count_diff"].items())
    print(f"\n== {heading}")
    print(f"presence correct     {r['presence']:.0%}")
    print(f"count exactly right  {r['count_exact']:.0%}   (deviation: {diffs})")
    by_occupancy = ", ".join(f"{n}: {accuracy:.0%}" for n, accuracy in r["exact_by_occupancy"].items())
    print(f"exact by room occupancy: {by_occupancy}")
    print(f"median position error {loc}")
    print(f"posture correct      {r['posture']:.0%}")
    print("confusion (row = actual, column = detected):")
    print("            " + " ".join(f"{p:>8}" for p in POSTURES))
    for a in POSTURES:
        print(f"  {a:>8}  " + " ".join(f"{r['confusion'].get((a, b), 0):>8}" for b in POSTURES))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--persons", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--duration", type=float, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--two-nodes", action="store_true", help="Use two ESP32s on opposite corners")
    ap.add_argument("--with-access-point", action="store_true", help="Use the 2.4 GHz access point as a transmitter")
    ap.add_argument("--threshold", type=float, default=None, help="Override the presence threshold")
    args = ap.parse_args()
    det = {} if args.threshold is None else {"presence_threshold": args.threshold}
    for n in args.persons:
        print_report(evaluate(n, args.duration, seed=args.seed, two_nodes=args.two_nodes,
                              with_access_point=args.with_access_point, **det), f"{n} person(s)")


if __name__ == "__main__":
    main()
