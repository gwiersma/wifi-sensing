"""Breathing-rate estimation from CSI amplitude.

Chest motion while breathing (~5 mm) slightly changes the multipath channel, so
the amplitude of some subcarriers oscillates at the breathing rate (0.1–0.5 Hz,
6–30 breaths/min). ESP32 CSI phase is not usable, so this works on amplitude only:

1. resample each link's amplitude profile history to a uniform grid,
2. remove the trend and take a windowed spectrum per subcarrier,
3. keep the subcarriers whose energy is concentrated in the breathing band,
4. combine their normalised spectra over the links near the person,
5. the strongest peak in the band is the breathing rate; how much of the band's
   energy sits in that peak is the confidence.

Only meaningful while the person is still. Not a medical device.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

BAND = (0.1, 0.5)        # Hz: 6–30 breaths per minute
REFERENCE = (0.05, 2.0)  # Hz: band used to normalise per-subcarrier energy
FS = 10.0                # Hz: resampling rate
PEAK_HALF_WIDTH = 0.04   # Hz: energy within this distance of the peak counts as "peak"


@dataclass
class BreathingEstimate:
    bpm: float
    confidence: float    # 0..1


def link_series(samples, now: float, window_s: float, fs: float = FS, *, summaries=()) -> np.ndarray | None:
    """Uniformly resampled amplitude profiles (n_samples x n_subcarriers) of one link."""
    if summaries:
        return _summary_series(summaries, now, window_s, fs)
    rows = [(t, p) for (t, p, _r) in samples if now - t <= window_s]
    if len(rows) < 0.5 * window_s * fs:
        return None
    times = np.array([t for t, _ in rows])
    if times[-1] - times[0] < 0.8 * window_s:
        return None
    profiles = np.stack([p for _, p in rows])
    if profiles.shape[1] < 4:
        return None   # RSSI-only links carry too little information
    grid = np.arange(times[0], times[-1], 1.0 / fs)
    # linear interpolation of all subcarriers at once
    idx = np.clip(np.searchsorted(times, grid, side="right") - 1, 0, len(times) - 2)
    t0, t1 = times[idx], times[idx + 1]
    w = ((grid - t0) / np.maximum(t1 - t0, 1e-9))[:, None]
    return profiles[idx] * (1 - w) + profiles[idx + 1] * w


def _summary_series(summaries, now: float, window_s: float, fs: float) -> np.ndarray | None:
    # Preserve tone identity when a tone drops out of the top k. Interpolate
    # short gaps in well-covered tones and discard sparsely sampled tones.
    rows = [s for s in summaries if s.t >= now - window_s and len(s.ages)]
    if not rows:
        return None
    width = len(rows[-1].profile)
    times = np.concatenate([s.t - s.ages for s in rows])
    order = np.argsort(times, kind="stable")
    times = times[order]
    values = np.full((len(times), width), np.nan, dtype=np.float32)
    offset = 0
    for s in rows:
        values[offset:offset + len(s.ages), s.channels] = s.breathing
        offset += len(s.ages)
    inside = times >= now - window_s
    times, values = times[inside], values[order[inside]]
    if len(times) < 2 or times[-1] - times[0] < 0.8 * window_s:
        return None
    grid = np.arange(times[0], times[-1], 1.0 / fs)
    series = []
    for channel in values.T:
        present = np.isfinite(channel)
        if present.sum() < 2 * window_s:
            continue
        t = times[present]
        if t[-1] - t[0] < 0.8 * window_s or np.diff(t).max() > 2.0:
            continue
        series.append(np.interp(grid, t, channel[present]))
    return np.stack(series, axis=1) if len(series) >= 4 else None


def _spectrum(x: np.ndarray, fs: float) -> tuple[np.ndarray, np.ndarray]:
    n = len(x)
    # remove mean and linear drift per subcarrier (closed-form least squares)
    t = np.arange(n) - (n - 1) / 2.0
    x = x - x.mean(axis=0)
    x = x - np.outer(t, (t @ x) / (t @ t))
    x = x * np.hanning(n)[:, None]
    nfft = 1 << int(np.ceil(np.log2(n * 4)))
    power = np.abs(np.fft.rfft(x, n=nfft, axis=0)) ** 2
    return np.fft.rfftfreq(nfft, 1.0 / fs), power


def estimate(series: list[tuple[np.ndarray, float]], fs: float = FS,
             top_fraction: float = 0.2) -> BreathingEstimate | None:
    """Estimate breathing rate from several links' series, each with a weight."""
    acc = None
    freqs = None
    for x, weight in series:
        if weight <= 0 or x is None or len(x) < 16:
            continue
        f, power = _spectrum(x, fs)
        band = (f >= BAND[0]) & (f <= BAND[1])
        ref = (f >= REFERENCE[0]) & (f <= REFERENCE[1])
        ref_energy = power[ref].sum(axis=0) + 1e-12
        ratio = power[band].sum(axis=0) / ref_energy          # per subcarrier
        k = max(3, int(round(power.shape[1] * top_fraction)))
        best = np.argsort(ratio)[-k:]
        normalised = (power[:, best] / ref_energy[best]).sum(axis=1)
        if acc is None or len(normalised) != len(acc):
            acc, freqs = np.zeros_like(normalised), f
        acc += weight * normalised
    if acc is None:
        return None
    band = (freqs >= BAND[0]) & (freqs <= BAND[1])
    band_power = acc[band]
    if band_power.sum() <= 0:
        return None
    i = int(np.argmax(band_power))
    band_freqs = freqs[band]
    peak_f = float(band_freqs[i])
    # parabolic interpolation around the peak for sub-bin accuracy
    if 0 < i < len(band_power) - 1:
        a, b, c = band_power[i - 1], band_power[i], band_power[i + 1]
        denom = a - 2 * b + c
        if denom != 0:
            peak_f += 0.5 * (a - c) / denom * (band_freqs[1] - band_freqs[0])
    near = np.abs(band_freqs - peak_f) <= PEAK_HALF_WIDTH
    fraction = float(band_power[near].sum() / band_power.sum())
    # a pure tone puts ~all energy in the peak; flat noise puts ~20 % there
    confidence = float(np.clip((fraction - 0.3) / 0.5, 0.0, 1.0))
    return BreathingEstimate(bpm=peak_f * 60.0, confidence=confidence)
