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

from .config import Config
from .engine import Engine
from .posture import POSTURES
from .sources.simulator import Simulator, prepare_config


def evaluate(persons: int, duration: float, seed: int = 1, rooms: list[dict] | None = None,
             warmup: float = 60.0, **detection) -> dict:
    raw = {"data_dir": tempfile.mkdtemp(prefix="wifisense-eval-"),
           "sources": {"simulator": {"enabled": True, "persons": persons}},
           "detection": detection,
           "rooms": rooms or [{"name": "Kamer", "width": 5, "depth": 4}]}
    cfg = Config.model_validate(raw)
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: eng.sim_truth.__setitem__(r, p), seed=seed, start=t0)
    rate = cfg.sources.simulator.rate_hz
    dt = 1 / rate
    tick_every = max(1, int(round(rate / cfg.detection.tick_hz)))

    stats: collections.Counter = collections.Counter()
    errors: list[float] = []
    breath_errors: list[float] = []
    confusion: collections.Counter = collections.Counter()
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
            truth = [p for p in sim.persons[room["id"]] if p.present]
            stats["ticks"] += 1
            stats["presence_ok"] += room["presence"] == bool(truth)
            stats["count_ok"] += room["count"] == len(truth)
            stats[f"diff{room['count'] - len(truth):+d}"] += 1
            for p in truth:
                if not room["persons"]:
                    break
                d = [np.hypot(q["x"] - p.x, q["y"] - p.y) for q in room["persons"]]
                j = int(np.argmin(d))
                errors.append(d[j])
                if d[j] < 1.0 and p.posture != "walking":
                    est = room["persons"][j].get("breathing_bpm")
                    stats["breath_n"] += 1
                    if est is not None:
                        stats["breath_reported"] += 1
                        breath_errors.append(abs(est - p.breathing_bpm))
                if d[j] < 1.0:
                    stats["posture_n"] += 1
                    stats["posture_ok"] += room["persons"][j]["posture"] == p.posture
                    confusion[(str(p.posture), room["persons"][j]["posture"])] += 1
    T = max(stats["ticks"], 1)
    return {
        "persons": persons,
        "presence": stats["presence_ok"] / T,
        "count_exact": stats["count_ok"] / T,
        "count_diff": {k[4:]: v / T for k, v in sorted(stats.items()) if k.startswith("diff")},
        "location_median_m": float(np.median(errors)) if errors else None,
        "posture": stats["posture_ok"] / max(stats["posture_n"], 1),
        "breathing_reported": stats["breath_reported"] / max(stats["breath_n"], 1),
        "breathing_median_error_bpm": float(np.median(breath_errors)) if breath_errors else None,
        "confusion": confusion,
    }


def _print(r: dict) -> None:
    loc = f"{r['location_median_m']:.2f} m" if r["location_median_m"] is not None else "–"
    diffs = ", ".join(f"{k}: {v:.0%}" for k, v in r["count_diff"].items())
    print(f"\n== {r['persons']} person(s)")
    print(f"presence correct     {r['presence']:.0%}")
    print(f"count exactly right  {r['count_exact']:.0%}   (deviation: {diffs})")
    print(f"median position error {loc}")
    print(f"posture correct      {r['posture']:.0%}")
    be = r["breathing_median_error_bpm"]
    print(f"breathing reported   {r['breathing_reported']:.0%} of still-person ticks, "
          f"median error {'–' if be is None else f'{be:.1f} breaths/min'}")
    print("confusion (row = actual, column = detected):")
    print("            " + " ".join(f"{p:>8}" for p in POSTURES))
    for a in POSTURES:
        print(f"  {a:>8}  " + " ".join(f"{r['confusion'].get((a, b), 0):>8}" for b in POSTURES))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--persons", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--duration", type=float, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--threshold", type=float, default=None, help="presence_threshold overschrijven")
    args = ap.parse_args()
    det = {} if args.threshold is None else {"presence_threshold": args.threshold}
    for n in args.persons:
        _print(evaluate(n, args.duration, seed=args.seed, **det))


if __name__ == "__main__":
    main()
