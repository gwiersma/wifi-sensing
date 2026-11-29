# WiFi Sensing

Install and start a Supervisor-provided MQTT broker such as Mosquitto broker,
then set up the Home Assistant MQTT integration. Install WiFi Sensing, save
its options on the Configuration tab, and start it. Point your ESP32 nodes
at the Home Assistant host's LAN address on UDP port 5566.

The add-on registers **Open Web UI** with Home Assistant ingress. The dashboard
currently uses root-relative URLs for its scripts, stylesheets, API calls, and
WebSocket. The UI requires the ingress URL follow-up before it can be used
from Home Assistant.

## Options

| Option | Default | Description |
| --- | --- | --- |
| `language` | `en` | Language for Home Assistant entities and suggested zones. Use `en` or `nl`. |
| `performance` | `normal` | Use `low` to reduce the processing rate on slower hosts. |
| `mqtt.use_ha_service` | `true` | Read the broker address and credentials from Supervisor. |
| `mqtt.host`, `mqtt.port`, `mqtt.username`, `mqtt.password` | Empty strings and port `1883` | Set `mqtt.use_ha_service` to `false` to use these settings. Supervisor still requires an MQTT service for installation. |
| `fall_detection` | `false` | Enable experimental possible-fall estimates. |
| `simulator` | `false` | Enable the built-in simulator for a demo without ESP32 nodes. |

On each start, the add-on reads these options and writes the effective server
configuration to `/run/wifisense.yaml`. For advanced settings such as rooms and
node positions, put a file named `wifisense.yaml` in this add-on's configuration
folder (mounted at `/config`). Use the repository's `config/config.example.yaml`
as a reference. The add-on options take precedence for the settings in the table.
Layout and sensing state persist in `/data`.

## Build and networking

Supervisor builds the image from the add-on directory. The Dockerfile fetches
the server source at a pinned revision from this repository. When updating the
packaged server, update `WIFISENSE_REF` and the add-on version together.

The add-on uses host networking. Reserve UDP port 5566 for CSI. TCP port 8099
accepts requests from the Supervisor ingress proxy, and the backend listens
on loopback port 8098.

The add-on icon and logo are placeholders.
