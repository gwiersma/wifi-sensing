# wifi-sensing

> 🇳🇱 Nederlands: [README.nl.md](README.nl.md)

Camera-free presence detection for Home Assistant using WiFi **Channel State
Information (CSI)** from cheap ESP32 boards. It detects **people per room**,
their **position** and an estimated **posture** (walking / standing / sitting /
lying), across **multiple rooms and floors**.

```
 ESP32 nodes (per room)              wifisense container                    Home Assistant
┌───────────────────────┐  UDP  ┌───────────────────────────────┐  MQTT  ┌─────────────────────┐
│ ESP-NOW sensing frames │─────▶│ CSI per link → baseline/score  │──────▶│ device per room/area │
│ CSI of each other's    │ 5566 │ radio tomography per room      │       │ presence, people,    │
│ frames                 │      │ tracker + posture (heur./kNN)  │       │ posture, zones       │
└───────────────────────┘       │ web UI :8080                   │       │ floor & house totals │
 optional: Linux WiFi adapter ─▶│                                │       └─────────────────────┘
 in monitor mode (RSSI)          └───────────────────────────────┘
```

**Status:** early, works well in simulation and is ready for field testing.
Expect presence to be solid and counting/posture to be estimates; see
[honest expectations](#honest-expectations) and the
[real-world test plan](docs/TESTPLAN.md).

## How it works

1. **Every node** joins your WiFi and broadcasts a tiny ESP-NOW frame ~20×/s
   (OFDM 6 Mbps). All other nodes measure CSI on it: the amplitude of each
   subcarrier. *N* nodes in a room give *N·(N−1)* links.
2. **The server** scores how much each link deviates from the empty-room
   baseline. Fast fluctuations mean motion; a shifted amplitude profile or RSSI
   drop means someone is there, even when sitting still.
3. **Radio tomography** reconstructs a heat map of each room from all link
   scores. An iterative "explain-away" step separates multiple people, and a
   tracker follows them over time.
4. **Posture** comes from nodes at different heights (low ≈ 0.5 m, high ≈
   1.7 m):
   - standing disturbs low and high links;
   - sitting disturbs mostly low links;
   - lying disturbs almost only low links.

   Motion and speed add *walking*. Record a few examples in the web UI to
   train a per-house classifier.
5. **Home Assistant** gets everything via MQTT discovery:
   - one device per room, assigned to its area;
   - floor and house totals.

## Hardware

| | |
|---|---|
| Nodes | ESP32, ESP32-S3, ESP32-C3 or ESP32-C6. S3/C6 with an external antenna work best. **Not** ESP8266 boards (Wemos D1, NodeMCU): they have no CSI. Pin-compatible alternatives: *D1 mini ESP32*, *Lolin S3/C3 mini*. |
| Per room | At least 3, ideally 4: two low (~0.5 m, at the outlet) and two high (~1.7 m). No separate middle node needed: the diagonal links between low and high nodes cover middle heights. A third height (~1.2 m) only helps for adult/child estimation. |
| Host | Anything that runs a container: Raspberry Pi 4/5, NUC, NAS, HA host. |

## Quick start

### 1. Try it without hardware

```bash
git clone https://github.com/gwiersma/wifi-sensing && cd wifi-sensing
WIFISENSE_SIMULATOR=true docker compose up -d --build
```

Open `http://<host>:8080`. A simulated house with three people appears after
~40 s. The green dotted circles are the simulated truth.

### 2. Flash the nodes

#### From the web dashboard

Open **Install ESP32 firmware** in the dashboard’s **Nodes** card. Use desktop
Chrome or Edge on HTTPS, or open `http://localhost:8080/flash` when the server
runs on the same computer as the browser. An HTTP address on your LAN cannot
access the browser’s USB serial interface.

1. Plug an ESP32, ESP32-S3, ESP32-C3 or ESP32-C6 into the computer with a USB data cable.
2. Enter the Wi-Fi network and the WiFi Sensing server’s IPv4 address or hostname.
   The default UDP port is 5566. For a mesh, enter the access point’s BSSID under
   **Advanced options** so the nodes in the room use the same radio channel.
3. Choose **Select USB device and install**, pick the board’s serial port, and
   leave the cable connected until verification finishes.

Published server images include firmware for all four chip families. On a
source checkout, select a matching `firmware-<chip>.json` from
[GitHub releases](https://github.com/gwiersma/wifi-sensing/releases) under
**Advanced options**, or build the firmware and create a local bundle:

```bash
cd firmware
idf.py set-target esp32s3 build
python3 web_bundle.py build build/web
```

Select the resulting `build/web/firmware-esp32s3.json` in the installer. To make
it available automatically in a locally built server image, copy it to
`server/wifisense/static/` before building the image. Use the default
`partitions.csv` for browser installation.

Current bundles require at least 4 MB of flash for the partition layout.
The installer can still load a previously built, pre-OTA bundle on a smaller
board.

#### From the command line

You need [ESP-IDF 5.4](https://docs.espressif.com/projects/esp-idf/), or just
the container:

```bash
cd firmware
idf.py set-target esp32s3          # esp32 / esp32c3 / esp32c6
idf.py menuconfig                  # "WiFi Sensing node": SSID, password, server IP, BSSID lock, TX power
idf.py -p /dev/ttyUSB0 flash monitor
```

If the board was previously configured by the browser, run `idf.py erase-flash`
before flashing to switch back to the `menuconfig` settings. This erases flash
data on the selected board.

The serial log shows the node's MAC. New nodes also appear in the web UI under
*Unknown nodes*.

**Mesh WiFi or one AP per floor:** ESP-NOW only works between nodes on the
**same channel**. Lock all nodes of a room to the same AP with *Lock to access
point (BSSID)*. Send to the server's IP rather than broadcast.

#### Update nodes over the network

Network updates require boards with at least 4 MB flash. Flash each node once
via USB with the new partition table. In the USB installer's **Advanced
options**, enter the server's HTTP(S) origin as seen by the ESP32 and the
OTA node token. Place the node in a room in the dashboard so the server accepts
its version and progress reports.

Enable OTA in the server configuration and set two different random secrets
of 32–64 URL-safe characters. The server also reads these tokens from
`WIFISENSE_OTA_ADMIN_TOKEN` and `WIFISENSE_OTA_NODE_TOKEN`.

```yaml
ota:
  enabled: true
  admin_token: "<administrator token>"
  node_token: "<node token>"
```

Open **Nodes → Network firmware updates**, enter the administrator token,
and upload the WiFi Sensing application image for each chip type
(`wifisense_node.bin` from the build, or the matching chip's application
binary from a release). Then queue an update for one node or all eligible
nodes. The page shows the current firmware version and update progress.
Uploaded images and queued jobs are held in memory until the server restarts.

Keep the OTA endpoints and nodes on a trusted local network. Prefer HTTPS
with a certificate trusted by the ESP-IDF certificate bundle. For HTTPS the
node uses NTP to set its clock after power loss. Plain HTTP exposes the node
token and update traffic to devices that can inspect or alter the connection.
Give only the node token to devices and keep the administrator token for the
web UI. ESP-IDF signed application verification can be enabled for deployments
that require an additional image authenticity check. The bootloader retains
the previous image, and firmware confirms the new slot after Wi-Fi and sensing
initialize. If Wi-Fi never connects, the firmware requests rollback.

### 3. Run the server

```bash
cp config/config.example.yaml config/config.yaml   # MQTT, language; rooms can also be drawn in the UI
docker compose up -d --build
```

Then, in the web UI:
1. **Draw your map:**
   - floors;
   - rooms as one or more boxes in meters (an L-shaped room = two boxes);
   - zones.
2. **Place the nodes** at their measured positions and heights.
3. **Calibrate** each room while it is empty (30 s).
4. Optionally **train postures**: one person, a few 15 s recordings per posture.

### 4. Home Assistant

1. Enable MQTT in `config.yaml`, or set `MQTT_HOST`, `MQTT_USERNAME` and `MQTT_PASSWORD` in compose.
2. Set `language: en | nl` for entity names.

Devices appear under *Settings → Devices & services → MQTT*:

| Device | Entities |
|---|---|
| **WiFi Sensing** (house) | Someone home · People total · people per posture · per floor *occupied* and *people* · *Calibrate all rooms* button |
| **WiFi Sensing ‹room›** (area = room) | Presence · Motion · People count · Postures (attribute `persons` with position and posture) · people per posture · per zone *occupied* and *people* · *Calibrate empty room* button |

## Privacy: don't monitor your neighbours

WiFi goes through walls, so the system is built to stay inside your home.

**Built in:**
- **Own frames only.** Nodes only measure frames from your own nodes and your
  own router. Other people's devices are ignored and their MACs are never
  stored.
- **Same-room links only.** A link only counts when both ends are in the same
  room.
- **Local only.** Everything runs locally: no cloud.

**You configure (per room):**
- **Shared walls:** mark them and set a strip width.
- **Private zones:** extra rectangles.

  In both, nothing is ever detected, the heat map stays empty, and links that
  run mostly through them are ignored. The UI warns when a node sits on a
  shared wall.

**Placement:**
- Mount nodes on interior walls.
- Lower the TX power in `menuconfig` until links barely keep ~20 Hz.
- Keep the monitor-mode source on `accept_unknown: false` (the default).

## Testing

| What | How |
|---|---|
| Unit/integration tests | `cd server && python -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest` |
| Quality vs. simulated truth | `.venv/bin/python -m wifisense.evaluate --persons 1 2 3` |
| Firmware build | `podman run --rm -v $PWD/firmware:/project -w /project docker.io/espressif/idf:v5.4.1 idf.py set-target esp32s3 build` |
| In your house | Follow [docs/TESTPLAN.md](docs/TESTPLAN.md), from a 2-node bench test to a one-week soak test. |

## Honest expectations

Simulation results for one room with 6 nodes
(`python -m wifisense.evaluate`):

| | 1 person | 2 people | 3 people |
|---|---|---|---|
| presence correct | 94 % | 100 % | 100 % |
| count exactly right | 91 % | 40 % | 32 % |
| median position error | 0.5 m | 0.8 m | 0.8 m |

- **Presence and motion** per room are the strong part.
- **Counting:** people closer than ~1 m merge into one detection. Someone lying
  down (only low links) is easily missed next to someone standing.
- **Posture** is an estimate: train it per house. The skeletons in the UI are a
  *rendering* of the estimated posture, not measured joints.
- **Breathing rate** is reported only for a person who is still (sitting,
  lying, sleeping), from CSI amplitude in the 6–30 breaths/min band. It also
  keeps a motionless person "present". In simulation the error is well under
  1 breath/min, but the simulated chest motion is idealised; expect ±1–3
  breaths/min at home, and nothing at all when two people share one spot (e.g.
  one bed). **Not a medical device.** Heart rate is deliberately not derived
  from WiFi: see the mmWave radar issue.
- **Possible fall** (per room, **experimental, off by default**: set
  `detection.fall_detection: true`). In simulation it catches ~70 % of falls
  with ~2 false alarms per 30 min of very lying-heavy activity. Training
  postures per house should help. Someone goes from upright to lying on the
  floor within ~2.5 s (no sitting phase in between) and is still down after
  30 s. Lying down on purpose (sitting first) or inside a zone marked
  `allow_lying` (couch, bed) does not trigger it. HA gets a `binary_sensor`,
  a one-shot MQTT event (`<base>/room/<id>/event`) and a reset button. This is
  an **assistive signal, not a certified fall alarm**. Check it with the test
  plan before relying on it.
- Real homes differ from simulation. Please share results from the test plan.

## Using a Linux WiFi adapter

A spare adapter that supports monitor mode can act as an extra receiver
(`sources.monitor` in the config). It uses RSSI only, because standard drivers
don't expose CSI. It needs `network_mode: host` and `cap_add: [NET_ADMIN,
NET_RAW]`. It only listens to your own nodes.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Coding agents: see [AGENTS.md](AGENTS.md).

## License

[MIT](LICENSE)
