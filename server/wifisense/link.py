"""Compute a disturbance score from raw CSI and RSSI for each link.

A person on or near the line between a transmitter and receiver changes
the channel in two ways.

* **Motion** causes rapid fluctuations in each subcarrier's amplitude over time.
* **Presence** shifts the mean amplitude profile and RSSI away from the
  empty-room baseline, even when the person stays still.

Normalize both effects against the baseline using z-scores so that scores
are comparable across links.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from itertools import islice

import numpy as np

from .protocol import Sample

EPS = 1e-6
NOISE_Z = 2.0
RATE_INTERVAL_S = 1.0


@dataclass
class LinkFeatures:
    motion: float        # Normalized variance over time
    profile: np.ndarray  # Mean normalized amplitude profile
    rssi: float
    n: int


@dataclass
class Baseline:
    profile: np.ndarray
    rssi: float
    motion_mu: float
    motion_sigma: float
    static_mu: float
    static_sigma: float
    rssi_sigma: float
    calibrated: bool = False

    def to_dict(self) -> dict:
        return {
            "profile": self.profile.tolist(), "rssi": self.rssi,
            "motion_mu": self.motion_mu, "motion_sigma": self.motion_sigma,
            "static_mu": self.static_mu, "static_sigma": self.static_sigma,
            "rssi_sigma": self.rssi_sigma, "calibrated": self.calibrated,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Baseline":
        return cls(profile=np.asarray(d["profile"], dtype=np.float32), rssi=d["rssi"],
                   motion_mu=d["motion_mu"], motion_sigma=d["motion_sigma"],
                   static_mu=d["static_mu"], static_sigma=d["static_sigma"],
                   rssi_sigma=d.get("rssi_sigma", 1.5), calibrated=d.get("calibrated", True))


@dataclass
class LinkScore:
    motion: float   # >= 0, motion z-score
    static: float   # >= 0, z-score of profile deviation plus RSSI attenuation
    total: float


def static_deviation(profile: np.ndarray, base: np.ndarray) -> float:
    if profile.shape != base.shape:
        return 0.0
    return float(np.sqrt(np.mean((profile - base) ** 2)))


@dataclass
class Link:
    tx: str
    rx: str
    buffer_s: float = 6.0
    samples: deque = field(default_factory=deque)   # (t, profile, rssi)
    n_sub: int | None = None
    valid_mask: np.ndarray | None = None
    baseline: Baseline | None = None
    last_t: float = 0.0
    count: int = 0
    rate_hz: float = 0.0
    from_ap: bool = False
    _rate_started: float | None = field(default=None, init=False)
    _rate_start_count: int = field(default=0, init=False)
        # Automatic baseline used without explicit calibration
    _auto: list = field(default_factory=list)
        # Samples collected during calibration
    _calib: list | None = None
    _calib_start_count: int = field(default=0, init=False)
    _calib_last_count: int = field(default=0, init=False)

    @property
    def key(self) -> tuple[str, str]:
        return (self.tx, self.rx)

    @property
    def rssi_only(self) -> bool:
        return self.n_sub == 1

    # ---------------------------------------------------------------- ingest
    def add(self, s: Sample) -> None:
        amp = s.amplitude
        if self.n_sub is None:
            self.n_sub = len(amp)
        if len(amp) != self.n_sub:
            return  # Stick to one frame format (e.g. HT or legacy).
        if self.n_sub == 1:
            profile = np.array([s.rssi], dtype=np.float32)
        else:
            if self.valid_mask is None:
                # Guard and null subcarriers have near-zero amplitude.
                self.valid_mask = amp > 1.0
                if self.valid_mask.sum() < 4:
                    self.valid_mask = None
                    return
            a = amp[self.valid_mask]
            profile = (a / (a.mean() + EPS)).astype(np.float32)  # Remove AGC gain.
        self.count += 1
        if self._rate_started is None or s.t - self.last_t > self.buffer_s:
            self.rate_hz = 0.0
            self._rate_started = s.t
            self._rate_start_count = self.count
        elif (elapsed := s.t - self._rate_started) >= RATE_INTERVAL_S:
            # A burst of UDP datagrams can have nearly identical receive times.
            self.rate_hz = (self.count - self._rate_start_count) / elapsed
            self._rate_started = s.t
            self._rate_start_count = self.count
        self.last_t = s.t
        self.from_ap = self.from_ap or s.from_ap
        self.samples.append((s.t, profile, s.rssi))
        while self.samples and s.t - self.samples[0][0] > self.buffer_s:
            self.samples.popleft()

    # -------------------------------------------------------------- features
    def features(self, now: float, window_s: float, *, since_count: int = 0) -> LinkFeatures | None:
        start = max(0, len(self.samples) - (self.count - since_count))
        rows = [(p, r) for (t, p, r) in islice(self.samples, start, None) if now - t <= window_s]
        if len(rows) < 4:
            return None
        P = np.stack([p for p, _ in rows])
        R = np.array([r for _, r in rows], dtype=np.float32)
        if self.rssi_only:
            motion = float(R.std())
        else:
            # Average the temporal standard deviation across subcarriers.
            motion = float(P.std(axis=0).mean())
        return LinkFeatures(motion=motion, profile=P.mean(axis=0), rssi=float(R.mean()), n=len(rows))

    def score(self, f: LinkFeatures) -> LinkScore:
        b = self.baseline
        if b is None or b.profile.shape != f.profile.shape:
            return LinkScore(0.0, 0.0, 0.0)
        m = (f.motion - b.motion_mu) / max(b.motion_sigma, EPS)
        if self.rssi_only:
            s = 0.0
        else:
            s = (static_deviation(f.profile, b.profile) - b.static_mu) / max(b.static_sigma, EPS)
        # RSSI attenuation from a person on the direct path.
        r = (b.rssi - f.rssi) / max(b.rssi_sigma, 0.5)
        # Log compression limits the influence of strong links and preserves
        # the ratios between links for posture estimation.
        # Count only deviations above the noise floor (NOISE_Z standard deviations).
        motion = _compress(m - NOISE_Z)
        static = _compress(max(s - NOISE_Z, 0.0) + 0.5 * max(r - NOISE_Z, 0.0))
        return LinkScore(motion, static, motion + static)

    # -------------------------------------------------------------- baseline
    def start_calibration(self) -> None:
        self._calib = []
        self._calib_start_count = self._calib_last_count = self.count

    def collect_calibration(self, now: float, window_s: float) -> None:
        if self._calib is None or self.count == self._calib_last_count:
            return
        # Only use data received since the calibration started, and collect
        # a window once even if several engine ticks occur without new CSI.
        f = self.features(now, window_s, since_count=self._calib_start_count)
        if f is not None:
            self._calib.append(f)
            self._calib_last_count = self.count

    def finish_calibration(self) -> bool:
        feats, self._calib = self._calib, None
        if not feats or len(feats) < 5:
            return False
        self.baseline = _baseline_from(feats, calibrated=True)
        return True

    def update_auto_baseline(self, f: LinkFeatures, sc: LinkScore, tick_hz: float, adapt_s: float) -> None:
        """Without explicit calibration, build a baseline from the first ~30 s
        and then adjust it very slowly when the link is quiet."""
        if self.baseline is None:
            self._auto.append(f)
            if len(self._auto) >= max(10, int(30 * tick_hz)):
                # Treat the quietest half as empty-room samples.
                feats = sorted(self._auto, key=lambda x: x.motion)[: len(self._auto) // 2]
                self.baseline = _baseline_from(feats, calibrated=False)
                self._auto = []
            return
        b = self.baseline
        if sc.total > 1.0 or b.profile.shape != f.profile.shape:
            return
        a = 1.0 / max(adapt_s * tick_hz, 1.0)
        b.profile = (1 - a) * b.profile + a * f.profile
        b.rssi = (1 - a) * b.rssi + a * f.rssi
        b.motion_mu = (1 - a) * b.motion_mu + a * f.motion


def _compress(z: float) -> float:
    return float(3.0 * np.log1p(max(z, 0.0) / 3.0))


def _baseline_from(feats: list[LinkFeatures], calibrated: bool) -> Baseline:
    shapes = {f.profile.shape for f in feats}
    shape = max(shapes, key=lambda sh: sum(f.profile.shape == sh for f in feats))
    feats = [f for f in feats if f.profile.shape == shape]
    profile = np.mean([f.profile for f in feats], axis=0)
    motions = np.array([f.motion for f in feats])
    statics = np.array([static_deviation(f.profile, profile) for f in feats])
    rssis = np.array([f.rssi for f in feats])
    return Baseline(
        profile=profile.astype(np.float32),
        rssi=float(rssis.mean()),
        motion_mu=float(motions.mean()),
        motion_sigma=float(max(motions.std(), 0.15 * motions.mean(), 1e-3)),
        static_mu=float(statics.mean()),
        static_sigma=float(max(statics.std(), 0.15 * statics.mean(), 1e-3)),
        rssi_sigma=float(max(rssis.std(), 0.5)),
        calibrated=calibrated,
    )
