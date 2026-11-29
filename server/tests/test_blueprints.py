"""Static checks for the Home Assistant blueprints in homeassistant/blueprints/."""
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BLUEPRINTS = ROOT / "homeassistant" / "blueprints"

# blueprint -> {input name: (domain, device_class)} for every WiFi Sensing entity input
WIFISENSE_INPUTS = {
    "room_lights": {"presence": ("binary_sensor", "occupancy")},
    "zone_scene": {"occupancy": ("binary_sensor", "occupancy")},
    "away_calibration": {"sensing_presence": ("binary_sensor", "occupancy")},
    "fall_notification": {"fall_sensor": ("binary_sensor", "safety"), "reset_button": ("button", None)},
    "node_offline_alert": {"connectivity": ("binary_sensor", "connectivity")},
}


class Input(str):
    """Value of an `!input` tag."""


def load(path: Path) -> tuple[dict, set[str]]:
    """Parse a blueprint, resolving HA's `!input` tag and collecting the referenced inputs."""
    class Loader(yaml.SafeLoader):
        pass

    refs: set[str] = set()

    def input_reference(loader, node):
        name = loader.construct_scalar(node)
        refs.add(name)
        return Input(name)

    Loader.add_constructor("!input", input_reference)
    with path.open() as f:
        return yaml.load(f, Loader=Loader), refs  # noqa: S506 - SafeLoader subclass


def walk(node):
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def test_every_blueprint_is_covered():
    assert {p.stem for p in BLUEPRINTS.glob("*.yaml")} == set(WIFISENSE_INPUTS)


@pytest.mark.parametrize("name", sorted(WIFISENSE_INPUTS))
def test_blueprint_yaml_inputs_and_selectors(name):
    data, refs = load(BLUEPRINTS / f"{name}.yaml")
    bp = data["blueprint"]
    assert bp["domain"] == "automation"
    assert bp["name"].startswith("WiFi Sensing")
    inputs = bp["input"]
    # every input is used and every !input refers to a declared input
    assert refs == set(inputs)
    assert data["triggers"] and data["actions"]
    assert data.get("mode") in {"single", "restart", "queued", "parallel"}
    for key, (domain, device_class) in WIFISENSE_INPUTS[name].items():
        flt = inputs[key]["selector"]["entity"]["filter"][0]
        assert flt["integration"] == "mqtt"
        assert flt["device"]["manufacturer"] == "wifisense"
        assert flt["domain"] == domain
        assert flt.get("device_class") == device_class


@pytest.mark.parametrize("name", sorted(WIFISENSE_INPUTS))
def test_readme_import_link(name):
    readme = (ROOT / "README.md").read_text()
    raw = f"https://raw.githubusercontent.com/gwiersma/wifi-sensing/main/homeassistant/blueprints/{name}.yaml"
    link = f"https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url={quote(raw, safe='')}"
    assert link in readme


def test_room_lights_off_delay():
    data, _ = load(BLUEPRINTS / "room_lights.yaml")
    assert data["blueprint"]["input"]["off_delay"]["default"] > 0
    vacant = next(t for t in data["triggers"] if t.get("id") == "vacant")
    assert vacant["to"] == "off" and vacant["for"] == {"seconds": "off_delay"}


def test_away_publishes_away_command():
    data, _ = load(BLUEPRINTS / "away_calibration.yaml")
    assert data["blueprint"]["input"]["topic"]["default"] == "wifisense/cmd/away"
    publish = next(n for n in walk(data["actions"]) if isinstance(n, dict) and n.get("action") == "mqtt.publish")
    assert publish["data"]["topic"] == "topic"
    assert "'on'" in publish["data"]["payload"] and "'off'" in publish["data"]["payload"]
    assert publish["data"]["retain"] is True


def test_fall_notification_confirms_and_resets():
    data, _ = load(BLUEPRINTS / "fall_notification.yaml")
    assert data["triggers"][0]["entity_id"] == "fall_sensor" and data["triggers"][0]["to"] == "on"
    nodes = [n for n in walk(data["actions"]) if isinstance(n, dict)]
    notify = next(n for n in nodes if n.get("domain") == "mobile_app" and n.get("type") == "notify")
    assert len(notify["data"]["actions"]) == 2
    press = next(n for n in nodes if n.get("action") == "button.press")
    assert press["target"]["entity_id"] == "reset_button"
    wait = next(n for n in nodes if "wait_for_trigger" in n)
    assert {t["id"] for t in wait["wait_for_trigger"]} == {"ok", "help", "cleared"}
    assert wait["continue_on_timeout"] is True


def test_entity_names_match_discovery():
    """The blueprints point users at these entities; make sure the server still creates them."""
    src = (ROOT / "server" / "wifisense" / "mqtt_ha.py").read_text()
    for needle in ('f"{k}_presence"', 'f"{k}_possible_fall"', '"device_class": "safety"',
                   'f"{k}_reset_fall"', 'f"{k}_zone_{zs}"', '"manufacturer": "wifisense"', "/cmd/away"):
        assert needle in src
