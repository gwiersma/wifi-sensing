"""Radio Tomographic Imaging (RTI).

Each link between a transmitter and receiver at known positions is
sensitive to disturbances in a narrow ellipse around the direct path.
The disturbance scores from all links form a 2D image of the room through
regularized least squares.

    x = (W^T W + alpha * C^-1)^-1 W^T y

W[i, j] is the sensitivity of link i to cell j, and C is the spatial
covariance matrix that captures the similarity between neighboring cells.
Peaks in x represent people.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class Peak:
    x: float
    y: float
    strength: float


class Tomography:
    def __init__(self, width: float, depth: float, cell: float, ellipse_width: float,
                 regularization: float, corr_dist: float = 0.6):
        self.width, self.depth, self.cell = width, depth, cell
        self.ellipse = ellipse_width
        self.alpha = regularization
        self.nx = max(2, int(round(width / cell)))
        self.ny = max(2, int(round(depth / cell)))
        xs = (np.arange(self.nx) + 0.5) * width / self.nx
        ys = (np.arange(self.ny) + 0.5) * depth / self.ny
        gx, gy = np.meshgrid(xs, ys)               # shape (ny, nx)
        self.xs, self.ys = xs, ys
        self.centers = np.stack([gx.ravel(), gy.ravel()], axis=1)  # (N, 2)
        d = np.linalg.norm(self.centers[:, None, :] - self.centers[None, :, :], axis=2)
        cov = np.exp(-d / corr_dist)
        self._cinv = np.linalg.inv(cov + 1e-6 * np.eye(len(cov)))
        self._cache: dict[tuple, np.ndarray] = {}

    def link_weights(self, a: tuple[float, float], b: tuple[float, float]) -> np.ndarray:
        """Return the link's sensitivity to each cell using an ellipse model."""
        a, b = np.asarray(a, float), np.asarray(b, float)
        dist = max(np.linalg.norm(b - a), 0.1)
        excess = (np.linalg.norm(self.centers - a, axis=1)
                  + np.linalg.norm(self.centers - b, axis=1) - dist)
        return np.where(excess < self.ellipse, 1.0 / np.sqrt(dist), 0.0)

    def link_proximity(self, a, b, p, sigma: float = 0.5) -> float:
        """Return how close point p is to link a-b (0–1) for posture estimation."""
        a, b, p = (np.asarray(v, float) for v in (a, b, p))
        dist = max(np.linalg.norm(b - a), 0.1)
        excess = np.linalg.norm(p - a) + np.linalg.norm(p - b) - dist
        return float(np.exp(-(excess / sigma) ** 2))

    def _projection(self, segments: tuple) -> np.ndarray:
        P = self._cache.get(segments)
        if P is None:
            W = np.stack([self.link_weights(a, b) for a, b in segments])
            P = np.linalg.solve(W.T @ W + self.alpha * self._cinv, W.T)
            if len(self._cache) > 32:
                self._cache.clear()
            self._cache[segments] = P
        return P

    def image(self, segments: list[tuple[tuple[float, float], tuple[float, float]]],
              y: np.ndarray) -> np.ndarray:
        if not segments:
            return np.zeros((self.ny, self.nx))
        key = tuple((tuple(map(lambda v: round(v, 3), a)), tuple(map(lambda v: round(v, 3), b)))
                    for a, b in segments)
        x = self._projection(key) @ np.asarray(y, float)
        return np.clip(x, 0.0, None).reshape(self.ny, self.nx)

    def peaks(self, img: np.ndarray, threshold: float, min_dist: float, max_peaks: int,
              relative: float = 0.4) -> list[Peak]:
        """Find peaks. Additional peaks must reach at least `relative` times the
        strongest peak. Weaker peaks are likely sidelobes from the same person
        along the links."""
        flat = img.ravel().copy()
        out: list[Peak] = []
        top = float(flat.max()) if flat.size else 0.0
        for _ in range(max_peaks):
            j = int(np.argmax(flat))
            if flat[j] < max(threshold, relative * top):
                break
            c = self.centers[j]
            # Refine the position using a weighted centroid around the peak.
            d = np.linalg.norm(self.centers - c, axis=1)
            near = (d < min_dist * 0.5) & (img.ravel() > 0)
            w = img.ravel()[near]
            pos = (self.centers[near] * w[:, None]).sum(axis=0) / max(w.sum(), 1e-9)
            out.append(Peak(float(pos[0]), float(pos[1]), float(flat[j])))
            flat[d < min_dist] = 0.0
        return out

    def detect(self, segments, y: np.ndarray, threshold: float, min_dist: float, max_peaks: int,
               relative: float = 0.35, sigma: float = 0.35,
               mask: np.ndarray | None = None) -> tuple[np.ndarray, list[Peak]]:
        """Find multiple people with iterative subtraction (CLEAN).

        1. Reconstruct the image from the remaining link scores.
        2. Treat the strongest peak as a person.
        3. Estimate that person's disturbance on each link based on the
           distance to the link, and subtract it from the link score.
        4. Repeat until no significant peaks remain.

        Subtraction removes a person's sidelobes by accounting for their
        contribution to the affected links. Return (full image, peaks)."""
        y = np.asarray(y, float)
        masked = (lambda im: np.where(mask.reshape(im.shape), 0.0, im)) if mask is not None else (lambda im: im)
        full = masked(self.image(segments, y))   # Mask excluded cells for display and detection.
        if not segments:
            return full, []
        # Two directions between the same physical endpoints are one path.
        # One path cannot separate two positions along it.
        path_count = len({tuple(sorted((a, b))) for a, b in segments})
        if path_count == 1:
            max_peaks = min(max_peaks, 1)
        sparse = path_count == 3
        # With three paths, regularization suppresses weak residual peaks.
        # Keep the first threshold and use narrower subtraction and a lower
        # residual threshold for the subsequent search.
        extra_threshold = threshold * 0.25 if sparse else threshold
        extra_relative = relative * 0.5 if sparse else relative
        subtraction_width = sigma * 0.4 if sparse else sigma
        subtraction_scale = 0.85 if sparse else 1.0
        A = np.array([a for a, _ in segments], float)
        B = np.array([b for _, b in segments], float)
        dist = np.maximum(np.linalg.norm(B - A, axis=1), 0.1)
        res = y.copy()
        peaks: list[Peak] = []
        first = None
        img = full
        for _ in range(max_peaks):
            flat = img.ravel().copy()
            for pk in peaks:   # Prevent selecting the same spot again.
                flat[np.hypot(self.centers[:, 0] - pk.x, self.centers[:, 1] - pk.y) < min_dist] = 0.0
            j = int(np.argmax(flat))
            val = float(flat[j])
            minimum = threshold if first is None else max(extra_threshold, extra_relative * first)
            if val <= 0 or val < minimum:
                break
            c = self.centers[j]
            d = np.linalg.norm(self.centers - c, axis=1)
            near = (d < min_dist * 0.5) & (img.ravel() > 0)
            w = img.ravel()[near]
            pos = (self.centers[near] * w[:, None]).sum(axis=0) / max(w.sum(), 1e-9)
            # Expected contribution of a person at `pos` to each link
            excess = np.linalg.norm(A - pos, axis=1) + np.linalg.norm(B - pos, axis=1) - dist
            g = np.exp(-(excess / subtraction_width) ** 2)
            amp = float(g @ res / max(g @ g, 1e-9))
            if amp <= 0:
                break
            peaks.append(Peak(float(pos[0]), float(pos[1]), val))
            first = first if first is not None else val
            res = np.clip(res - subtraction_scale * amp * g, 0.0, None)
            img = masked(self.image(segments, res))
        return full, peaks
