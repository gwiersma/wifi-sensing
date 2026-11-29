"""Benchmark the server's own work for a simulated house.

    python -m wifisense.bench --rooms 3 --nodes 4 --rate 20 --mode features

Generates realistic traffic with the simulator (not timed), then measures only
what the server does per packet (``Engine.ingest``) and per tick
(``Engine.tick``), split by stage with cProfile. Reports CPU as a percentage of
one core of *this* machine, plus peak memory.

Rule of thumb for a Raspberry Pi Zero 2 W / Pi 3 (Cortex-A53, 1-1.4 GHz):
roughly 6-8x slower per core than a modern x86 desktop core, so multiply the
reported percentage by ~7. Measure on the real device when possible.
"""
from __future__ import annotations

import argparse
import cProfile
import json
import pstats
import resource
import tempfile
import time

from .config import Config
from .engine import Engine
from .sources.simulator import Simulator, prepare_config

STAGES = {
    "ingest": ("engine.py", "ingest"),
    "link features": ("link.py", "features"),
    "tomography": ("tomography.py", "detect"),
    "breathing": ("engine.py", "_update_breathing"),
    "posture": ("engine.py", "_posture_features"),
    "falls": ("engine.py", "_update_falls"),
    "state build": ("engine.py", "_build_state"),
}


def run(rooms: int = 3, nodes: int = 4, rate: float = 20.0, mode: str = "features",
        duration: float = 120.0, people: int = 3, seed: int = 1, profile: bool = True,
        performance: str = "normal") -> dict:
    room_cfg = [{"name": f"Room {i + 1}", "width": 5, "depth": 4} for i in range(rooms)]
    cfg = Config.model_validate({
        "performance": performance,
        "data_dir": tempfile.mkdtemp(prefix="wifisense-bench-"),
        "rooms": room_cfg,
        "sources": {"simulator": {"enabled": True, "persons": people, "rate_hz": rate,
                                  "features": mode == "features"}},
        "detection": {"fall_detection": True},
    })
    prepare_config(cfg)
    for r in cfg.rooms:                      # keep the requested number of nodes per room
        r.nodes = r.nodes[:nodes]
    eng = Engine(cfg)

    timers = {"ingest": 0.0, "tick": 0.0}
    packets = 0
    orig_ingest = eng.ingest

    def timed_ingest(sample):
        nonlocal packets
        t0 = time.perf_counter()
        orig_ingest(sample)
        timers["ingest"] += time.perf_counter() - t0
        packets += 1

    t = 1000.0
    sim = Simulator(cfg, timed_ingest, lambda r, p: None, seed=seed, start=t)
    dt = 1.0 / rate
    tick_every = max(1, int(round(rate / cfg.detection.tick_hz)))
    prof = cProfile.Profile() if profile else None
    n = 0
    end = t + duration
    eng.start_calibration(20)
    while t < end:
        t += dt
        n += 1
        if prof:
            prof.disable()
        sim.step(t, dt)
        if n % tick_every == 0:
            t0 = time.perf_counter()
            if prof:
                prof.enable()
            eng.tick(t)
            if prof:
                prof.disable()
            timers["tick"] += time.perf_counter() - t0
    busy = timers["ingest"] + timers["tick"]
    out = {
        "rooms": rooms, "nodes_per_room": nodes, "rate_hz": rate, "mode": mode, "performance": performance,
        "duration_s": duration,
        "packets_per_s": round(packets / duration, 1),
        "cpu_percent_of_one_core": round(100 * busy / duration, 2),
        "ingest_us_per_packet": round(1e6 * timers["ingest"] / max(packets, 1), 1),
        "tick_ms": round(1000 * timers["tick"] / max(n // tick_every, 1), 2),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
    }
    if prof:
        stats = pstats.Stats(prof)
        stages = {}
        for name, (fname, func) in STAGES.items():
            total = sum(v[3] for k, v in stats.stats.items() if k[0].endswith(fname) and k[2] == func)
            stages[name] = round(100 * total / duration, 3)
        out["tick_stage_cpu_percent"] = stages
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rooms", type=int, default=3)
    ap.add_argument("--nodes", type=int, default=4, help="nodes per room (max 6 in the simulator layout)")
    ap.add_argument("--rate", type=float, default=20.0)
    ap.add_argument("--mode", choices=("raw", "features"), default="features")
    ap.add_argument("--duration", type=float, default=120.0)
    ap.add_argument("--people", type=int, default=3)
    ap.add_argument("--performance", choices=("normal", "low"), default="normal")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = run(a.rooms, a.nodes, a.rate, a.mode, a.duration, a.people, performance=a.performance)
    if a.json:
        print(json.dumps(r))
        return
    for k, v in r.items():
        print(f"{k:28s} {v}")


if __name__ == "__main__":
    main()
