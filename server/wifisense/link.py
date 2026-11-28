"""Per-link signaalverwerking: van ruwe CSI/RSSI naar een verstoringsscore.

Een persoon in of nabij de lijn tussen zender en ontvanger verandert het kanaal
op twee manieren:

* **beweging** -> de amplitude per subcarrier fluctueert snel (tijdsvariantie),
* **aanwezigheid** (ook stilzittend) -> het gemiddelde amplitudeprofiel en de
  RSSI wijken af van de lege-kamer baseline.

Beide worden genormaliseerd tegen de baseline (z-score) zodat elke link een
vergelijkbare score heeft.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .protocol import Sample

EPS = 1e-6
NOISE_Z = 2.0


@dataclass
class LinkFeatures:
    motion: float       # tijdsvariantie (genormaliseerd)
    profile: np.ndarray  # gemiddeld genormaliseerd amplitudeprofiel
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
    motion: float   # >= 0, z-score van beweging
    static: float   # >= 0, z-score van profielafwijking + RSSI-demping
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
    # auto-baseline (zonder expliciete kalibratie)
    _auto: list = field(default_factory=list)
    # kalibratieverzameling
    _calib: list | None = None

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
            return  # ander frametype (bijv. HT vs legacy); houd één formaat aan
        if self.n_sub == 1:
            profile = np.array([s.rssi], dtype=np.float32)
        else:
            if self.valid_mask is None:
                # guard/null subcarriers hebben amplitude ~0
                self.valid_mask = amp > 1.0
                if self.valid_mask.sum() < 4:
                    self.valid_mask = None
                    return
            a = amp[self.valid_mask]
            profile = (a / (a.mean() + EPS)).astype(np.float32)  # verwijdert AGC-versterking
        if self.last_t:
            dt = s.t - self.last_t
            if dt > 0:
                self.rate_hz = 0.9 * self.rate_hz + 0.1 * (1.0 / dt)
        self.last_t = s.t
        self.count += 1
        self.from_ap = self.from_ap or s.from_ap
        self.samples.append((s.t, profile, s.rssi))
        while self.samples and s.t - self.samples[0][0] > self.buffer_s:
            self.samples.popleft()

    # -------------------------------------------------------------- features
    def features(self, now: float, window_s: float) -> LinkFeatures | None:
        rows = [(p, r) for (t, p, r) in self.samples if now - t <= window_s]
        if len(rows) < 4:
            return None
        P = np.stack([p for p, _ in rows])
        R = np.array([r for _, r in rows], dtype=np.float32)
        if self.rssi_only:
            motion = float(R.std())
        else:
            # gemiddelde tijdsstandaardafwijking over subcarriers, plus
            # decorrelatie tussen opeenvolgende frames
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
        # demping van de RSSI (persoon in de directe lijn)
        r = (b.rssi - f.rssi) / max(b.rssi_sigma, 0.5)
        # logaritmische compressie: sterke links domineren niet, maar de
        # verhouding tussen links (nodig voor houding) blijft behouden
        # alleen afwijkingen boven de ruisvloer (NOISE_Z sigma) tellen mee
        motion = _compress(m - NOISE_Z)
        static = _compress(max(s - NOISE_Z, 0.0) + 0.5 * max(r - NOISE_Z, 0.0))
        return LinkScore(motion, static, motion + static)

    # -------------------------------------------------------------- baseline
    def start_calibration(self) -> None:
        self._calib = []

    def collect_calibration(self, f: LinkFeatures) -> None:
        if self._calib is not None:
            self._calib.append(f)

    def finish_calibration(self) -> bool:
        feats, self._calib = self._calib, None
        if not feats or len(feats) < 5:
            return False
        self.baseline = _baseline_from(feats, calibrated=True)
        return True

    def update_auto_baseline(self, f: LinkFeatures, sc: LinkScore, tick_hz: float, adapt_s: float) -> None:
        """Zonder kalibratie: bouw een baseline uit de eerste ~30s en pas daarna
        heel langzaam aan, alleen als de link rustig is."""
        if self.baseline is None:
            self._auto.append(f)
            if len(self._auto) >= max(10, int(30 * tick_hz)):
                # neem de rustigste helft als 'leeg'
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
