"""Compare detections against simulator ground truth.

    python -m wifisense.evaluate --mode both --persons 1 2 3 --duration 300

Run faster than real time using a simulated clock. Calibrate the empty room,
then record the following metrics on each tick.

  * Presence accuracy (yes or no for each room)
  * Exact count accuracy and the distribution of count errors
  * Median position error in meters for the nearest detection
  * Posture accuracy and a confusion matrix
  * Breathing coverage and median absolute error in breaths per minute
  * UDP payload bytes per second per node and server process CPU time
    for packet decoding, ingestion, and detection ticks
"""
from __future__ import annotations

import argparse
import collections
import tempfile
from time import process_time_ns

import numpy as np

from .config import Config
from .engine import Engine
from .posture import POSTURES
from .protocol import parse_packet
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
             warmup: float = 60.0, *, features: bool = False,
             feature_window_ms: int = 500, **detection) -> dict:
    raw = {"data_dir": tempfile.mkdtemp(prefix="wifisense-eval-"),
           "sources": {"simulator": {"enabled": True, "persons": persons, "features": features,
                                     "feature_window_ms": feature_window_ms}},
           "detection": detection,
           "rooms": rooms or [{"name": "Kamer", "width": 5, "depth": 4}]}
    cfg = Config.model_validate(raw)
    prepare_config(cfg)
    eng = Engine(cfg)
    t0 = 1000.0
    payload_bytes: collections.Counter = collections.Counter()
    ingest_ns = tick_ns = 0

    def receive(packet: bytes, now: float) -> None:
        nonlocal ingest_ns
        payload_bytes[packet[6:12]] += len(packet)  # Receiver MAC is the sending node in both formats.
        start_ns = process_time_ns()
        sample = parse_packet(packet, now)
        if sample is not None:
            eng.ingest(sample)
        ingest_ns += process_time_ns() - start_ns

    sim = Simulator(cfg, eng.ingest, lambda r, p: eng.sim_truth.__setitem__(r, p), seed=seed, start=t0,
                    datagram_sink=receive)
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
        start_ns = process_time_ns()
        st = eng.tick(t)
        tick_ns += process_time_ns() - start_ns
        if t < t0 + warmup:
            continue
        for room in st["rooms"]:
            accuracy.observe(room, eng.sim_truth[room["id"]])
    return {
        "persons": persons,
        "mode": "features" if features else "raw",
        "payload_bytes_s_node": sum(payload_bytes.values()) / max(len(payload_bytes), 1) / max(t - t0, dt),
        "ingest_cpu_s": ingest_ns / 1e9,
        "tick_cpu_s": tick_ns / 1e9,
        **accuracy.report(),
    }


def _sim_house(persons: int, seed: int, data_dir: str | None = None, *,
               features: bool = False, feature_window_ms: int = 500, **detection):
    raw = {"data_dir": data_dir or tempfile.mkdtemp(prefix="wifisense-eval-"),
           "sources": {"simulator": {"enabled": True, "persons": persons, "features": features,
                                     "feature_window_ms": feature_window_ms}},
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
    if "mode" in r:
        print(f"UDP payload           {r['payload_bytes_s_node']:.0f} bytes/s per node")
        print(f"server CPU            {r['ingest_cpu_s']:.2f} s decode + ingest, {r['tick_cpu_s']:.2f} s tick")
    print(f"presence correct     {r['presence']:.2%}")
    print(f"count exactly right  {r['count_exact']:.2%}   (deviation: {diffs})")
    print(f"median position error {loc}")
    print(f"posture correct      {r['posture']:.2%}")
    be = r["breathing_median_error_bpm"]
    print(f"breathing reported   {r['breathing_reported']:.2%} of still-person ticks, "
          f"median error {'–' if be is None else f'{be:.2f} breaths/min'}")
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
    ap.add_argument("--kinds", action="store_true", help="Evaluate adult/child/pet classification.")
    ap.add_argument("--falls", type=int, default=0, help="Also evaluate fall detection with N simulated falls.")
    ap.add_argument("--mode", choices=("raw", "features", "both"), default="raw")
    ap.add_argument("--feature-window-ms", type=int, default=500)
    args = ap.parse_args()
    if not 250 <= args.feature_window_ms <= 500:
        ap.error("--feature-window-ms must be between 250 and 500")
    det = {} if args.threshold is None else {"presence_threshold": args.threshold}
    if args.kinds:
        r = evaluate_kinds()
        print("\n== body class (adult / child / pet)")
        for kind in ("adult", "child", "pet"):
            k = r[kind]
            print(f"{kind:6s} correct when known {k['accuracy_when_known']:.0%}  unknown {k['unknown_share']:.0%}  {k['row']}")
        print(f"pet alone counted as 'someone present': {r['pet_only_false_presence']:.0%} of ticks")
    modes = ("raw", "features") if args.mode == "both" else (args.mode,)
    for mode in modes:
        options = {"features": mode == "features", "feature_window_ms": args.feature_window_ms, **det}
        if args.falls:
            r = evaluate_falls(args.falls, seed=args.seed, **options)
            lat = "–" if r["latency_median_s"] is None else f"{r['latency_median_s']:.0f} s"
            print(f"\n== falls, {mode}\ndetected            {r['detected']}/{r['falls']} (median latency {lat})")
            print(f"false alarms        {r['false_alarms']} in {r['normal_minutes']:.0f} min of normal activity")
        for n in args.persons:
            print_report(evaluate(n, args.duration, seed=args.seed, **options), f"{n} person(s), {mode}")


if __name__ == "__main__":
    main()


def evaluate_kinds(seconds: float = 240.0, seeds=(1, 2, 3)) -> dict:
    """Body-class accuracy (adult / child / pet) and pet-only false presence."""
    import tempfile
    confusion: collections.Counter = collections.Counter()
    pet_only_ticks = pet_only_present = 0
    for kind in ("adult", "child", "pet"):
        for seed in seeds:
            sc = {"enabled": True, "persons": int(kind == "adult"), "children": int(kind == "child"),
                  "pets": int(kind == "pet")}
            cfg = Config.model_validate({"data_dir": tempfile.mkdtemp(prefix="wifisense-eval-"),
                                         "sources": {"simulator": sc},
                                         "rooms": [{"name": "Kamer", "width": 5, "depth": 4}]})
            prepare_config(cfg)
            eng = Engine(cfg)
            t = 1000.0
            sim = Simulator(cfg, eng.ingest, lambda r, p: None, seed=seed, start=t)
            p = sim.persons["kamer"][0]
            t = _advance(cfg, eng, sim, t, 3)
            eng.start_calibration(25)
            t = _advance(cfg, eng, sim, t, 40)

            def observe(now, st, p=p, kind=kind):
                nonlocal pet_only_ticks, pet_only_present
                if not p.present:
                    return
                room = st["rooms"][0]
                if kind == "pet":
                    pet_only_ticks += 1
                    pet_only_present += bool(room["presence"])
                near = [q for q in room["persons"] if np.hypot(q["x"] - p.x, q["y"] - p.y) < 1.2]
                if near:
                    confusion[(kind, near[0].get("body_class", "unknown"))] += 1
            _advance(cfg, eng, sim, t, seconds, observe)
    out = {}
    for kind in ("adult", "child", "pet"):
        row = {c: confusion[(kind, c)] for c in ("adult", "child", "pet", "unknown")}
        n = sum(row.values())
        known = n - row["unknown"]
        out[kind] = {"n": n, "unknown_share": row["unknown"] / max(n, 1),
                     "accuracy_when_known": row[kind] / max(known, 1), "row": row}
    out["pet_only_false_presence"] = pet_only_present / max(pet_only_ticks, 1)
    return out
