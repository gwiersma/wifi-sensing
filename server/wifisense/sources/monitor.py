"""Use a Linux WiFi interface in monitor mode as an additional sensing receiver.

The radiotap header exposes each frame's received signal strength (RSSI) with
standard Linux drivers, including drivers without CSI support. This source
receives ESP-NOW sensing frames from ESP32 nodes and builds RSSI links from
each node to the interface. Tomography and presence detection use these
alongside CSI links.

This source requires host networking, CAP_NET_ADMIN and CAP_NET_RAW in the
container, and an adapter that supports monitor mode.
"""
from __future__ import annotations

import logging
import socket
import struct
import subprocess
import threading
import time
from typing import Callable

import numpy as np

from ..config import MonitorSource
from ..protocol import Sample, mac_str

log = logging.getLogger(__name__)

ETH_P_ALL = 0x0003

# Radiotap field alignment and size for fields 0 through 5
_RT_FIELDS = {0: (8, 8), 1: (1, 1), 2: (1, 1), 3: (2, 4), 4: (1, 2), 5: (1, 1)}


def parse_radiotap(frame: bytes) -> tuple[int | None, int]:
    """Return (rssi_dbm or None, radiotap header length)."""
    if len(frame) < 8:
        return None, 0
    _ver, _pad, rt_len = struct.unpack_from("<BBH", frame, 0)
    present = struct.unpack_from("<I", frame, 4)[0]
    first = present
    off = 8
    while present & (1 << 31):        # Additional presence bitmap words
        if off + 4 > rt_len:
            return None, rt_len
        present = struct.unpack_from("<I", frame, off)[0]
        off += 4
    if not first & (1 << 5):
        return None, rt_len
    for bit in range(6):
        if not first & (1 << bit):
            continue
        align, size = _RT_FIELDS[bit]
        off = (off + align - 1) & ~(align - 1)
        if bit == 5:
            if off >= rt_len:
                return None, rt_len
            return struct.unpack_from("<b", frame, off)[0], rt_len
        off += size
    return None, rt_len


def transmitter(frame: bytes, rt_len: int) -> str | None:
    hdr = frame[rt_len:]
    if len(hdr) < 16:
        return None
    fc = hdr[0]
    ftype = (fc >> 2) & 0x3
    if ftype == 1:   # Control frames such as ACK and CTS lack a transmitter address.
        return None
    return mac_str(hdr[10:16])


def setup_monitor(cfg: MonitorSource) -> None:
    iface = cfg.interface
    cmds = [["ip", "link", "set", "dev", iface, "down"],
            ["iw", "dev", iface, "set", "type", "monitor"],
            ["ip", "link", "set", "dev", iface, "up"]]
    if cfg.channel:
        cmds.append(["iw", "dev", iface, "set", "channel", str(cfg.channel)])
    for c in cmds:
        r = subprocess.run(c, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{' '.join(c)} failed: {r.stderr.strip()}")
    log.info("%s is in monitor mode%s", iface, f" on channel {cfg.channel}" if cfg.channel else "")


class MonitorReceiver(threading.Thread):
    def __init__(self, cfg: MonitorSource, sink: Callable[[Sample], None],
                 known_transmitters: Callable[[], set[str]]):
        super().__init__(daemon=True, name="monitor-rx")
        self.cfg = cfg
        self.sink = sink
        self.known = known_transmitters
        self.last: dict[str, float] = {}
        self.stop_flag = threading.Event()

    def run(self) -> None:
        try:
            if self.cfg.setup:
                setup_monitor(self.cfg)
            sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
            sock.bind((self.cfg.interface, 0))
            sock.settimeout(1.0)
        except (OSError, RuntimeError) as e:
            log.error("Could not start monitor source: %s", e)
            return
        log.info("Monitor source active on %s", self.cfg.interface)
        min_dt = 1.0 / self.cfg.max_rate_hz
        while not self.stop_flag.is_set():
            try:
                frame = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as e:
                log.error("Monitor socket error: %s", e)
                time.sleep(1)
                continue
            rssi, rt_len = parse_radiotap(frame)
            if rssi is None:
                continue
            tx = transmitter(frame, rt_len)
            if not tx or tx == self.cfg.mac:
                continue
            if not self.cfg.accept_unknown and tx not in self.known():
                continue
            now = time.monotonic()
            if now - self.last.get(tx, 0.0) < min_dt:
                continue
            self.last[tx] = now
            amp = np.array([10 ** (rssi / 20.0)], dtype=np.float32)
            self.sink(Sample(tx=tx, rx=self.cfg.mac, t=now, rssi=float(rssi), amplitude=amp))
