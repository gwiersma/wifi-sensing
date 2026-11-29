"""Binary UDP protocol between the ESP32 nodes and the server.

Keep this protocol in sync with ``ws_pkt_hdr_t`` in firmware/main/main.c and
``ws_feature_hdr_t`` in firmware/main/ws_features.h.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np

MAGIC = b"WSC1"
VERSION = 1
FLAG_FROM_AP = 0x01

HEADER = struct.Struct("<4sBB6s6sbbBBIHH")

FEATURE_MAGIC = b"WSF1"
FEATURE_VERSION = 3
FEATURE_VERSIONS = (2, 3)
# v3 appends the receiver's WiFi channel to the v2 header; v2 nodes are still parsed.
FEATURE_HEADER_V2 = struct.Struct("<4sBB6s6sHHhHBBBB")
FEATURE_HEADER = struct.Struct("<4sBB6s6sHHhHBBBBB")
MAX_SUBCARRIERS = 192
BREATH_TOP_K = 16
BREATH_MAX_ROWS = 3
PROFILE_SCALE = 4096
VARIANCE_SCALE = 262144
RSSI_SCALE = 256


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
    channel: int | None = None   # Receiver's WiFi channel; None when the source does not know it


@dataclass(slots=True)
class FeatureSample:
    """One window of AGC-normalized profiles on a transmitter-to-receiver link."""

    tx: str
    rx: str
    t: float                     # Server arrival time, used as the window end
    from_ap: bool
    duration: float
    count: int
    rssi: float
    rssi_std: float
    valid_mask: np.ndarray
    profile: np.ndarray          # Population mean, in valid-subcarrier order
    variance: np.ndarray         # Population variance, in the same order
    channels: np.ndarray         # Breathing columns, indexed into the compact profile
    ages: np.ndarray             # Seconds before the end of the window
    breathing: np.ndarray       # Decimated profiles at those times
    # WSF1 v2 headers carry no channel byte, so this stays None for v2 packets.
    channel: int | None = None


def parse_packet(data: bytes, t: float) -> Sample | FeatureSample | None:
    if data[:4] == FEATURE_MAGIC:
        return _parse_features(data, t)
    if len(data) < HEADER.size or data[:4] != MAGIC:
        return None
    (_, version, flags, rx, tx, rssi, _noise, chan, _res, _ts, _seq, csi_len) = HEADER.unpack_from(data)
    if version != VERSION or len(data) < HEADER.size + csi_len or csi_len < 2:
        return None
    raw = np.frombuffer(data, dtype=np.int8, count=csi_len - (csi_len % 2), offset=HEADER.size)
    iq = raw.astype(np.float32).reshape(-1, 2)
    # The ESP32 provides [imag, real] for each subcarrier.
    amplitude = np.hypot(iq[:, 0], iq[:, 1])
    return Sample(tx=mac_str(tx), rx=mac_str(rx), t=t, rssi=float(rssi),
                  amplitude=amplitude, from_ap=bool(flags & FLAG_FROM_AP),
                  channel=chan or None)


def build_packet(tx: str, rx: str, rssi: int, csi: np.ndarray, seq: int = 0, flags: int = 0,
                 channel: int = 6) -> bytes:
    """Build a firmware-format packet for tests and simulation."""
    txb = bytes(int(x, 16) for x in tx.split(":"))
    rxb = bytes(int(x, 16) for x in rx.split(":"))
    payload = np.asarray(csi, dtype=np.int8).tobytes()
    hdr = HEADER.pack(MAGIC, VERSION, flags, rxb, txb, rssi, -95, channel, 0, 0, seq & 0xFFFF, len(payload))
    return hdr + payload


def _parse_features(data: bytes, t: float) -> FeatureSample | None:
    if len(data) < FEATURE_HEADER_V2.size:
        return None
    version = data[4]
    header = FEATURE_HEADER if version == 3 else FEATURE_HEADER_V2
    if version not in FEATURE_VERSIONS or len(data) < header.size:
        return None
    (_, _, flags, rx, tx, duration, count, rssi, rssi_std,
     width, k, rows, variance_shift, *chan) = header.unpack_from(data)
    if ( not 250 <= duration <= 500 or not count
            or not 4 <= width <= MAX_SUBCARRIERS or k > BREATH_TOP_K
            or rows > min(count, BREATH_MAX_ROWS) or bool(k) != bool(rows)
            or variance_shift > 10 or rssi > 127 * RSSI_SCALE
            or rssi_std > 128 * RSSI_SCALE):
        return None
    offset = header.size
    mask_len = (width + 7) // 8
    if len(data) < offset + mask_len:
        return None
    mask_bits = np.unpackbits(np.frombuffer(data, np.uint8, mask_len, offset), bitorder="little")
    mask = mask_bits[:width].astype(bool)
    n = int(mask.sum())
    offset += mask_len
    if n < 4 or k > n or mask_bits[width:].any() or len(data) != offset + 4 * n + k + 2 * rows * (1 + k):
        return None
    moments = np.frombuffer(data, "<u2", 2 * n, offset).reshape(2, n).astype(np.float32)
    offset += 4 * n
    channels = np.frombuffer(data, np.uint8, k, offset)
    if k and (channels.max() >= n or len(set(channels)) != k):
        return None
    measurements = np.frombuffer(data, "<u2", rows * (1 + k), offset + k).reshape(rows, 1 + k)
    ages = measurements[:, 0]
    if rows and (ages[0] > duration or np.any(ages[1:] >= ages[:-1])):
        return None
    return FeatureSample(
        mac_str(tx), mac_str(rx), t, bool(flags & FLAG_FROM_AP), duration / 1000, count,
        rssi / RSSI_SCALE, rssi_std / RSSI_SCALE, mask, moments[0] / PROFILE_SCALE,
        moments[1] * (2 ** variance_shift / VARIANCE_SCALE), channels, ages / 1000,
        measurements[:, 1:].astype(np.float32) / PROFILE_SCALE,
        channel=(chan[0] or None) if chan else None,
    )


def build_feature_packet(sample: FeatureSample, version: int = FEATURE_VERSION) -> bytes:
    """Encode the same window summary as the firmware for simulation and tests.

    ``version=2`` builds the legacy header without a channel byte."""
    s = sample
    tx = bytes.fromhex(s.tx.replace(":", ""))
    rx = bytes.fromhex(s.rx.replace(":", ""))
    shift = 0
    while np.max(s.variance) * (VARIANCE_SCALE >> shift) > 65535 and shift < 10:
        shift += 1
    fields = [
        FEATURE_MAGIC, version, FLAG_FROM_AP if s.from_ap else 0, rx, tx,
        round(s.duration * 1000), s.count, round(s.rssi * RSSI_SCALE),
        round(s.rssi_std * RSSI_SCALE), len(s.valid_mask), len(s.channels), len(s.ages), shift,
    ]
    if version == 3:
        header = FEATURE_HEADER.pack(*fields, s.channel or 0)
    elif version == 2:
        header = FEATURE_HEADER_V2.pack(*fields)
    else:
        raise ValueError(f"unsupported WSF1 version {version}")
    mask = np.packbits(s.valid_mask, bitorder="little").tobytes()
    profile = _quantize(s.profile, PROFILE_SCALE)
    variance = _quantize(s.variance, VARIANCE_SCALE >> shift)
    rows = _quantize(np.column_stack((s.ages * 1000, s.breathing * PROFILE_SCALE)), 1)
    return header + mask + profile + variance + s.channels.astype(np.uint8).tobytes() + rows


def _quantize(values: np.ndarray, scale: int) -> bytes:
    return np.clip(np.round(values * scale), 0, 65535).astype("<u2").tobytes()
