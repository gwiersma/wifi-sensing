"""Radio Tomographic Imaging (RTI).

Elke link (zender -> ontvanger met bekende posities) is gevoelig voor
verstoringen in een smalle ellips rond de directe lijn. Met de verstoringsscore
van alle links reconstrueren we een 2D-beeld van de kamer via geregulariseerde
kleinste kwadraten:

    x = (W^T W + alpha * C^-1)^-1 W^T y

waarbij W[i, j] de gevoeligheid van link i voor cel j is en C een ruimtelijke
covariantie (aangrenzende cellen lijken op elkaar). Pieken in x zijn personen.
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
        """Gevoeligheid van een link voor elke cel (ellipsmodel)."""
        a, b = np.asarray(a, float), np.asarray(b, float)
        dist = max(np.linalg.norm(b - a), 0.1)
        excess = (np.linalg.norm(self.centers - a, axis=1)
                  + np.linalg.norm(self.centers - b, axis=1) - dist)
        return np.where(excess < self.ellipse, 1.0 / np.sqrt(dist), 0.0)

    def link_proximity(self, a, b, p, sigma: float = 0.5) -> float:
        """Hoe dicht ligt punt p bij de link a-b (0..1), voor houdingsanalyse."""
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
        """Zoek pieken. Volgende pieken moeten ook minstens `relative` x de
        sterkste piek zijn, anders zijn het waarschijnlijk zijlobben van dezelfde
        persoon langs de links."""
        flat = img.ravel().copy()
        out: list[Peak] = []
        top = float(flat.max()) if flat.size else 0.0
        for _ in range(max_peaks):
            j = int(np.argmax(flat))
            if flat[j] < max(threshold, relative * top):
                break
            c = self.centers[j]
            # verfijn met gewogen zwaartepunt rond de piek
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
        """Meerdere personen vinden met iteratief 'wegverklaren' (CLEAN).

        1. reconstrueer het beeld uit de (resterende) linkscores,
        2. neem de sterkste piek als persoon,
        3. schat hoeveel die persoon elke link verstoort (op basis van de afstand
           tot de link) en trek dat af van de linkscores,
        4. herhaal tot er geen significante piek meer over is.

        Zijlobben van één persoon verdwijnen zo, omdat de links die ze
        veroorzaken al verklaard zijn. Geeft (volledige beeld, pieken)."""
        y = np.asarray(y, float)
        masked = (lambda im: np.where(mask.reshape(im.shape), 0.0, im)) if mask is not None else (lambda im: im)
        full = masked(self.image(segments, y))   # uitgesloten cellen nooit tonen/gebruiken
        if not segments:
            return full, []
        A = np.array([a for a, _ in segments], float)
        B = np.array([b for _, b in segments], float)
        dist = np.maximum(np.linalg.norm(B - A, axis=1), 0.1)
        res = y.copy()
        peaks: list[Peak] = []
        first = None
        img = full
        for _ in range(max_peaks):
            flat = img.ravel().copy()
            for pk in peaks:   # niet opnieuw dezelfde plek kiezen
                flat[np.hypot(self.centers[:, 0] - pk.x, self.centers[:, 1] - pk.y) < min_dist] = 0.0
            j = int(np.argmax(flat))
            val = float(flat[j])
            if val < threshold or (first is not None and val < relative * first):
                break
            c = self.centers[j]
            d = np.linalg.norm(self.centers - c, axis=1)
            near = (d < min_dist * 0.5) & (img.ravel() > 0)
            w = img.ravel()[near]
            pos = (self.centers[near] * w[:, None]).sum(axis=0) / max(w.sum(), 1e-9)
            # verwachte bijdrage van een persoon op `pos` aan elke link
            excess = np.linalg.norm(A - pos, axis=1) + np.linalg.norm(B - pos, axis=1) - dist
            g = np.exp(-(excess / sigma) ** 2)
            amp = float(g @ res / max(g @ g, 1e-9))
            if amp <= 0:
                break
            peaks.append(Peak(float(pos[0]), float(pos[1]), val))
            first = first if first is not None else val
            res = np.clip(res - amp * g, 0.0, None)
            img = masked(self.image(segments, res))
        return full, peaks
