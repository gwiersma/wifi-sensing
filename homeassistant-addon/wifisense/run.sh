#!/usr/bin/with-contenv bashio
set -e

export WIFISENSE_CONFIG=/run/wifisense.yaml
export WIFISENSE_DATA_DIR=/data

unset MQTT_HOST MQTT_PORT MQTT_USERNAME MQTT_PASSWORD
if bashio::config.true 'mqtt.use_ha_service'; then
    if ! bashio::services.available mqtt; then
        bashio::log.fatal "The Supervisor MQTT service is unavailable."
        exit 1
    fi
    MQTT_HOST="$(bashio::services mqtt host)"
    MQTT_PORT="$(bashio::services mqtt port)"
    MQTT_USERNAME="$(bashio::services mqtt username)"
    MQTT_PASSWORD="$(bashio::services mqtt password)"
    export MQTT_HOST MQTT_PORT MQTT_USERNAME MQTT_PASSWORD
fi

(
    umask 077
    python3 - <<'PY'
import json
import os
from pathlib import Path

import yaml

options = json.loads(Path("/data/options.json").read_text())
custom_config = Path("/config/wifisense.yaml")
config = {}
if custom_config.is_file():
    config = yaml.safe_load(custom_config.read_text()) or {}
    if not isinstance(config, dict):
        raise SystemExit("/config/wifisense.yaml must contain a YAML mapping.")

mqtt_options = options["mqtt"]
if mqtt_options["use_ha_service"]:
    broker = {key: os.environ[f"MQTT_{key.upper()}"]
              for key in ("host", "port", "username", "password")}
else:
    broker = {key: mqtt_options[key] for key in ("host", "port", "username", "password")}
if not broker["host"].strip():
    raise SystemExit("The MQTT broker host is empty. Check the selected broker settings.")
broker["port"] = int(broker["port"])
broker["username"] = broker["username"] or None
broker["password"] = broker["password"] or None

config["language"] = options["language"]
config["performance"] = options["performance"]
config["data_dir"] = os.environ["WIFISENSE_DATA_DIR"]
config["web"] = {"host": "127.0.0.1", "port": 8098}
config.setdefault("detection", {})["fall_detection"] = options["fall_detection"]
config.setdefault("sources", {}).setdefault("simulator", {})["enabled"] = options["simulator"]
config.setdefault("mqtt", {}).update(broker, enabled=True)

Path(os.environ["WIFISENSE_CONFIG"]).write_text(yaml.safe_dump(config))
PY
)

unset MQTT_HOST MQTT_PORT MQTT_USERNAME MQTT_PASSWORD
nginx -c /etc/nginx/wifisense.conf
exec wifisense
