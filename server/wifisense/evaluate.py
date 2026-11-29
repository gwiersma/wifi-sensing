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


class Accuracy:
    def __init__(self):
        self.stats = collections.Counter()
        self.errors: list[float] = []
        self.breath_errors: list[float] = []
        self.confusion = collections.Counter()

    def observe(self, room: dict, truth: list[dict]) -> None:
        stats = self.stats
        stats["ticks"] += 1
        stats["presence_ok"] += room["presence"] == bool(truth)
        stats["count_ok"] += room["count"] == len(truth)
        stats[f"diff{room['count'] - len(truth):+d}"] += 1
        for person in truth:
            if not room["persons"]:
                break
            closest = min(room["persons"], key=lambda p: np.hypot(p["x"] - person["x"], p["y"] - person["y"]))
            distance = np.hypot(closest["x"] - person["x"], closest["y"] - person["y"])
            self.errors.append(distance)
            # Truth carries breathing_bpm only for still people (not walking or falling).
            if distance < 1.0 and person.get("breathing_bpm") is not None:
                stats["breath_n"] += 1
                if closest.get("breathing_bpm") is not None:
                    stats["breath_reported"] += 1
                    self.breath_errors.append(abs(closest["breathing_bpm"] - person["breathing_bpm"]))
            if distance < 1.0:
                stats["posture_n"] += 1
                stats["posture_ok"] += closest["posture"] == person["posture"]
                self.confusion[(person["posture"], closest["posture"])] += 1

    def report(self) -> dict:
        stats = self.stats
        ticks = max(stats["ticks"], 1)
        return {
            "presence": stats["presence_ok"] / ticks,
            "count_exact": stats["count_ok"] / ticks,
            "count_diff": {k[4:]: v / ticks for k, v in sorted(stats.items()) if k.startswith("diff")},
            "location_median_m": float(np.median(self.errors)) if self.errors else None,
            "posture": stats["posture_ok"] / max(stats["posture_n"], 1),
            "breathing_reported": stats["breath_reported"] / max(stats["breath_n"], 1),
            "breathing_median_error_bpm": float(np.median(self.breath_errors)) if self.breath_errors else None,
            "confusion": self.confusion,
        }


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


def _sim_house(persons: int, seed: int, data_dir: str | None = None, **detection):
    raw = {"data_dir": data_dir or tempfile.mkdtemp(prefix="wifisense-eval-"),
           "sources": {"simulator": {"enabled": True, "persons": persons}},
           "detection": detection,
           "rooms": [{"name": "Kamer", "width": 5, "depth": 4,
                      "zones": [{"name": "Couch", "x": 0.2, "y": 2.8, "width": 2.2, "depth": 1.0,
                                 "allow_lying": True}]}]}
    cfg = Config.model_validate(raw)
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    sim = Simulator(cfg, eng.ingest, lambda r, p: eng.sim_truth.__setitem__(r, p), seed=seed, start=t0)
    return cfg, eng, sim, t0


def _advance(cfg, eng, sim, t: float, seconds: float, on_tick=None) -> float:
    rate = cfg.sources.simulator.rate_hz
    dt = 1 / rate
    every = max(1, int(round(rate / cfg.detection.tick_hz)))
    n = 0
    end = t + seconds
    while t < end:
        t += dt
        n += 1
        sim.step(t, dt)
        if n % every == 0:
            st = eng.tick(t)
            if on_tick:
                on_tick(t, st)
    return t


def evaluate_falls(falls: int = 20, normal_minutes: float = 30.0, seed: int = 1, **detection) -> dict:
    """Detection rate on simulated falls, and false alarms during normal activity."""
    detection = {"fall_detection": True, **detection}
    rng = np.random.default_rng(seed)
    detected, latencies = 0, []
    for i in range(falls):
        cfg, eng, sim, t = _sim_house(1, seed + i, **detection)
        p = sim.persons["kamer"][0]
        p.until = t + 1e12                         # empty room first
        t = _advance(cfg, eng, sim, t, 3)
        eng.start_calibration(20)
        t = _advance(cfg, eng, sim, t, 25)
        p.present, p.x, p.y = True, 0.3, 2.0        # walk in, walk around
        p._new_target(t, 5, 4)
        p.until = 0
        t = _advance(cfg, eng, sim, t, rng.uniform(8, 20))
        while p.posture != "walking" or not (2.6 < p.x < 4.6 or p.y < 2.6):   # fall outside the couch
            t = _advance(cfg, eng, sim, t, 0.5)
        p.fall(t)
        fall_t = t
        hit = {}

        def watch(now, st, hit=hit):
            if st["rooms"][0]["possible_fall"] and "t" not in hit:
                hit["t"] = now
        t = _advance(cfg, eng, sim, t, cfg.detection.fall_confirm_s + 20, watch)
        if "t" in hit:
            detected += 1
            latencies.append(hit["t"] - fall_t)

    false_alarms = 0
    details: list = []
    for persons in (1, 2):
        cfg, eng, sim, t = _sim_house(persons, seed + 100 + persons, **detection)
        t = _advance(cfg, eng, sim, t, 3)
        eng.start_calibration(25)
        alarms: list = []
        seen = {"n": 0}

        def log_alarm(now, st, alarms=alarms, seen=seen, sim=sim):
            r = st["rooms"][0]
            if r["fall_events"] > seen["n"]:
                seen["n"] = r["fall_events"]
                alarms.append({"at": r["fall"], "truth": [(round(q.x, 1), round(q.y, 1), q.posture)
                                                           for q in sim.persons["kamer"] if q.present]})
        t = _advance(cfg, eng, sim, t, normal_minutes * 60 / 2, log_alarm)
        false_alarms += eng.state["rooms"][0]["fall_events"]
        details.extend(alarms)
    return {"falls": falls, "detected": detected,
            "latency_median_s": float(np.median(latencies)) if latencies else None,
            "false_alarms": false_alarms, "normal_minutes": normal_minutes, "false_alarm_details": details}


def print_report(r: dict, heading: str) -> None:
    loc = f"{r['location_median_m']:.2f} m" if r["location_median_m"] is not None else "–"
    diffs = ", ".join(f"{k}: {v:.0%}" for k, v in r["count_diff"].items())
    print(f"\n== {heading}")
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
    ap.add_argument("--threshold", type=float, default=None, help="Override presence_threshold.")
    ap.add_argument("--falls", type=int, default=0, help="Also evaluate fall detection with N simulated falls.")
    args = ap.parse_args()
    det = {} if args.threshold is None else {"presence_threshold": args.threshold}
    if args.falls:
        r = evaluate_falls(args.falls, seed=args.seed, **det)
        lat = "–" if r["latency_median_s"] is None else f"{r['latency_median_s']:.0f} s"
        print(f"\n== falls\ndetected            {r['detected']}/{r['falls']} (median latency {lat})")
        print(f"false alarms        {r['false_alarms']} in {r['normal_minutes']:.0f} min of normal activity")
    for n in args.persons:
        print_report(evaluate(n, args.duration, seed=args.seed, **det), f"{n} person(s)")


if __name__ == "__main__":
    main()
