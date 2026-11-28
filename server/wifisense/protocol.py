"""Binary UDP protocol between the ESP32 nodes and the server.

Keep this protocol in sync with ``ws_pkt_hdr_t`` in firmware/main/main.c.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np

MAGIC = b"WSC1"
VERSION = 1
FLAG_FROM_AP = 0x01

HEADER = struct.Struct("<4sBB6s6sbbBBIHH")


def mac_str(raw: bytes) -> str:
    return ":".join(f"{b:02x}" for b in raw)


def mac_norm(mac: str) -> str:
    return mac.strip().lower().replace("-", ":")


@dataclass(slots=True)
class Sample:
    """One measurement on a transmitter-to-receiver link."""

    tx: str
    rx: str
    t: float              # Monotonic server time in seconds
    rssi: float
    amplitude: np.ndarray  # Amplitude per subcarrier, or one value for RSSI-only sources
    from_ap: bool = False


def parse_packet(data: bytes, t: float) -> Sample | None:
    if len(data) < HEADER.size or data[:4] != MAGIC:
        return None
    (_, version, flags, rx, tx, rssi, _noise, _chan, _res, _ts, _seq, csi_len) = HEADER.unpack_from(data)
    if version != VERSION or len(data) < HEADER.size + csi_len or csi_len < 2:
        return None
    raw = np.frombuffer(data, dtype=np.int8, count=csi_len - (csi_len % 2), offset=HEADER.size)
    iq = raw.astype(np.float32).reshape(-1, 2)
    # The ESP32 provides [imag, real] for each subcarrier.
    amplitude = np.hypot(iq[:, 0], iq[:, 1])
    return Sample(tx=mac_str(tx), rx=mac_str(rx), t=t, rssi=float(rssi),
                  amplitude=amplitude, from_ap=bool(flags & FLAG_FROM_AP))


def build_packet(tx: str, rx: str, rssi: int, csi: np.ndarray, seq: int = 0, flags: int = 0) -> bytes:
    """Build a firmware-format packet for tests and simulation."""
    txb = bytes(int(x, 16) for x in tx.split(":"))
    rxb = bytes(int(x, 16) for x in rx.split(":"))
    payload = np.asarray(csi, dtype=np.int8).tobytes()
    hdr = HEADER.pack(MAGIC, VERSION, flags, rxb, txb, rssi, -95, 6, 0, 0, seq & 0xFFFF, len(payload))
    return hdr + payload
