from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from .protocol import mac_norm


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "room"


class Node(BaseModel):
    """Een vaste zender/ontvanger met bekende positie (meter, in kamer-coördinaten)."""

    id: str
    mac: str
    x: float
    y: float
    z: float = 1.0            # hoogte; mix lage en hoge nodes voor houdingsschatting

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str) -> str:
        return mac_norm(v)


class Zone(BaseModel):
    name: str
    x: float
    y: float
    width: float
    depth: float

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x <= self.x + self.width and self.y <= y <= self.y + self.depth


class Area(BaseModel):
    """Een rechthoekig stuk vloer (meter). Meerdere areas samen vormen één ruimte
    (bijv. een L-vormige woonkamer)."""

    x: float
    y: float
    width: float = Field(gt=0)
    depth: float = Field(gt=0)

    def contains(self, x: float, y: float, tol: float = 0.0) -> bool:
        return self.x - tol <= x <= self.x + self.width + tol and self.y - tol <= y <= self.y + self.depth + tol


class Room(BaseModel):
    """Een ruimte met eigen nodes. Een link telt mee voor een ruimte als zender
    én ontvanger in die ruimte staan. Een node mag in meerdere ruimtes staan
    (bijv. op een gedeelde muur), met per ruimte eigen coördinaten."""

    name: str = "Living room"
    id: str = ""
    floor: str = "Ground floor"
    plan_x: float = 0.0       # positie van de linkerbovenhoek op de plattegrond van de verdieping
    plan_y: float = 0.0
    width: float = 5.0        # meter (x)
    depth: float = 4.0        # meter (y)
    cell_size: float = 0.2    # resolutie van het tomografie-raster
    nodes: list[Node] = Field(default_factory=list)
    access_point: Node | None = None
    zones: list[Zone] = Field(default_factory=list)
    # vorm van de ruimte (kamer-coördinaten); leeg = de hele rechthoek width x depth
    areas: list[Area] = Field(default_factory=list)
    # privacy: gebieden waar niet gedetecteerd mag worden (bijv. langs een muur met de buren)
    exclude_zones: list[Zone] = Field(default_factory=list)
    # muren die je deelt met de buren: top (y=0), bottom (y=depth), left (x=0), right (x=width)
    shared_walls: list[Literal["top", "bottom", "left", "right"]] = Field(default_factory=list)
    shared_wall_margin: float = Field(0.75, ge=0.0, le=3.0)  # breedte (m) van de uitsluitingsstrook langs een gedeelde muur

    @model_validator(mode="after")
    def _id(self):
        if not self.id:
            self.id = slug(self.name)
        return self

    def exclusion_rects(self) -> list[Zone]:
        """Alle uitgesloten gebieden: expliciete zones + stroken langs gedeelde muren."""
        m = self.shared_wall_margin
        strips = {
            "top": Zone(name="gedeelde muur (boven)", x=0, y=0, width=self.width, depth=m),
            "bottom": Zone(name="gedeelde muur (onder)", x=0, y=self.depth - m, width=self.width, depth=m),
            "left": Zone(name="gedeelde muur (links)", x=0, y=0, width=m, depth=self.depth),
            "right": Zone(name="gedeelde muur (rechts)", x=self.width - m, y=0, width=m, depth=self.depth),
        }
        return list(self.exclude_zones) + [strips[w] for w in dict.fromkeys(self.shared_walls)]

    def is_excluded(self, x: float, y: float) -> bool:
        return any(z.contains(x, y) for z in self.exclusion_rects())

    def area_rects(self) -> list[Area]:
        return list(self.areas) or [Area(x=0, y=0, width=self.width, depth=self.depth)]

    def contains(self, x: float, y: float, tol: float = 0.0) -> bool:
        """Ligt (x, y) op de vloer van deze ruimte (binnen één van de areas)?"""
        return any(a.contains(x, y, tol) for a in self.area_rects())

    def is_blocked(self, x: float, y: float) -> bool:
        """Hier mag niets gedetecteerd worden: buiten de vorm, of uitgesloten (privacy)."""
        return not self.contains(x, y) or self.is_excluded(x, y)


class Floor(BaseModel):
    name: str
    id: str = ""
    level: int = 0            # 0 = begane grond, 1 = eerste verdieping, -1 = kelder

    @model_validator(mode="after")
    def _id(self):
        if not self.id:
            self.id = slug(self.name)
        return self


class UdpSource(BaseModel):
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 5566


class MonitorSource(BaseModel):
    """Linux WiFi-interface in monitor mode als extra (RSSI-)ontvanger."""

    enabled: bool = False
    interface: str = "wlan1"
    setup: bool = True        # zet de interface zelf in monitor mode (vereist NET_ADMIN)
    channel: int | None = None
    node_id: str = "linux-monitor"
    mac: str = "02:00:00:00:00:01"   # virtueel adres van deze ontvanger in de links
    room: str | None = None   # id of naam van de ruimte waar de adapter staat
    x: float = 0.0
    y: float = 0.0
    z: float = 1.0
    max_rate_hz: float = 25.0
    accept_unknown: bool = False      # ook frames van niet-geconfigureerde zenders gebruiken

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str) -> str:
        return mac_norm(v)


class SimulatorSource(BaseModel):
    enabled: bool = False
    persons: int = 3          # verdeeld over de ruimtes
    rate_hz: float = 20.0


class Sources(BaseModel):
    udp: UdpSource = UdpSource()
    monitor: MonitorSource = MonitorSource()
    simulator: SimulatorSource = SimulatorSource()


class Detection(BaseModel):
    window_s: float = 2.0             # venster voor bewegings-features
    tick_hz: float = 4.0              # hoe vaak de state berekend wordt
    link_timeout_s: float = 5.0       # link geldt als offline zonder data
    presence_threshold: float = 0.25  # min. tomografie-intensiteit voor een persoon
    min_person_distance: float = 0.9  # meter tussen twee personen
    max_persons: int = 6              # per ruimte
    person_hold_s: float = 5.0        # persoon blijft zo lang na laatste detectie
    secondary_peak_ratio: float = 0.65  # extra persoon moet >= dit x de sterkste zijn
    person_sigma: float = 0.5         # breedte (m) van iemands invloed op een link (CLEAN)
    link_ellipse_width: float = 0.35  # breedte (m) van de gevoelige zone rond een link
    regularization: float = 3.0
    low_link_max_height: float = 0.8  # gemiddelde linkhoogte <= dit telt als "laag"
    high_link_min_height: float = 1.2 # gemiddelde linkhoogte >= dit telt als "hoog"
    baseline_adapt_s: float = 900.0   # langzame aanpassing van de lege-kamer baseline
    knn_k: int = 5


class Mqtt(BaseModel):
    enabled: bool = False
    host: str = "localhost"
    port: int = 1883
    username: str | None = None
    password: str | None = None
    discovery_prefix: str = "homeassistant"
    base_topic: str = "wifisense"
    device_name: str = "WiFi Sensing"
    publish_interval_s: float = 1.0


class Web(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8080


class Config(BaseModel):
    floors: list[Floor] = Field(default_factory=list)
    rooms: list[Room] = Field(default_factory=list)
    sources: Sources = Sources()
    detection: Detection = Detection()
    mqtt: Mqtt = Mqtt()
    web: Web = Web()
    data_dir: str = "/data"
    language: Literal["en", "nl"] = "en"   # taal van Home Assistant-entiteiten en zone-voorstellen
    _rooms_configured: bool = PrivateAttr(default=False)

    @property
    def rooms_configured(self) -> bool:
        """False als er geen ruimtes in de config stonden (dan is er één standaardruimte)."""
        return self._rooms_configured

    @model_validator(mode="before")
    @classmethod
    def _single_room_compat(cls, data):
        """Oude/simpele vorm: `room:` + `nodes:` + `zones:` op het hoogste niveau."""
        if isinstance(data, dict) and "rooms" not in data and any(k in data for k in ("room", "nodes")):
            data = dict(data)
            room = dict(data.pop("room", {}) or {})
            for k in ("nodes", "zones", "access_point"):
                if k in data:
                    room[k] = data.pop(k)
            data["rooms"] = [room]
        return data

    @model_validator(mode="after")
    def _check(self):
        self._rooms_configured = bool(self.rooms)
        if not self.rooms:
            self.rooms = [Room()]
        ids = [r.id for r in self.rooms]
        if len(set(ids)) != len(ids):
            raise ValueError(f"ruimtenamen/id's moeten uniek zijn: {ids}")
        # verdiepingen die alleen in rooms genoemd worden automatisch aanmaken
        known = {f.name for f in self.floors}
        for r in self.rooms:
            if r.floor not in known:
                used = {f.level for f in self.floors}
                level = 0 if r.floor.lower() in ("ground floor", "begane grond") and 0 not in used else \
                    max(used | {-1}) + 1
                self.floors.append(Floor(name=r.floor, level=level))
                known.add(r.floor)
        self.floors.sort(key=lambda f: f.level)
        return self

    def room(self, key: str | None) -> Room | None:
        for r in self.rooms:
            if key in (r.id, r.name):
                return r
        return None

    def room_positions(self, room: Room) -> dict[str, Node]:
        """Alle bekende posities in een ruimte, op MAC-adres."""
        out = {n.mac: n for n in room.nodes}
        if room.access_point:
            out[room.access_point.mac] = room.access_point
        m = self.sources.monitor
        if m.enabled and (self.room(m.room) or self.rooms[0]) is room:
            out[m.mac] = Node(id=m.node_id, mac=m.mac, x=m.x, y=m.y, z=m.z)
        return out

    def all_positions(self) -> dict[str, list[tuple[Room, Node]]]:
        out: dict[str, list[tuple[Room, Node]]] = {}
        for r in self.rooms:
            for mac, n in self.room_positions(r).items():
                out.setdefault(mac, []).append((r, n))
        return out


def _apply_env(cfg: dict) -> dict:
    """Een paar handige overrides via environment (bijv. in docker-compose)."""
    env = os.environ
    mqtt = cfg.setdefault("mqtt", {})
    for key, var in [("host", "MQTT_HOST"), ("port", "MQTT_PORT"),
                     ("username", "MQTT_USERNAME"), ("password", "MQTT_PASSWORD")]:
        if env.get(var):
            mqtt[key] = env[var]
            mqtt["enabled"] = True
    if env.get("WIFISENSE_SIMULATOR", "").lower() in ("1", "true", "yes"):
        cfg.setdefault("sources", {}).setdefault("simulator", {})["enabled"] = True
    if env.get("WIFISENSE_LANGUAGE"):
        cfg["language"] = env["WIFISENSE_LANGUAGE"]
    if env.get("WIFISENSE_DATA_DIR"):
        cfg["data_dir"] = env["WIFISENSE_DATA_DIR"]
    return cfg


def load_config(path: str | Path | None) -> Config:
    raw: dict = {}
    if path and Path(path).exists():
        raw = yaml.safe_load(Path(path).read_text()) or {}
    return Config.model_validate(_apply_env(raw))
