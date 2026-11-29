from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter, ValidationError, field_validator, model_validator

from .protocol import mac_norm


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "room"


class Node(BaseModel):
    """A fixed transmitter or receiver with a known position in room-local meters."""

    id: str
    mac: str
    x: float
    y: float
    z: float = 1.0            # Height in meters. Mix low and high nodes to estimate posture.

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
    allow_lying: bool = False   # couch/bed: lying down here never counts as a fall
    bed: bool = False           # sleep monitoring for this zone (implies allow_lying)

    @property
    def lying_ok(self) -> bool:
        return self.allow_lying or self.bed

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        return (self.x - margin <= x <= self.x + self.width + margin
                and self.y - margin <= y <= self.y + self.depth + margin)


class Area(BaseModel):
    """A rectangular floor area in meters. Multiple areas can form one room,
    such as an L-shaped living room."""

    x: float
    y: float
    width: float = Field(gt=0)
    depth: float = Field(gt=0)

    def contains(self, x: float, y: float, tol: float = 0.0) -> bool:
        return self.x - tol <= x <= self.x + self.width + tol and self.y - tol <= y <= self.y + self.depth + tol


class RadarEntity(BaseModel):
    """One Home Assistant / ESPHome entity of a radar, read from its MQTT state topic.

    Either give the HA entity id (the topic then follows HA's `mqtt_statestream`
    layout `<statestream_prefix>/<domain>/<object_id>/state`) or an explicit
    `state_topic`, such as ESPHome's own `<node>/sensor/<name>/state`.
    In YAML a plain string is shorthand for `{entity: <string>}`."""

    entity: str = ""
    state_topic: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_str(cls, data):
        return {"entity": data} if isinstance(data, str) else data

    @model_validator(mode="after")
    def _check(self):
        if not self.state_topic and "." not in self.entity:
            raise ValueError(f"Radar entity {self.entity!r} needs the form 'domain.object_id' or a state_topic")
        return self

    def topic(self, statestream_prefix: str) -> str:
        if self.state_topic:
            return self.state_topic
        domain, object_id = self.entity.split(".", 1)
        return f"{statestream_prefix}/{domain}/{object_id}/state"


class RadarPosition(BaseModel):
    """Where the radar is mounted, in room-local meters. `heading` is the
    direction it faces in degrees: 0 = +x (right on the plan), 90 = +y (down
    on the plan). A target's angle is added to the heading."""

    x: float = 0.0
    y: float = 0.0
    z: float = 1.0
    heading: float = 0.0


class Radar(BaseModel):
    """An optional mmWave radar in a room, read via Home Assistant/ESPHome MQTT."""

    presence_entity: RadarEntity
    distance_entity: RadarEntity | None = None      # Distance to the (nearest) target
    angle_entity: RadarEntity | None = None         # Angle of that target relative to the heading (degrees)
    target_count_entity: RadarEntity | None = None  # Number of targets (LD2450)
    posture_entity: RadarEntity | None = None       # Text: walking/standing/sitting/lying (if the radar knows)
    heart_rate_entity: RadarEntity | None = None    # Beats per minute (vital-signs radar, e.g. MR60BHA2)
    breathing_entity: RadarEntity | None = None     # Breaths per minute (vital-signs radar)
    position: RadarPosition = RadarPosition()
    distance_unit: Literal["m", "cm", "mm"] = "cm"
    statestream_prefix: str = "homeassistant"       # base_topic of HA's mqtt_statestream
    vitals_timeout_s: float = 120.0                 # Hide heart/breathing rate older than this
    # Teacher mode: label WiFi features with what the radar sees (opt-in).
    teacher: bool = False
    teacher_interval_s: float = Field(5.0, gt=0)    # At most one sample per interval
    teacher_match_m: float = Field(1.5, gt=0)       # Max distance between WiFi track and radar target

    def entities(self) -> dict[str, RadarEntity]:
        """Return the configured entities by field name without the `_entity` suffix."""
        return {name[:-len("_entity")]: getattr(self, name) for name in type(self).model_fields
                if name.endswith("_entity") and getattr(self, name) is not None}


class Room(BaseModel):
    """A room with its own nodes. A link counts toward a room when both
    endpoints are in it. A node can belong to multiple rooms, such as when
    it sits on a shared wall, with coordinates defined separately for each room."""

    name: str = "Living room"
    id: str = ""
    floor: str = "Ground floor"
    plan_x: float = 0.0       # Top-left corner on the floor plan
    plan_y: float = 0.0
    width: float = 5.0        # Meters (x)
    depth: float = 4.0        # Meters (y)
    cell_size: float = 0.2    # Tomography grid resolution
    nodes: list[Node] = Field(default_factory=list)
    access_point: Node | None = None
    zones: list[Zone] = Field(default_factory=list)
    # Room shape in room-local coordinates. An empty list uses the full width-by-depth rectangle.
    areas: list[Area] = Field(default_factory=list)
    # Exclude areas from detection for privacy, such as along a wall shared with neighbors.
    exclude_zones: list[Zone] = Field(default_factory=list)
    # Walls shared with neighbors are top (y=0), bottom (y=depth), left (x=0), or right (x=width).
    shared_walls: list[Literal["top", "bottom", "left", "right"]] = Field(default_factory=list)
    shared_wall_margin: float = Field(0.75, ge=0.0, le=3.0)  # Width in meters of the exclusion strip along a shared wall
    radar: Radar | None = None  # Optional mmWave radar (extra presence evidence, vitals, teacher)

    @model_validator(mode="after")
    def _id(self):
        if not self.id:
            self.id = slug(self.name)
        return self

    def exclusion_rects(self) -> list[Zone]:
        """Return explicit exclusion zones and exclusion strips along shared walls."""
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
        """Return whether (x, y) lies within any floor area of the room."""
        return any(a.contains(x, y, tol) for a in self.area_rects())

    def is_blocked(self, x: float, y: float) -> bool:
        """Return whether the point is outside the room shape or excluded for privacy."""
        return not self.contains(x, y) or self.is_excluded(x, y)


class FloorPlan(BaseModel):
    """A floor plan image drawn beneath the meter grid as a tracing guide.

    The image's top-left pixel lands on floor coordinates (x0, y0) in meters.
    The image is scaled by scale_m_per_px and rotated clockwise around that
    corner by rotation_deg. The file lives in data_dir/floorplans/<floor_id>.<format>.
    """

    format: Literal["png", "jpg", "svg"] | None = None   # None: calibration without an image
    version: int = 0          # Increases on every upload so clients can bust caches.
    x0: float = Field(0.0, allow_inf_nan=False)
    y0: float = Field(0.0, allow_inf_nan=False)
    scale_m_per_px: float = Field(0.01, gt=0, le=1000)
    rotation_deg: float = Field(0.0, ge=-360, le=360)
    opacity: float = Field(0.5, ge=0, le=1)


class Floor(BaseModel):
    name: str
    id: str = ""
    level: int = 0            # 0 = ground floor, 1 = first floor, -1 = basement
    plan: FloorPlan | None = None
    # Floor mode: nodes placed in floor coordinates (same frame as rooms' plan_x/plan_y).
    # With >= 2 floor nodes the whole floor is sensed as one area and people are
    # assigned to the room whose shape contains them. Rooms with >= 2 own nodes
    # keep their own per-room sensing.
    nodes: list["Node"] = Field(default_factory=list)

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
    """A Linux WiFi interface in monitor mode acting as an additional RSSI receiver."""

    enabled: bool = False
    interface: str = "wlan1"
    setup: bool = True        # Enable monitor mode on the interface (requires NET_ADMIN).
    channel: int | None = None
    node_id: str = "linux-monitor"
    mac: str = "02:00:00:00:00:01"   # Virtual address for this receiver in links
    room: str | None = None   # ID or name of the room containing the adapter
    x: float = 0.0
    y: float = 0.0
    z: float = 1.0
    max_rate_hz: float = 25.0
    accept_unknown: bool = False      # Also use frames from unconfigured transmitters.

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str) -> str:
        return mac_norm(v)


class SimulatorSource(BaseModel):
    enabled: bool = False
    persons: int = 3          # adults, spread across the rooms
    children: int = 0         # extra simulated children (~1.2 m)
    pets: int = 0             # extra simulated cats/dogs
    floor_mode: bool = False  # demo: 4 nodes per floor instead of per room
    rate_hz: float = 20.0
    features: bool = False
    feature_window_ms: int = Field(default=500, ge=250, le=500)


class Sources(BaseModel):
    udp: UdpSource = UdpSource()
    monitor: MonitorSource = MonitorSource()
    simulator: SimulatorSource = SimulatorSource()


class Detection(BaseModel):
    window_s: float = 2.0             # Window for motion features
    tick_hz: float = 4.0              # How often to compute state
    link_timeout_s: float = 5.0       # Time without data before a link goes offline
    weak_rssi_dbm: float = -75.0      # Links weaker than this are flagged (good setups sit at -50 to -65)
    low_rate_hz: float = 10.0         # Links with fewer packets per second are flagged
    health_debounce_s: float = 30.0   # A health condition must hold this long before a warning shows
    presence_threshold: float = 0.25  # Minimum tomography intensity for a person
    min_person_distance: float = 0.9  # Meters between two people
    max_persons: int = 6              # Per room
    person_hold_s: float = 5.0        # How long to retain a person after the last detection
    secondary_peak_ratio: float = 0.65  # Minimum fraction of the strongest peak for an additional person
    person_sigma: float = 0.5         # Width in meters of a person's influence on a link (CLEAN)
    link_ellipse_width: float = 0.35  # Width in meters of the sensitive region around a link
    regularization: float = 3.0
    low_link_max_height: float = 0.75  # link height at the person below this = "low" band
    high_link_min_height: float = 1.35 # link height at the person above this = "high" band
    baseline_adapt_s: float = 900.0   # Slow adjustment of the empty-room baseline
    # A link without any motion for this long follows slow static drift (doors, furniture,
    # temperature, router power) even when its static score is high. 0 disables.
    drift_after_s: float = 1200.0
    # Router -> node links count as presence/occupancy evidence for the node's room, even
    # when the router isn't placed as that room's access_point (never for positions).
    # Skipped in rooms with shared walls or private zones: the router's path is unknown.
    use_ap_links: bool = True
    knn_k: int = 5
    fall_detection: bool = False           # experimental: see README before enabling
    fall_confirm_s: float = 30.0           # still lying this long after a sudden drop = possible fall
    fall_max_transition_s: float = 2.5     # upright -> lying faster than this is "sudden"
    fall_min_sitting_s: float = 1.5        # a sitting phase this long means lying down on purpose
    fall_min_burst: float = 2.5            # local motion before the drop (the person was moving)
    fall_min_down_share: float = 0.85      # share of the confirmation time the person must be down
    breathing_window_s: float = 40.0       # history used for the breathing spectrum
    breathing_min_confidence: float = 0.4  # below this no breathing rate is reported
    breathing_interval_s: float = 1.0      # how often breathing is (re)estimated


class Calibration(BaseModel):
    auto_after_s: float = Field(default=600, ge=0)
    auto_interval_h: float = Field(default=24, gt=0)
    # Per room, without Home Assistant "away": a room that has been completely quiet
    # (no presence, tracks, breathing or motion on any link) this long gets a fresh
    # baseline from its most recent quiet measurements. 0 disables.
    room_auto_after_s: float = Field(default=1800, ge=0)
    room_auto_interval_h: float = Field(default=6, gt=0)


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


class OTA(BaseModel):
    enabled: bool = False
    admin_token: str = Field(default="", repr=False)
    node_token: str = Field(default="", repr=False)

    @model_validator(mode="after")
    def _tokens(self):
        pattern = r"[A-Za-z0-9_-]{32,64}"
        if self.enabled and (self.admin_token == self.node_token or
                             not all(re.fullmatch(pattern, value) for value in (self.admin_token, self.node_token))):
            raise ValueError("OTA requires two different URL-safe tokens of 32–64 characters")
        return self


class ApiToken(BaseModel):
    """A static bearer token for scripts. The token itself never appears in repr or logs."""

    name: str = Field(min_length=1, max_length=64)
    token: str = Field(repr=False, min_length=32, max_length=256, pattern=r"^[\x21-\x7e]+$")
    role: Literal["viewer", "admin"] = "viewer"


class Oidc(BaseModel):
    issuer: str = ""
    client_id: str = ""
    client_secret: str = Field(default="", repr=False)   # or env WIFISENSE_OIDC_CLIENT_SECRET
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email", "groups"])
    token_endpoint_auth_method: Literal["client_secret_basic", "client_secret_post"] = "client_secret_basic"
    groups_claim: str = "groups"
    # Admins: members of allowed_groups or listed in allowed_emails.
    allowed_groups: list[str] = Field(default_factory=list)
    allowed_emails: list[str] = Field(default_factory=list)
    # Read-only users.
    viewer_groups: list[str] = Field(default_factory=list)
    viewer_emails: list[str] = Field(default_factory=list)
    # Role for a signed-in user who matches none of the lists. "none" denies access.
    default_role: Literal["none", "viewer", "admin"] = "none"
    timeout_s: float = Field(10.0, gt=0, le=60)


class Auth(BaseModel):
    mode: Literal["none", "oidc"] = "none"
    oidc: Oidc = Oidc()
    session_secret: str = Field(default="", repr=False)  # or env WIFISENSE_SESSION_SECRET; else generated in data_dir
    session_max_age_s: int = Field(12 * 3600, ge=300, le=30 * 24 * 3600)
    public_base_url: str = ""          # e.g. https://wifisense.example.com (redirect URI = <this>/auth/callback)
    trust_proxy: bool = False          # honour X-Forwarded-Proto/Host from a reverse proxy
    api_tokens: list[ApiToken] = Field(default_factory=list)  # or env WIFISENSE_API_TOKENS (JSON)

    @field_validator("public_base_url")
    @classmethod
    def _base_url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if v and not re.fullmatch(r"https?://[^/\s?#@]+(/[^\s?#]*)?", v):
            raise ValueError("public_base_url must be an absolute http(s) URL without query or fragment")
        return v

    @model_validator(mode="after")
    def _check(self):
        if self.mode != "oidc":
            return self
        o = self.oidc
        if not o.issuer.startswith(("https://", "http://")) or not o.client_id:
            raise ValueError("auth.mode oidc requires auth.oidc.issuer (an http(s) URL) and auth.oidc.client_id")
        if "openid" not in o.scopes:
            raise ValueError("auth.oidc.scopes must include 'openid'")
        if not self.public_base_url:
            raise ValueError("auth.mode oidc requires auth.public_base_url (the redirect URI is <public_base_url>/auth/callback)")
        if self.session_secret and len(self.session_secret) < 32:
            raise ValueError("auth.session_secret must be at least 32 characters")
        tokens = [t.token for t in self.api_tokens]
        if len(set(tokens)) != len(tokens):
            raise ValueError("auth.api_tokens must be unique")
        return self


# Settings applied by `performance: low` unless set explicitly in `detection`.
LOW_POWER_DETECTION = {"tick_hz": 2.0, "breathing_interval_s": 3.0}
LOW_POWER_CELL_SIZE = 0.3


class Config(BaseModel):
    # low: for a Raspberry Pi Zero 2 W / Pi 3 class host - fewer state updates,
    # less frequent breathing analysis, a coarser tomography grid
    performance: Literal["normal", "low"] = "normal"
    floors: list[Floor] = Field(default_factory=list)
    rooms: list[Room] = Field(default_factory=list)
    sources: Sources = Sources()
    detection: Detection = Detection()
    calibration: Calibration = Calibration()
    mqtt: Mqtt = Mqtt()
    web: Web = Web()
    ota: OTA = OTA()
    auth: Auth = Auth()
    data_dir: str = "/data"
    language: Literal["en", "nl"] = "en"   # Language of Home Assistant entities and suggested zones
    _rooms_configured: bool = PrivateAttr(default=False)

    @property
    def rooms_configured(self) -> bool:
        """Return False when the configuration defines no rooms and a default room is used."""
        return self._rooms_configured

    @model_validator(mode="before")
    @classmethod
    def _performance_profile(cls, data):
        if isinstance(data, dict) and data.get("performance") == "low":
            data = dict(data)
            det = dict(data.get("detection") or {})
            for k, v in LOW_POWER_DETECTION.items():
                det.setdefault(k, v)
            data["detection"] = det
            rooms = []
            for r in data.get("rooms") or []:
                r = dict(r)
                r.setdefault("cell_size", LOW_POWER_CELL_SIZE)
                rooms.append(r)
            if rooms:
                data["rooms"] = rooms
        return data

    @model_validator(mode="before")
    @classmethod
    def _single_room_compat(cls, data):
        """Support the legacy format with top-level `room`, `nodes`, and `zones` keys."""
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
            raise ValueError(f"Room names or IDs must be unique: {ids}")
        # Create floors referenced only by rooms.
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
        """Return all known positions in a room by MAC address."""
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
        for f in self.floors:
            virtual = self.floor_virtual_room(f)
            if virtual is not None:
                for n in virtual.nodes:
                    out.setdefault(n.mac, []).append((virtual, n))
        return out

    def floor_virtual_room(self, floor: "Floor") -> "Room | None":
        """The whole floor as one sensing area (floor mode), or None.

        Its shape is the union of the floor's rooms, and its exclusions and zones are
        the rooms' ones, all translated to floor coordinates. Zone names are
        prefixed with '<room id>::' so results can be mapped back to the rooms."""
        rooms = [r for r in self.rooms if r.floor == floor.name]
        if len(floor.nodes) < 2 or not rooms:
            return None
        width = max(r.plan_x + r.width for r in rooms)
        depth = max(r.plan_y + r.depth for r in rooms)
        areas = [Area(x=r.plan_x + a.x, y=r.plan_y + a.y, width=a.width, depth=a.depth)
                 for r in rooms for a in r.area_rects()]
        excluded = [Zone(name=f"{r.id}::{z.name}", x=r.plan_x + z.x, y=r.plan_y + z.y,
                         width=z.width, depth=z.depth) for r in rooms for z in r.exclusion_rects()]
        zones = [Zone(name=f"{r.id}::{z.name}", x=r.plan_x + z.x, y=r.plan_y + z.y, width=z.width,
                      depth=z.depth, allow_lying=z.allow_lying, bed=z.bed) for r in rooms for z in r.zones]
        return Room(name=f"{floor.name} (floor)", id=f"_floor_{floor.id}", floor=floor.name,
                    width=max(width, 1.0), depth=max(depth, 1.0), cell_size=rooms[0].cell_size,
                    nodes=list(floor.nodes), areas=areas, exclude_zones=excluded, zones=zones)


def _apply_env(cfg: dict) -> dict:
    """Apply configuration overrides from environment variables, such as those set by Docker Compose."""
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
    for key in ("admin_token", "node_token"):
        if token := env.get(f"WIFISENSE_OTA_{key.upper()}"):
            cfg.setdefault("ota", {})[key] = token
    if secret := env.get("WIFISENSE_OIDC_CLIENT_SECRET"):
        cfg.setdefault("auth", {}).setdefault("oidc", {})["client_secret"] = secret
    if secret := env.get("WIFISENSE_SESSION_SECRET"):
        cfg.setdefault("auth", {})["session_secret"] = secret
    if tokens := env.get("WIFISENSE_API_TOKENS"):
        try:
            cfg.setdefault("auth", {})["api_tokens"] = TypeAdapter(list[ApiToken]).validate_json(tokens)
        except ValidationError:
            raise ValueError("WIFISENSE_API_TOKENS must contain a JSON array of valid API tokens") from None
    return cfg


def load_config(path: str | Path | None) -> Config:
    raw: dict = {}
    if path and Path(path).exists():
        raw = yaml.safe_load(Path(path).read_text()) or {}
    return Config.model_validate(_apply_env(raw))
