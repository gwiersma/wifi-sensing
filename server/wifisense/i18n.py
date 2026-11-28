"""Translations for user-facing text produced by the server (Home Assistant
entity names, zone suggestions). The web UI has its own dictionary."""
from __future__ import annotations

LANGUAGES = ("en", "nl")

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "someone_home": "Someone home",
        "people_total": "People total",
        "people_posture": "People {posture}",
        "floor_occupied": "{floor} occupied",
        "floor_people": "{floor} people",
        "calibrate_all": "Calibrate all rooms",
        "presence": "Presence",
        "motion": "Motion",
        "people_count": "People count",
        "motion_level": "Motion level",
        "postures": "Postures",
        "nobody": "nobody",
        "zone_occupied": "{zone} occupied",
        "zone_people": "{zone} people",
        "calibrate_room": "Calibrate empty room",
        "unit_people": "people",
        "node_online": "{node} connectivity",
        "node_packet_rate": "{node} packet rate",
        "node_rssi": "{node} RSSI",
        "nodes_offline": "Nodes offline",
        "posture.walking": "walking",
        "posture.standing": "standing",
        "posture.sitting": "sitting",
        "posture.lying": "lying",
        "zone.sitting": "Seating area",
        "zone.lying": "Lying area",
        "zone.standing": "Standing area",
        "zone.walking": "Walkway",
        "warn.node_outside": "Node {node} is outside the room ({x:.1f}, {y:.1f}); move it.",
        "warn.node_excluded": "Node {node} is on/next to a shared wall or in a private zone; move it to an interior wall.",
        "warn.few_nodes": "Fewer than 3 nodes: position and people count are unreliable.",
    },
    "nl": {
        "someone_home": "Iemand thuis",
        "people_total": "Personen totaal",
        "people_posture": "Personen {posture}",
        "floor_occupied": "{floor} bezet",
        "floor_people": "{floor} personen",
        "calibrate_all": "Kalibreer alle ruimtes",
        "presence": "Aanwezigheid",
        "motion": "Beweging",
        "people_count": "Aantal personen",
        "motion_level": "Bewegingsniveau",
        "postures": "Houdingen",
        "nobody": "niemand",
        "zone_occupied": "{zone} bezet",
        "zone_people": "{zone} personen",
        "calibrate_room": "Kalibreer lege ruimte",
        "unit_people": "personen",
        "node_online": "{node} verbinding",
        "node_packet_rate": "{node} pakketsnelheid",
        "node_rssi": "{node} RSSI",
        "nodes_offline": "Nodes offline",
        "posture.walking": "lopend",
        "posture.standing": "staand",
        "posture.sitting": "zittend",
        "posture.lying": "liggend",
        "zone.sitting": "Zitplek",
        "zone.lying": "Ligplek",
        "zone.standing": "Staplek",
        "zone.walking": "Looproute",
        "warn.node_outside": "Node {node} staat buiten de ruimte ({x:.1f}, {y:.1f}); verplaats hem.",
        "warn.node_excluded": "Node {node} staat op/naast een gedeelde muur of in een privézone; verplaats hem naar een binnenmuur.",
        "warn.few_nodes": "Minder dan 3 nodes: positie en aantal personen zijn dan onbetrouwbaar.",
    },
}


def t(lang: str, key: str, **kw) -> str:
    table = TEXTS.get(lang, TEXTS["en"])
    return table.get(key, TEXTS["en"].get(key, key)).format(**kw)
