"""Integrate with Home Assistant via MQTT discovery.

Each room has a device with presence, person count, motion, postures, zones,
and a calibration button. The room name is its suggested_area.
Each floor reports presence and person count. A house device reports totals.

MQTT topics

  <base>/status                      Online/offline (LWT)
  <base>/state                       House and per-floor totals
  <base>/room/<room_id>/state        State for one room
  <base>/cmd/calibrate               Duration in seconds for all rooms
  <base>/cmd/away                    Household away state, on/off
  <base>/room/<room_id>/cmd/calibrate
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from statistics import median
from typing import Callable

import paho.mqtt.client as mqtt

from .config import Config, Room, slug
from .i18n import t
from .posture import POSTURES

log = logging.getLogger(__name__)

FLOOR_ICONS = {-1: "mdi:home-floor-negative-1", 0: "mdi:home-floor-0", 1: "mdi:home-floor-1",
               2: "mdi:home-floor-2", 3: "mdi:home-floor-3"}

POSTURE_ICONS = {"walking": "mdi:walk", "standing": "mdi:human-male", "sitting": "mdi:seat",
                 "lying": "mdi:bed"}


class HomeAssistantMqtt:
    def __init__(self, cfg: Config, on_command: Callable[[str, str | None, str], None]):
        self.full = cfg
        self.cfg = cfg.mqtt
        self.on_command = on_command
        self.base = self.cfg.base_topic
        self.uid = slug(self.cfg.base_topic)
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.uid}-server")
        if self.cfg.username:
            self.client.username_pw_set(self.cfg.username, self.cfg.password)
        self.client.will_set(f"{self.base}/status", "offline", retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect
        self.connected = False
        self._topics: set[str] = set()
        self._fall_events_sent: dict[str, int] = {}      # Published discovery topics

    def T(self, key: str, **kw) -> str:
        return t(self.full.language, key, **kw)

    def start(self) -> None:
        self.client.connect_async(self.cfg.host, int(self.cfg.port), keepalive=30)
        self.client.loop_start()
        log.info("Connecting to MQTT at %s:%s", self.cfg.host, self.cfg.port)

    def stop(self) -> None:
        if self.connected:
            self.client.publish(f"{self.base}/status", "offline", retain=True).wait_for_publish(2)
        self.client.loop_stop()
        self.client.disconnect()

    # ------------------------------------------------------------ discovery
    def _house_device(self) -> dict:
        return {"identifiers": [self.uid], "name": self.cfg.device_name,
                "manufacturer": "wifisense", "model": "ESP32 CSI sensing"}

    def _room_device(self, room: Room) -> dict:
        return {"identifiers": [f"{self.uid}_{room.id}"], "name": f"{self.cfg.device_name} {room.name}",
                "manufacturer": "wifisense", "model": "ESP32 CSI sensing", "suggested_area": room.name,
                "via_device": self.uid}

    def _entity(self, component: str, key: str, device: dict, payload: dict) -> None:
        uid = f"{self.uid}_{key}"
        payload = {"unique_id": uid, "default_entity_id": f"{component}.{uid}",
                   "availability_topic": f"{self.base}/status", "device": device, **payload}
        topic = f"{self.cfg.discovery_prefix}/{component}/{self.uid}/{key}/config"
        self._new_topics.add(topic)
        self.client.publish(topic, json.dumps(payload), retain=True)

    def republish(self) -> None:
        """Republish discovery after room or zone changes and remove obsolete entities."""
        if self.connected:
            self._publish_discovery()

    def _publish_discovery(self) -> None:
        self._new_topics: set[str] = set()
        self._publish_all()
        for stale in self._topics - self._new_topics:
            self.client.publish(stale, "", retain=True)   # An empty payload removes the entity from Home Assistant.
        self._topics = self._new_topics

    def _publish_all(self) -> None:
        house = self._house_device()
        st = f"{self.base}/state"
        self._entity("binary_sensor", "presence", house, {
            "name": self.T("someone_home"), "device_class": "occupancy", "state_topic": st,
            "value_template": "{{ 'ON' if value_json.presence else 'OFF' }}"})
        self._entity("sensor", "person_count", house, {
            "name": self.T("people_total"), "state_topic": st, "state_class": "measurement",
            "icon": "mdi:account-group", "unit_of_measurement": self.T("unit_people"),
            "value_template": "{{ value_json.count }}"})
        for p in POSTURES:
            self._entity("sensor", f"posture_{p}", house, {
                "name": self.T("people_posture", posture=self.T(f"posture.{p}")), "state_topic": st, "state_class": "measurement",
                "icon": POSTURE_ICONS[p], "value_template": f"{{{{ value_json.postures.{p} }}}}"})
        for f in self.full.floors:
            self._entity("binary_sensor", f"floor_{f.id}_presence", house, {
                "name": self.T("floor_occupied", floor=f.name), "device_class": "occupancy", "state_topic": st,
                "value_template": f"{{{{ 'ON' if value_json.floors['{f.id}'].presence else 'OFF' }}}}"})
            self._entity("sensor", f"floor_{f.id}_count", house, {
                "name": self.T("floor_people", floor=f.name), "state_topic": st, "state_class": "measurement",
                "icon": FLOOR_ICONS.get(f.level, "mdi:stairs"),
                "value_template": f"{{{{ value_json.floors['{f.id}'].count }}}}"})
        self._entity("button", "calibrate", house, {
            "name": self.T("calibrate_all"), "icon": "mdi:tune",
            "command_topic": f"{self.base}/cmd/calibrate", "payload_press": "30"})

        for room in self.full.rooms:
            self._room_discovery(room)
        self._entity("sensor", "nodes_offline", house, {
            "name": self.T("nodes_offline"), "state_topic": st, "entity_category": "diagnostic",
            "value_template": "{{ value_json.nodes_offline | length }}",
            "json_attributes_topic": st,
            "json_attributes_template": "{{ {'nodes': value_json.nodes_offline} | tojson }}"})
        for mac, (room, node) in self._placed_nodes().items():
            dev = self._room_device(room)
            key = f"node_{slug(mac)}"
            data = f"value_json.nodes[{json.dumps(mac)}]"
            common = {"state_topic": st, "entity_category": "diagnostic"}
            self._entity("binary_sensor", f"{key}_online", dev, {
                **common, "name": self.T("node_online", node=node.id), "device_class": "connectivity",
                "value_template": f"{{{{ 'ON' if {data}.online else 'OFF' }}}}"})
            self._entity("sensor", f"{key}_packet_rate", dev, {
                **common, "name": self.T("node_packet_rate", node=node.id), "unit_of_measurement": "Hz",
                "state_class": "measurement", "value_template": f"{{{{ {data}.rate }}}}"})
            self._entity("sensor", f"{key}_rssi", dev, {
                **common, "name": self.T("node_rssi", node=node.id), "device_class": "signal_strength",
                "unit_of_measurement": "dBm", "state_class": "measurement",
                "value_template": f"{{{{ {data}.rssi }}}}"})

    def _placed_nodes(self) -> dict:
        # A node placed in multiple rooms belongs to the first room's HA device.
        return {node.mac: (room, node) for room in reversed(self.full.rooms) for node in room.nodes}

    def _node_health(self, state: dict) -> tuple[dict, list[str]]:
        incident = defaultdict(list)
        placed = self._placed_nodes()
        for link in state["links"]:
            if link["online"]:
                for mac in {link["tx"], link["rx"]} & placed.keys():
                    incident[mac].append(link)
        health, offline = {}, []
        for mac, (_, node) in placed.items():
            online = state["online"].get(mac, False)
            if not online:
                offline.append(node.id)
            links = incident[mac]
            rssis = [link["rssi"] for link in links if link["rssi"] is not None]
            health[mac] = {
                "online": online,
                "rate": round(sum(link["rate"] for link in links), 1),
                "rssi": round(median(rssis), 1) if rssis else None,
            }
        return health, sorted(offline)

    def _room_discovery(self, room: Room) -> None:
        dev = self._room_device(room)
        st = f"{self.base}/room/{room.id}/state"
        k = room.id
        self._entity("binary_sensor", f"{k}_presence", dev, {
            "name": self.T("presence"), "device_class": "occupancy", "state_topic": st,
            "value_template": "{{ 'ON' if value_json.presence else 'OFF' }}"})
        self._entity("binary_sensor", f"{k}_motion", dev, {
            "name": self.T("motion"), "device_class": "motion", "state_topic": st,
            "value_template": "{{ 'ON' if value_json.motion_level > 1.5 else 'OFF' }}"})
        self._entity("sensor", f"{k}_person_count", dev, {
            "name": self.T("people_count"), "state_topic": st, "state_class": "measurement",
            "icon": "mdi:account-group", "unit_of_measurement": self.T("unit_people"),
            "value_template": "{{ value_json.count }}"})
        for cls, icon in (("adults", "mdi:human-male"), ("children", "mdi:human-child"), ("pets", "mdi:paw")):
            self._entity("sensor", f"{k}_{cls}", dev, {
                "name": self.T(f"count_{cls}"), "state_topic": st, "state_class": "measurement",
                "icon": icon, "value_template": f"{{{{ value_json.{cls} | default(0) }}}}"})
        self._entity("sensor", f"{k}_motion_level", dev, {
            "name": self.T("motion_level"), "state_topic": st, "state_class": "measurement",
            "icon": "mdi:motion-sensor", "entity_category": "diagnostic",
            "value_template": "{{ value_json.motion_level }}"})
        if self.full.detection.fall_detection:
            self._entity("binary_sensor", f"{k}_possible_fall", dev, {
                "name": self.T("possible_fall"), "device_class": "safety", "state_topic": st,
                "value_template": "{{ 'ON' if value_json.possible_fall else 'OFF' }}",
                "json_attributes_topic": st,
                "json_attributes_template": "{{ {'fall': value_json.fall} | tojson }}"})
            self._entity("button", f"{k}_reset_fall", dev, {
                "name": self.T("reset_fall"), "icon": "mdi:alarm-light-off",
                "command_topic": f"{self.base}/room/{room.id}/cmd/reset_fall", "payload_press": "1"})
        self._entity("sensor", f"{k}_breathing_rate", dev, {
            "name": self.T("breathing_rate"), "state_topic": st, "state_class": "measurement",
            "icon": "mdi:lungs", "unit_of_measurement": "breaths/min",
            # null while nobody is still or the signal is too weak -> HA shows "unknown"
            "value_template": "{{ value_json.breathing_bpm }}"})
        self._entity("sensor", f"{k}_persons", dev, {
            "name": self.T("postures"), "state_topic": st, "icon": "mdi:human-greeting",
            "value_template": "{{ value_json.persons | map(attribute='posture') | join(', ') or '" + self.T("nobody") + "' }}",
            "json_attributes_topic": st,
            "json_attributes_template": "{{ {'persons': value_json.persons} | tojson }}"})
        for p in POSTURES:
            self._entity("sensor", f"{k}_posture_{p}", dev, {
                "name": self.T("people_posture", posture=self.T(f"posture.{p}")), "state_topic": st, "state_class": "measurement",
                "icon": POSTURE_ICONS[p], "value_template": f"{{{{ value_json.postures.{p} }}}}"})
        for z in room.zones:
            zs = slug(z.name)
            self._entity("binary_sensor", f"{k}_zone_{zs}", dev, {
                "name": self.T("zone_occupied", zone=z.name), "device_class": "occupancy", "state_topic": st,
                "value_template": f"{{{{ 'ON' if value_json.zones['{z.name}'].occupied else 'OFF' }}}}"})
            self._entity("sensor", f"{k}_zone_{zs}_count", dev, {
                "name": self.T("zone_people", zone=z.name), "state_topic": st, "state_class": "measurement",
                "value_template": f"{{{{ value_json.zones['{z.name}'].count }}}}"})
            if z.bed:
                sl = f"value_json.zones['{z.name}'].sleep"
                self._entity("binary_sensor", f"{k}_zone_{zs}_in_bed", dev, {
                    "name": self.T("in_bed", zone=z.name), "device_class": "occupancy", "state_topic": st,
                    "icon": "mdi:bed", "value_template": f"{{{{ 'ON' if {sl}.in_bed else 'OFF' }}}}"})
                self._entity("sensor", f"{k}_zone_{zs}_restlessness", dev, {
                    "name": self.T("restlessness", zone=z.name), "state_topic": st, "state_class": "measurement",
                    "unit_of_measurement": "%", "icon": "mdi:sleep",
                    "value_template": f"{{{{ {sl}.restlessness }}}}"})
                self._entity("sensor", f"{k}_zone_{zs}_breathing", dev, {
                    "name": self.T("bed_breathing", zone=z.name), "state_topic": st, "state_class": "measurement",
                    "unit_of_measurement": "breaths/min", "icon": "mdi:lungs",
                    "value_template": f"{{{{ {sl}.breathing_bpm }}}}"})
                self._entity("sensor", f"{k}_zone_{zs}_out_of_bed", dev, {
                    "name": self.T("out_of_bed", zone=z.name), "state_topic": st, "state_class": "measurement",
                    "icon": "mdi:exit-run", "value_template": f"{{{{ {sl}.out_of_bed_count }}}}"})
        self._entity("button", f"{k}_calibrate", dev, {
            "name": self.T("calibrate_room"), "icon": "mdi:tune", "entity_category": "config",
            "command_topic": f"{self.base}/room/{room.id}/cmd/calibrate", "payload_press": "30"})
        self._entity("sensor", f"{k}_last_calibration", dev, {
            "name": self.T("last_calibration"), "state_topic": st, "device_class": "timestamp",
            "entity_category": "diagnostic", "value_template": "{{ value_json.last_calibration }}"})
        self._entity("binary_sensor", f"{k}_sensor_problem", dev, {
            "name": self.T("sensor_problem"), "device_class": "problem", "state_topic": st,
            "entity_category": "diagnostic",
            "value_template": "{{ 'ON' if value_json.health_warnings | length > 0 else 'OFF' }}",
            "json_attributes_topic": st,
            "json_attributes_template": "{{ {'warnings': value_json.health_warnings} | tojson }}"})
        self._radar_discovery(room, dev, st)

    def _radar_discovery(self, room: Room, dev: dict, st: str) -> None:
        """Vital signs exist only for rooms with a radar that reports them; never from WiFi."""
        radar, k = room.radar, room.id
        if radar is None:
            return
        if radar.heart_rate_entity:
            self._entity("sensor", f"{k}_heart_rate", dev, {
                "name": self.T("heart_rate_radar"), "state_topic": st, "state_class": "measurement",
                "icon": "mdi:heart-pulse", "unit_of_measurement": "bpm",
                "value_template": "{{ value_json.heart_rate_bpm }}",
                "json_attributes_topic": st,
                "json_attributes_template": "{{ {'source': value_json.heart_rate_source} | tojson }}"})
        if radar.breathing_entity:
            self._entity("sensor", f"{k}_radar_breathing_rate", dev, {
                "name": self.T("breathing_rate_radar"), "state_topic": st, "state_class": "measurement",
                "icon": "mdi:lungs", "unit_of_measurement": self.T("unit_breaths"),
                "value_template": "{{ value_json.radar_breathing_bpm }}"})

    # ------------------------------------------------------------ callbacks
    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            log.error("MQTT connection refused: %s", reason_code)
            return
        self.connected = True
        log.info("Connected to MQTT")
        client.publish(f"{self.base}/status", "online", retain=True)
        self._publish_discovery()
        client.subscribe(f"{self.base}/cmd/#")
        client.subscribe(f"{self.base}/room/+/cmd/#")
        client.subscribe(f"{self.cfg.discovery_prefix}/status")

    def _on_message(self, client, userdata, msg) -> None:
        if msg.topic == f"{self.cfg.discovery_prefix}/status":
            if msg.payload == b"online":
                self._publish_discovery()   # Home Assistant restarted.
            return
        parts = msg.topic[len(self.base) + 1:].split("/")
        room = parts[1] if parts[0] == "room" and len(parts) >= 4 else None
        cmd = parts[-1]
        try:
            self.on_command(cmd, room, msg.payload.decode())
        except Exception as e:  # noqa: BLE001
            log.warning("Command %s failed: %s", cmd, e)

    def _on_disconnect(self, *args) -> None:
        self.connected = False

    # --------------------------------------------------------------- state
    def publish(self, state: dict) -> None:
        if not self.connected:
            return
        nodes, offline = self._node_health(state)
        house = {
            "presence": state["presence"], "count": state["count"], "postures": state["posture_counts"],
            "floors": {f["id"]: {"presence": f["presence"], "count": f["count"]} for f in state["floors"]},
            "rooms": {r["id"]: {"presence": r["presence"], "count": r["count"]} for r in state["rooms"]},
            "nodes": nodes, "nodes_offline": offline,
        }
        self.client.publish(f"{self.base}/state", json.dumps(house))
        for r in state["rooms"]:
            payload = {
                "presence": r["presence"], "count": r["count"], "motion_level": r["motion_level"],
                "adults": r.get("adults", 0), "children": r.get("children", 0), "pets": r.get("pets", 0),
                "breathing_bpm": r.get("breathing_bpm"),
                "possible_fall": r.get("possible_fall", False), "fall": r.get("fall"),
                "floor": r["floor"], "postures": r["posture_counts"],
                "last_calibration": r["last_calibration"],
                "health_warnings": r.get("health_warnings", []),
                "persons": [{k: p.get(k) for k in ("id", "x", "y", "posture", "confidence", "body_class")}
                            for p in r["persons"]],
                "zones": {z["name"]: {"count": z["count"], "occupied": z["occupied"],
                                      **({"sleep": z["sleep"]} if z.get("sleep") else {})}
                          for z in r["zones"]},
            }
            payload.update(heart_rate_bpm=r.get("heart_rate_bpm"), heart_rate_source=r.get("heart_rate_source"),
                           radar_breathing_bpm=(r.get("radar") or {}).get("breathing_bpm"))
            self.client.publish(f"{self.base}/room/{r['id']}/state", json.dumps(payload))
            # one event per confirmed fall (for automations that want a trigger, not a state)
            fall = r.get("fall")
            if fall and fall.get("event_id") != self._fall_events_sent.get(r["id"]):
                self._fall_events_sent[r["id"]] = fall.get("event_id")
                self.client.publish(f"{self.base}/room/{r['id']}/event",
                                    json.dumps({"type": "fall", "room": r["id"], **fall}))
