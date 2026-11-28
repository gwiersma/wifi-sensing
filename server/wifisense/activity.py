"""Activiteitskaart per ruimte: waar bewegen, zitten en liggen mensen?

WiFi ziet geen muren of meubels, alleen veranderingen door mensen. Door bij te
houden waar personen over langere tijd staan, zitten en liggen, ontstaat wel
een kaart van hoe de ruimte gebruikt wordt. Daaruit stellen we zones voor
(bijv. een plek waar vaak gezeten wordt = bank/stoel).
"""
from __future__ import annotations

import numpy as np

from .posture import POSTURES

# halfwaardetijd van de kaart: oude activiteit telt langzaam minder
HALF_LIFE_S = 7 * 24 * 3600
ZONE_NAMES = {"zittend": "Zitplek", "liggend": "Ligplek", "staand": "Staplek", "lopend": "Looproute"}


class ActivityMap:
    def __init__(self, width: float, depth: float, cell: float = 0.25):
        self.width, self.depth, self.cell = width, depth, cell
        self.nx = max(2, int(round(width / cell)))
        self.ny = max(2, int(round(depth / cell)))
        self.grids = {p: np.zeros((self.ny, self.nx)) for p in POSTURES}

    def add(self, x: float, y: float, posture: str, dt: float, radius: float = 0.35) -> None:
        if posture not in self.grids:
            return
        xs = (np.arange(self.nx) + 0.5) * self.width / self.nx
        ys = (np.arange(self.ny) + 0.5) * self.depth / self.ny
        g = np.exp(-((xs[None, :] - x) ** 2 + (ys[:, None] - y) ** 2) / (2 * radius ** 2))
        decay = 0.5 ** (dt / HALF_LIFE_S)
        for k in self.grids:
            self.grids[k] *= decay
        self.grids[posture] += g * dt

    def total(self, postures=POSTURES) -> np.ndarray:
        return sum(self.grids[p] for p in postures)

    def to_dict(self) -> dict:
        return {"width": self.width, "depth": self.depth, "nx": self.nx, "ny": self.ny,
                "grids": {k: np.round(v, 2).tolist() for k, v in self.grids.items()}}

    def load(self, d: dict) -> None:
        if (d.get("nx"), d.get("ny")) != (self.nx, self.ny):
            return  # afmetingen veranderd: opnieuw beginnen
        for k, v in d.get("grids", {}).items():
            if k in self.grids:
                self.grids[k] = np.asarray(v, float)

    def image(self) -> dict:
        """Genormaliseerde kaart (0..255) per houding + totaal, voor de webinterface."""
        tot = self.total()
        vmax = max(float(tot.max()), 1e-9)
        out = {"nx": self.nx, "ny": self.ny}
        out["total"] = np.round(tot / vmax * 255).astype(int).ravel().tolist()
        for k, v in self.grids.items():
            out[k] = np.round(v / vmax * 255).astype(int).ravel().tolist()
        return out

    def suggest_zones(self, min_area: float = 0.4, level: float = 0.35) -> list[dict]:
        """Zoneplekken waar mensen lang verblijven (zitten/liggen/staan), als rechthoeken."""
        still = self.total(("staand", "zittend", "liggend"))
        if still.max() <= 0:
            return []
        mask = still >= level * still.max()
        seen = np.zeros_like(mask)
        zones = []
        for j0, i0 in zip(*np.nonzero(mask)):
            if seen[j0, i0]:
                continue
            stack, cells = [(j0, i0)], []
            seen[j0, i0] = True
            while stack:   # flood fill van een aaneengesloten gebied
                j, i = stack.pop()
                cells.append((j, i))
                for dj, di in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    jj, ii = j + dj, i + di
                    if 0 <= jj < self.ny and 0 <= ii < self.nx and mask[jj, ii] and not seen[jj, ii]:
                        seen[jj, ii] = True
                        stack.append((jj, ii))
            js, is_ = zip(*cells)
            cw, ch = self.width / self.nx, self.depth / self.ny
            x0, x1 = min(is_) * cw, (max(is_) + 1) * cw
            y0, y1 = min(js) * ch, (max(js) + 1) * ch
            if (x1 - x0) * (y1 - y0) < min_area:
                continue
            weights = {p: float(sum(self.grids[p][j, i] for j, i in cells)) for p in ("staand", "zittend", "liggend")}
            dominant = max(weights, key=weights.get)
            share = weights[dominant] / max(sum(weights.values()), 1e-9)
            zones.append({"name": ZONE_NAMES[dominant], "posture": dominant, "confidence": round(share, 2),
                          "x": round(x0, 2), "y": round(y0, 2),
                          "width": round(x1 - x0, 2), "depth": round(y1 - y0, 2),
                          "minutes": round(sum(weights.values()) / 60, 1)})
        zones.sort(key=lambda z: -z["minutes"])
        return zones
