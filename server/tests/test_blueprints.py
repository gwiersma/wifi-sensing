from pathlib import Path

import yaml


def test_home_assistant_blueprint_yaml_and_import_links():
    root = Path(__file__).resolve().parents[2]
    readme = (root / "README.md").read_text()

    class Loader(yaml.SafeLoader):
        references: set[str]

    def input_reference(loader, node):
        name = loader.construct_scalar(node)
        loader.references.add(name)
        return name

    Loader.add_constructor("!input", input_reference)
    expected = {
        "room_lights": "presence",
        "zone_scene": "occupancy",
        "away_calibration": "sensing_presence",
    }
    for name, sensor in expected.items():
        path = root / "homeassistant" / "blueprints" / f"{name}.yaml"
        loader = Loader(path.read_text())
        loader.references = set()
        try:
            data = loader.get_single_data()
            inputs = data["blueprint"]["input"]
            assert data["blueprint"]["domain"] == "automation"
            assert loader.references == set(inputs)
            assert data["triggers"] and data["actions"]
            selection = inputs[sensor]["selector"]["entity"]["filter"][0]
            assert selection["integration"] == "mqtt"
            assert selection["device"]["manufacturer"] == "wifisense"
            assert f"homeassistant%2Fblueprints%2F{name}.yaml" in readme
        finally:
            loader.dispose()
