"""Compute a disturbance score from CSI profiles and RSSI for each link.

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
from math import floor

import numpy as np

from .breathing import link_series
from .protocol import FeatureSample, Sample

EPS = 1e-6
RATE_INTERVAL_S = 1.0    # packet rate = packets counted over at least this long
NOISE_Z = 2.0


QUIET_KEEP = 120      # ticks (~30 s at 4 Hz) of quiet features kept per link
QUIET_MIN = 20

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
        # Automatic baseline used without explicit calibration
    _auto: list = field(default_factory=list)
        # Samples collected during calibration
    _calib: list | None = None
    summaries: deque[FeatureSample] = field(default_factory=deque)
    _summary_cache: tuple[float, LinkFeatures | None] | None = field(default=None, init=False)
    _still_since: float | None = field(default=None, init=False)
    _rate_started: float | None = field(default=None, init=False)
    _rate_start_count: int = field(default=0, init=False)
    # Most recent motion-free features, for automatic per-room recalibration.
    _quiet: deque = field(default_factory=lambda: deque(maxlen=QUIET_KEEP), init=False)

    @property
    def key(self) -> tuple[str, str]:
        return (self.tx, self.rx)

    @property
    def rssi_only(self) -> bool:
        return self.n_sub == 1

    @property
    def last_rssi(self) -> float | None:
        """RSSI of the newest raw sample or feature window."""
        if self.samples:
            return self.samples[-1][2]
        if self.summaries:
            return self.summaries[-1].rssi
        return None

    # ---------------------------------------------------------------- ingest
    def add(self, s: Sample | FeatureSample) -> None:
        if isinstance(s, FeatureSample):
            self._add_summary(s)
            return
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
        if self.summaries:
            self.summaries.clear()
            self._summary_cache = None
        self._record(s, 1)
        self.samples.append((s.t, profile, s.rssi))
        while self.samples and s.t - self.samples[0][0] > self.buffer_s:
            self.samples.popleft()

    def _record(self, s: Sample | FeatureSample, count: int) -> None:
        # Count packets over >= RATE_INTERVAL_S. A per-packet 1/dt average explodes on
        # UDP bursts (datagrams arriving microseconds apart): the field test showed
        # "105 Hz" links that really ran at ~20 Hz.
        self.count += count
        if self._rate_started is None or s.t - self.last_t > self.buffer_s:
            self.rate_hz = 0.0
            self._rate_started, self._rate_start_count = s.t, self.count
        elif (elapsed := s.t - self._rate_started) >= RATE_INTERVAL_S:
            self.rate_hz = (self.count - self._rate_start_count) / elapsed
            self._rate_started, self._rate_start_count = s.t, self.count
        self.last_t = s.t
        self.from_ap = self.from_ap or s.from_ap

    def _add_summary(self, s: FeatureSample) -> None:
        if self.summaries and s.t <= self.last_t:
            return
        if self.n_sub != len(s.valid_mask) or not np.array_equal(self.valid_mask, s.valid_mask):
            if self.n_sub is not None:
                self.baseline = None
                self._auto.clear()
                if self._calib is not None:
                    self._calib.clear()
            self.summaries.clear()
            self.valid_mask = s.valid_mask
            self.n_sub = len(s.valid_mask)
        self.samples.clear()
        self._record(s, s.count)
        self.summaries.append(s)
        self._summary_cache = None
        while s.t - self.summaries[0].t > self.buffer_s:
            self.summaries.popleft()

    def breathing_series(self, now: float, window_s: float) -> np.ndarray | None:
        return link_series(self.samples, now, window_s, summaries=self.summaries)

    # -------------------------------------------------------------- features
    def features(self, now: float, window_s: float) -> LinkFeatures | None:
        if self.summaries:
            latest = self.summaries[-1]
            if 0 <= now - latest.t < latest.duration:
                # Hold the latest complete analysis window until the next
                # report is due, then start aging it out.
                if self._summary_cache is None or self._summary_cache[0] != window_s:
                    self._summary_cache = (window_s, self._summary_features(latest.t, window_s))
                return self._summary_cache[1]
            return self._summary_features(now, window_s)
        rows = [(p, r) for (t, p, r) in self.samples if now - t <= window_s]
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

    def _summary_features(self, end: float, window_s: float) -> LinkFeatures | None:
        # Pool population moments, including variance between window means.
        # Estimate raw sample counts at partial boundaries using uniform
        # spacing ending at the report time. Include the sample at the cutoff,
        # as the raw path does.
        cutoff = end - window_s
        n = 0
        rssi = 0.0
        total = square = None
        for s in reversed(self.summaries):
            if s.t < cutoff:
                break
            period = s.duration / s.count
            oldest = min(s.count - 1, floor((s.t - cutoff) / period))
            newest = max(0, -floor((end - s.t + 1e-6) / period))
            weight = oldest - newest + 1
            end = s.t - s.duration
            if weight <= 0:
                continue
            mean = weight * s.profile
            second = weight * (s.variance + s.profile ** 2)
            total = mean if total is None else total + mean
            square = second if square is None else square + second
            n += weight
            rssi += weight * s.rssi
        if n < 4 or total is None or square is None:
            return None
        profile = total / n
        variance = np.maximum(square / n - profile ** 2, 0)
        return LinkFeatures(float(np.sqrt(variance).mean()), profile, rssi / n, n)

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
        self._still_since = None

    def collect_calibration(self, f: LinkFeatures) -> None:
        if self._calib is not None:
            self._calib.append(f)

    def note_quiet(self, f: LinkFeatures, sc: LinkScore) -> None:
        """Keep the latest motion-free features; any motion starts over."""
        if sc.motion > 0.0:
            self._quiet.clear()
        else:
            self._quiet.append(f)

    def rebaseline_from_quiet(self) -> bool:
        """Replace the baseline with the recent quiet features (see Calibration.room_auto_*)."""
        feats = list(self._quiet)
        if len(feats) < QUIET_MIN:
            return False
        self.baseline = _baseline_from(feats, calibrated=True)
        self._still_since = None
        return True

    def finish_calibration(self) -> bool:
        feats, self._calib = self._calib, None
        if not feats or len(feats) < 5:
            return False
        self.baseline = _baseline_from(feats, calibrated=True)
        return True

    def update_auto_baseline(self, f: LinkFeatures, sc: LinkScore, tick_hz: float, adapt_s: float,
                             now: float | None = None, drift_after_s: float = 0.0,
                             drift_ok: bool = False) -> None:
        """Without explicit calibration, build a baseline from the first ~30 s
        and then adjust it very slowly when the link is quiet.

        Quiet means a low total score, so a drifted baseline (a moved chair, a
        closed door, the router changing power) would lock in "occupied"
        forever. Therefore a link with no motion at all for ``drift_after_s``
        follows its static level too, unless the engine says someone may be
        lying or sitting still there (``drift_ok`` False: breathing or in bed)."""
        if self.baseline is None:
            self._auto.append(f)
            if len(self._auto) >= max(10, int(30 * tick_hz)):
                # Treat the quietest half as empty-room samples.
                feats = sorted(self._auto, key=lambda x: x.motion)[: len(self._auto) // 2]
                self.baseline = _baseline_from(feats, calibrated=False)
                self._auto = []
            return
        b = self.baseline
        if b.profile.shape != f.profile.shape:
            return
        if now is not None and drift_after_s > 0:
            if sc.motion > 0.0 or not drift_ok:
                self._still_since = None
            elif self._still_since is None:
                self._still_since = now
        drifting = (self._still_since is not None and now is not None
                    and now - self._still_since >= drift_after_s)
        if sc.total > 1.0 and not drifting:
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
