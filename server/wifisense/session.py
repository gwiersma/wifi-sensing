"""Record and replay timestamped CSI sessions without storing unknown links."""
from __future__ import annotations

import asyncio
import gzip
import itertools
import json
import logging
import math
import os
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import BinaryIO

import numpy as np

from .config import Config
from .engine import Engine
from .evaluate import Accuracy
from .protocol import FeatureSample, Sample, mac_str
from .sources.simulator import Simulator, prepare_config

log = logging.getLogger(__name__)

MAGIC = b"WIFISENSE-CSI-1\n"
RECORD = struct.Struct("<BdH")  # Kind, seconds relative to recording start, byte size.
SAMPLE = struct.Struct("<6s6sfB")  # Transmitter, receiver, RSSI, AP flag, then float32 amplitudes.
MEASUREMENT, TRUTH = 1, 2
MAX_LAYOUT = 1024 * 1024


class SessionWriter:
    def __init__(self, stream: BinaryIO, engine: Engine, start: float):
        self.stream = stream
        self.rooms = engine.rooms
        self.start = start
        self.last = 0.0
        self.count = 0
        self.skipped_features = False
        self.closed = False
        self.lock = threading.Lock()
        self.allowed = set()
        for rt in self.rooms.values():
            room = rt.room
            nodes = [n for n in rt.positions.values() if not room.is_blocked(n.x, n.y)]
            for a, b in itertools.combinations(nodes, 2):
                if not rt._link_excluded(a, b):
                    self.allowed.update(((a.mac, b.mac), (b.mac, a.mac)))
        cfg = engine.cfg
        snapshot = {
            "floors": [floor.model_dump() for floor in cfg.floors],
            "rooms": [room.model_dump() for room in cfg.rooms],
            "detection": cfg.detection.model_dump(),
            "sources": {"monitor": cfg.sources.monitor.model_dump(exclude={"interface", "setup", "accept_unknown"})},
        }
        encoded = json.dumps(snapshot).encode()
        if len(encoded) >= MAX_LAYOUT:
            raise ValueError("The layout is too large for a CSI session")
        stream.write(MAGIC + encoded + b"\n")

    def _write(self, kind: int, when: float, payload: bytes) -> None:
        with self.lock:
            if self.closed:
                return
            self.last = max(self.last, when - self.start)
            self.stream.write(RECORD.pack(kind, self.last, len(payload)) + payload)
            self.count += kind == MEASUREMENT

    def sample(self, sample: Sample | FeatureSample) -> None:
        if isinstance(sample, FeatureSample):
            # The session format stores raw CSI only; WSF1 feature windows are skipped.
            if not self.skipped_features:
                self.skipped_features = True
                log.warning("Skipping WSF1 feature packets: sessions record raw CSI only (build nodes with WS_SEND_RAW)")
            return
        if (sample.tx, sample.rx) not in self.allowed:
            return
        tx = bytes.fromhex(sample.tx.replace(":", ""))
        rx = bytes.fromhex(sample.rx.replace(":", ""))
        payload = SAMPLE.pack(tx, rx, sample.rssi, sample.from_ap) + np.asarray(sample.amplitude, dtype="<f4").tobytes()
        self._write(MEASUREMENT, sample.t, payload)

    def truth(self, room_id: str, persons: list[dict], when: float) -> None:
        room = self.rooms[room_id].room
        public_positions = [p for p in persons if not room.is_blocked(p["x"], p["y"])]
        self._write(TRUTH, when, json.dumps([room_id, public_positions], separators=(",", ":")).encode())

    def close(self) -> None:
        with self.lock:
            self.closed = True


async def record(cfg: Config, output: Path, duration: float) -> int:
    if cfg.sources.simulator.enabled:
        prepare_config(cfg)
    engine = Engine(cfg)  # Load the current layout.json before selecting links.
    if not any(source.enabled for source in (cfg.sources.simulator, cfg.sources.udp, cfg.sources.monitor)):
        raise ValueError("No CSI source is enabled in the configuration")
    with open(output, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as target:
        with gzip.GzipFile(fileobj=target, mode="wb", filename="") as stream:
            start = time.monotonic()
            writer = SessionWriter(stream, engine, start)
            transport = simulator = monitor = None
            try:
                if cfg.sources.udp.enabled:
                    from .sources.udp import start_udp
                    transport = await start_udp(cfg.sources.udp.host, cfg.sources.udp.port, writer.sample)
                if cfg.sources.monitor.enabled:
                    from .sources.monitor import MonitorReceiver
                    settings = cfg.sources.monitor.model_copy(update={"accept_unknown": False})
                    monitor = MonitorReceiver(settings, writer.sample, lambda: set(cfg.all_positions()))
                    monitor.start()
                if cfg.sources.simulator.enabled:
                    def save_truth(room, persons):
                        writer.truth(room, persons, sim_time)

                    async def simulate() -> None:
                        nonlocal sim_time
                        last = start
                        while True:
                            await asyncio.sleep(1 / cfg.sources.simulator.rate_hz)
                            sim_time = time.monotonic()
                            sim.step(sim_time, sim_time - last)
                            last = sim_time

                    sim_time = start
                    sim = Simulator(cfg, writer.sample, save_truth, start=start)
                    simulator = asyncio.create_task(simulate())
                if simulator:
                    await asyncio.wait_for(asyncio.shield(simulator), timeout=duration)
                else:
                    await asyncio.sleep(duration)
            except TimeoutError:
                pass
            finally:
                if transport:
                    transport.close()
                if monitor:
                    monitor.stop_flag.set()
                if simulator:
                    simulator.cancel()
                    await asyncio.gather(simulator, return_exceptions=True)
                writer.close()
            return writer.count


def _records(stream: BinaryIO):
    previous = 0.0
    while header := stream.read(RECORD.size):
        if len(header) != RECORD.size:
            raise ValueError("Truncated CSI session record")
        kind, elapsed, length = RECORD.unpack(header)
        if not math.isfinite(elapsed) or elapsed < previous:
            raise ValueError("Invalid CSI session timestamp")
        payload = stream.read(length)
        if len(payload) != length:
            raise ValueError("Truncated CSI session payload")
        yield elapsed, kind, payload
        previous = elapsed


def replay(path: Path, *, speed: float = 1) -> tuple[dict, int, Accuracy]:
    """Run the engine at the recorded times. Speed affects wall-clock waiting only."""
    count = 0
    accuracy = Accuracy()
    with gzip.open(path, "rb") as stream, tempfile.TemporaryDirectory(prefix="wifisense-replay-") as data_dir:
        if stream.read(len(MAGIC)) != MAGIC:
            raise ValueError("Unknown CSI session format")
        layout = stream.readline(MAX_LAYOUT)
        if not layout.endswith(b"\n"):
            raise ValueError("Missing or oversized CSI session layout")
        cfg = Config.model_validate({**json.loads(layout), "data_dir": data_dir})
        if cfg.detection.tick_hz <= 0 or not math.isfinite(cfg.detection.tick_hz):
            raise ValueError("Invalid tick rate in CSI session")
        engine = Engine(cfg)
        start = time.monotonic()
        epoch = 1.0
        engine.started = epoch
        period = 1 / cfg.detection.tick_hz
        tick_index = 0

        def tick_until(elapsed: float, inclusive: bool) -> None:
            nonlocal tick_index
            while tick_index * period < elapsed or (inclusive and tick_index * period == elapsed):
                timestamp = tick_index * period
                if speed:
                    time.sleep(max(0, start + timestamp / speed - time.monotonic()))
                for room in engine.tick(epoch + timestamp)["rooms"]:
                    if room["id"] in engine.sim_truth:
                        accuracy.observe(room, engine.sim_truth[room["id"]])
                tick_index += 1

        elapsed = 0.0
        for elapsed, group in itertools.groupby(_records(stream), key=lambda item: item[0]):
            tick_until(elapsed, False)
            if speed:
                time.sleep(max(0, start + elapsed / speed - time.monotonic()))
            for _, kind, payload in group:
                if kind == MEASUREMENT and len(payload) > SAMPLE.size and (len(payload) - SAMPLE.size) % 4 == 0:
                    tx, rx, rssi, ap = SAMPLE.unpack_from(payload)
                    amplitude = np.frombuffer(payload, offset=SAMPLE.size, dtype="<f4")
                    if not math.isfinite(rssi) or not np.isfinite(amplitude).all():
                        raise ValueError("Invalid CSI measurement")
                    engine.ingest(Sample(mac_str(tx), mac_str(rx), epoch + elapsed, rssi, amplitude, bool(ap)))
                    count += 1
                elif kind == TRUTH:
                    room, persons = json.loads(payload)
                    if room in engine.rooms:
                        engine.sim_truth[room] = persons
                else:
                    raise ValueError("Invalid CSI session record")
            tick_until(elapsed, True)
        # Emit a final state when the last sample falls between scheduled ticks.
        final = engine.state if (tick_index - 1) * period == elapsed else engine.tick(epoch + elapsed)
    return final, count, accuracy
