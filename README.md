# wifi-sensing

> 🇳🇱 Nederlands: [README.nl.md](README.nl.md)

> [!WARNING]
> **Work in progress: not yet tested in a real home.** Everything here was developed and measured against the built-in **simulator**. Firmware builds and the server's tests pass, but no real ESP32 deployment has been validated yet. Accuracy figures in this README are simulation results.
>
> Don't rely on it for safety, health or security purposes. Field-test reports via [docs/TESTPLAN.md](docs/TESTPLAN.md) are very welcome.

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

**Status:** work in progress. It works in simulation and is ready for its first field tests, but is untested in real homes. In simulation, presence is solid while counting, posture and adult/child/pet are estimates. See [honest expectations](#honest-expectations) and the [real-world test plan](docs/TESTPLAN.md).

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
| Per room | At least 3, ideally 4: two low (~0.5 m, at the outlet) and two high (~1.7 m). Spread the **low** nodes around the room (opposite walls): people lying down are only seen by low links. No separate middle node needed: the diagonal links between low and high nodes cover middle heights. A third height (~1.2 m) only helps for adult/child estimation. |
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

The web UI has no login by default; see [Authentication (OIDC)](#authentication-oidc)
before making it reachable beyond your LAN.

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

The room devices also show diagnostics for their placed nodes. Packet rate
sums the active links involving each node, and RSSI is the median of the most
recent readings on those links. A shared node appears on its first configured
room device. The house device lists offline node IDs in the **Nodes offline**
sensor's attributes.

### Install as a Home Assistant add-on

On a Home Assistant installation with Supervisor, install and start an MQTT
broker such as Mosquitto broker and set up the MQTT integration. In the add-on
store, open **Repositories** from the menu and add
`https://github.com/gwiersma/wifi-sensing`. Install **WiFi Sensing**, review its
options on the **Configuration** tab, and start it. WiFi Sensing uses the
Supervisor MQTT service by default. Point ESP32 nodes to the Home Assistant
host's LAN address on UDP port 5566, or enable the simulator for a demo.

The **Open Web UI** entry is registered. The dashboard still needs relative
URLs to load through ingress. See the [add-on documentation](homeassistant-addon/wifisense/DOCS.md)
for options and file-based setup.

### Automatic recalibration while away

Publish `on` to `wifisense/cmd/away` when everyone leaves and `off` when someone
returns. Substitute your configured MQTT base topic if it differs. The server
waits for every room to report no presence with live sensing data for
`calibration.auto_after_s` seconds (default 600) and starts a 30-second
calibration at most once per `calibration.auto_interval_h` hours (default 24).
It discards the new samples if presence returns or a room loses coverage.
Each room device reports its last successful calibration time.

Without an away signal, each room also recalibrates itself: after
`calibration.room_auto_after_s` seconds (default 1800) with no presence, no
tracked person, no breathing and no motion on any of its links, the room takes
its last ~30 s of quiet measurements as the new baseline, at most once per
`calibration.room_auto_interval_h` hours (default 6). Sensing never pauses for
this. Set `room_auto_after_s: 0` to turn it off.

```yaml
alias: Report household away state to WiFi Sensing
triggers:
  - trigger: state
    entity_id: group.family
    to: null
  - trigger: homeassistant
    event: start
actions:
  - action: mqtt.publish
    data:
      topic: wifisense/cmd/away
      payload: "{{ 'on' if is_state('group.family', 'not_home') else 'off' }}"
      retain: true
```

The **Away mode and recalibration** blueprint below sends this command for you.

### Home Assistant blueprints

Ready-made automations in [`homeassistant/blueprints/`](homeassistant/blueprints/).
Each entity input only lists WiFi Sensing entities (MQTT devices from
manufacturer `wifisense`). Requires Home Assistant 2024.10 or newer.

| Blueprint | What it does | |
|---|---|---|
| **Room lights** | Turns lights on when a room's *Presence* turns on and off after the room has been empty for the off delay (default 120 s). | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Froom_lights.yaml) |
| **Zone scene** | Activates a scene when a zone's *occupied* (or a bed's *in bed*) sensor turns on, and optionally another scene once it has been empty for a while. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Fzone_scene.yaml) |
| **Away mode and recalibration** | Follows a person group, `zone.home` or alarm panel: runs your away and return actions and publishes `on`/`off` to `<base>/cmd/away`, so the server recalibrates the empty rooms. Set the topic if your `base_topic` is not `wifisense`. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Faway_calibration.yaml) |
| **Possible fall notification** | Sends an actionable notification to a phone with the Companion app when a room's *Possible fall* turns on. *OK, reset* presses the room's *Reset fall alarm* button; *Send help*, or no answer within the timeout (default 5 min), runs your escalation actions. Needs `detection.fall_detection: true`. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Ffall_notification.yaml) |
| **Node offline alert** | Runs your notification action when a selected node stays offline for five minutes by default. Choose a different delay if needed. A node that comes back online before the delay expires cancels the alert. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Fnode_offline_alert.yaml) |

## Kubernetes (Helm)

Install from the repository root with Helm 3 on a Kubernetes cluster such as k3s.

```bash
helm upgrade --install wifisense ./charts/wifisense \
  --namespace wifisense --create-namespace
```

ESP32 nodes sending UDP broadcasts on port 5566 need `hostNetwork: true`, the
default. The Kubernetes node running the pod must be on the ESP32s' LAN. Open
`http://<pod-node-ip>:8080` for the dashboard. For unicast, set
`hostNetwork: false` and `service.type: LoadBalancer` or `NodePort`. Point the
ESP32s at the LoadBalancer IP on UDP 5566 or a node IP on the Service's UDP
NodePort. The Service also exposes HTTP on TCP 8080 or its HTTP NodePort.

Use `-f values.yaml` with your own overrides. Put server settings under
`config`, or set `existingConfigMap` to a ConfigMap with a `config.yaml` key.
Set `persistence.size` for the `/data` volume, or set
`persistence.existingClaim` to reuse a PVC. Keep MQTT credentials, OIDC and
session secrets, and API and OTA tokens in `secrets` or an `existingSecret`.
Secret keys are environment variable names. Use `WIFISENSE_API_TOKENS` for a
JSON array of API token objects with `name`, `token`, and `role`. Create
existing resources in the release namespace and restart the Deployment after
updating an existing ConfigMap or Secret. See all settings and Secret keys in
the [chart values](charts/wifisense/values.yaml).

For Ingress, set `ingress.enabled`, `ingress.className` (for example, `nginx`
or `traefik`), and `ingress.host`. The root path forwards the dashboard and its
`/ws` WebSocket. Set controller-specific options through
`ingress.annotations` and configure TLS with `ingress.tls`. For OIDC behind
Ingress, set `auth.public_base_url` to the public URL and
`auth.trust_proxy: true` in the app configuration.

For a Linux WiFi adapter in monitor mode, enable `monitor.enabled`, keep
`hostNetwork: true`, and use `nodeSelector` to place the pod on the node with
the adapter. Set the interface under `config.sources.monitor.interface`. The
pod runs as root with `NET_ADMIN` and `NET_RAW` in this mode.


### Security settings

The chart's defaults follow the Kubernetes *restricted* profile as far as the app allows:
- the pod runs non-root (uid/gid 10001) with `seccompProfile: RuntimeDefault` and no service account token;
- `allowPrivilegeEscalation: false`, `privileged: false` and **`readOnlyRootFilesystem: true`**, with only `/data` (PVC) and a small `/tmp` writable;
- **`capabilities.drop: [ALL]`**.

All of it can be changed via `podSecurityContext` and `securityContext` in `values.yaml`.

There is **one exception**: `monitor.enabled: true` adds `NET_ADMIN` and `NET_RAW` and runs as root, because a WiFi adapter in monitor mode needs a raw socket. Leave it off unless you use that source.

`networkPolicy.enabled` restricts:
- HTTP to `httpFrom`;
- UDP 5566 to `csiFrom`;
- egress, optionally, to DNS plus your own rules (MQTT, OIDC).

Most CNIs don't enforce NetworkPolicies on `hostNetwork` pods, so they only take effect with `hostNetwork: false`. `hostNetwork`/`hostPort` don't pass the *baseline* Pod Security Standard. With the default, use a namespace labelled `pod-security.kubernetes.io/enforce=privileged`, or `hostNetwork: false` with a LoadBalancer/NodePort Service, which works under *restricted*.

## Authentication (OIDC)

> [!WARNING]
> With the default `auth.mode: none` there is **no login**: anyone who can reach
> port 8080 sees who is home, edits the layout and can upload firmware. That is
> fine on a trusted home LAN only. **Enable `auth.mode: oidc` before the UI is
> reachable from anywhere else** (port forward, VPN with guests, a reverse proxy
> on the internet, a shared network).

With `auth.mode: oidc` the web UI, the REST API and the WebSocket require a login
through your OpenID Connect provider (Authentik, Keycloak, Authelia, Zitadel,
Google, ...). MQTT / Home Assistant is not affected.

```yaml
auth:
  mode: oidc
  public_base_url: https://wifisense.example.com
  trust_proxy: true                  # behind a reverse proxy, see below
  oidc:
    issuer: https://auth.example.com/application/o/wifisense/
    client_id: wifisense
    client_secret: ...               # or env WIFISENSE_OIDC_CLIENT_SECRET
    scopes: [openid, profile, email, groups]
    allowed_groups: [wifisense-admins]
    viewer_groups: [wifisense-viewers]
  api_tokens:
    - {name: ha-script, token: <at least 32 random characters>, role: viewer}
```

Register these URLs with the provider:

| | URL |
|---|---|
| Redirect URI | `<public_base_url>/auth/callback` |
| Post-logout redirect URI | `<public_base_url>/auth/logged-out` |

**Roles.** *Admin* (members of `allowed_groups` or listed in `allowed_emails`)
can do everything. *Viewer* (`viewer_groups` / `viewer_emails`) sees the
dashboard, the read-only API and the WebSocket; admin controls are hidden and the
server rejects their requests. Email lists only match when the provider marks
the address as verified (`email_verified: true`); groups are the more robust
choice. A user in no list is refused, unless you set `default_role`.

| Route group | Anonymous | Viewer | Admin |
|---|---|---|---|
| `GET /healthz`, `/auth/login`, `/auth/callback`, `/auth/me`, `/auth/logged-out` | ✓ | ✓ | ✓ |
| Dashboard `/`, `/static/*`, `GET /api/*` (state, rooms, floors, plans, activity), API docs, WebSocket `/ws` | – | ✓ | ✓ |
| Everything that changes something (`POST`/`PUT`/`DELETE /api/*`: layout, rooms, floors, floor plans, calibration, training, reset fall, activity) | – | – | ✓ |
| `/flash`, `/ota`, `/api/ota/*` (admins also still need the OTA admin token) | – | – | ✓ |
| `/api/ota/node`, `/api/ota/image/*` (ESP32 nodes, OTA node token) | node token | node token | node token |

**Sessions and CSRF.** After login the browser gets a signed `HttpOnly`,
`SameSite=Lax` session cookie (`Secure` when served over HTTPS) that expires on
the server after `session_max_age_s` (12 h by default). The signing secret comes
from `auth.session_secret` / `WIFISENSE_SESSION_SECRET`, or is generated once in
`data_dir/session_secret`; deleting that file signs everybody out. Every
state-changing browser request must carry the session's CSRF token
(`X-CSRF-Token`, added by the UI) and a matching `Origin`. *Sign out* ends the
session and, when the provider supports it, its single sign-on session too.

**Scripts.** Send an API token as `Authorization: Bearer <token>` or
`X-API-Token: <token>` (use the latter for `/api/ota/*`, where `Authorization`
carries the OTA token). API tokens are compared in constant time and never logged.

```bash
curl -H "Authorization: Bearer $WIFISENSE_TOKEN" https://wifisense.example.com/api/state
```

`GET /healthz` stays public for container health checks; it only returns `{"status": "ok"}`.

### Authentik

1. *Applications → Providers → Create → OAuth2/OpenID Provider*: client type
   *Confidential*, redirect URI `https://wifisense.example.com/auth/callback`
   (strict), signing key: any certificate (RS256). Note the client ID and secret.
2. *Applications → Create*: slug `wifisense`, using that provider. The issuer is
   `https://auth.example.com/application/o/wifisense/`.
3. Create groups `wifisense-admins` and `wifisense-viewers` and add users. The
   default `profile` scope mapping already puts `groups` in the token.
4. Optionally bind the groups to the application so other users cannot log in at all.

### Keycloak

1. In your realm: *Clients → Create client*, type *OpenID Connect*, client ID
   `wifisense`, *Client authentication* on, *Standard flow* only.
2. *Valid redirect URIs* `https://wifisense.example.com/auth/callback`, *Valid post
   logout redirect URIs* `https://wifisense.example.com/auth/logged-out`, *Web
   origins* `https://wifisense.example.com`. Under *Advanced*, set *PKCE method* `S256`.
3. Copy the secret from *Credentials*. The issuer is `https://keycloak.example.com/realms/<realm>`.
4. Groups: *Client scopes → Create* `groups` with a *Group Membership* mapper
   (token claim name `groups`, *Full group path* off, add to ID token and userinfo),
   and add it to the client as a default scope. Create `wifisense-admins` /
   `wifisense-viewers` groups.

### Reverse proxy

Terminate HTTPS at the proxy, set `public_base_url` to the public URL and
`trust_proxy: true`, and make sure only the proxy can reach port 8080 (with
`trust_proxy` the server believes `X-Forwarded-*`). The proxy must pass
WebSocket upgrades for `/ws`. Caddy:

```caddy
wifisense.example.com {
    reverse_proxy 192.168.1.10:8080   # WebSockets and X-Forwarded-* work out of the box
}
```

nginx:

```nginx
location / {
    proxy_pass http://192.168.1.10:8080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
}
```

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

### Record and replay CSI

Run a standalone capture with the server's configuration and data directory to
use its saved layout. Stop the running server first if both use the same UDP
port. Replay uses the recorded layout and its own temporary data directory.

```bash
wifisense -c config/config.yaml record --out session.csi.gz --duration 600
wifisense replay session.csi.gz --speed 10
```

`--speed 0` runs without waiting between samples. Simulated sessions include
ground truth so replay can report presence, count, location and posture
accuracy. Recordings include only configured links within a room and apply its
privacy exclusions. They still contain the layout, node addresses, and
measurements that can reveal activity. Get consent before recording and sharing
sessions involving other people.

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
- **Sleep monitoring** per zone marked `bed: true`:
  - *in bed*, which turns on after 20 s lying or sitting in the zone, and stays on while a still sleeper only shows up as breathing;
  - *restlessness* (0–100);
  - *breathing rate*;
  - *times out of bed* (resets at 18:00).

  For comfort and automations (e.g. night lights), **not a medical device**.
- **Adult / child / pet** per tracked person (`body_class`). The body's height decides:
  - adults reach links at ≥ 1.35 m while walking;
  - children (~1.0–1.4 m) reach the middle band but barely the high band;
  - pets (0.25–0.6 m) only ever the lowest band.

  Adult vs. child is decided while the person moves (a standing child looks like a sitting adult), and a track that once looked human never becomes a pet. Pets are shown on the map but **don't count as people** for presence. HA gets *Adults*, *Children* and *Pets* per room.

  In simulation (`evaluate_kinds`):
  - adults 100 %, children 95 %, pets 100 % correct once decided (15–46 % stay *unknown* for a while);
  - a pet alone still makes a room look occupied about 17 % of the time;
  - cat vs. dog is not distinguished.

  Real-world accuracy is unverified. Nodes at three heights help children.
- Real homes differ from simulation. Please share results from the test plan.

## Two nodes per room

Two nodes give a room one measurement line. Tomography can't locate people on a
single line, or tell two people on it apart. A two-node room (or a floor in floor
mode with two nodes) therefore also gets an **occupancy estimate**:

- the room's overall disturbance (mean and max link score, motion level) is
  checked every 2 s against a reference table (`occupancy_model.json`);
- the last minute of evidence decides: `empty`, `one` or `several` (two or more);
- `several` raises the people count to at least 2, and `one`/`several` counts as presence
  evidence.

The state has `occupancy: {class, confidence, probabilities}` per room; the room card
shows it as an estimate. Three or more people are not told apart from two. The trade-off: a few more
false "2+" calls for one person, in exchange for seeing that two people are there at all.

| 2 nodes + router, unseen simulator runs | without estimate | with estimate |
|---|---|---|
| presence correct | 84 % | 85 % |
| count correct, empty | 97 % | 91 % |
| count correct, 1 person | 81 % | 73 % |
| count correct, 2+ people (as "at least 2") | 0 % | 62 % |
| class correct (empty / one / several) | – | 91 % / 78 % / 81 % |

**Teach your own room**: in the room card, *Teach this room* records 2 minutes of the
room's numbers labelled *Empty*, *1 person* or *2+ people* (stored locally in
`occupancy_samples.json`). Recordings from your room count four times as much as
simulator rows, so a few of each adapt the estimate to your home.

Simulation only; real homes will differ. Regenerate or extend the table with
`python -m wifisense.occupancy_train`, and score it with `--evaluate`. Positions,
posture and an exact count need 3 or more nodes.

## Fewer nodes: floor mode

Instead of 3–4 nodes per room you can sense a **whole floor** with a few nodes.
Give the floor nodes in floor coordinates (`floors[].nodes`, or `PUT
/api/floors/{id}/layout`) and leave the rooms without nodes of their own.
- The floor is sensed as one area.
- People are assigned to the room whose shape contains them.
- When the floor is clearly occupied but nobody can be located, the room(s) with the most disturbed link length get presence.

Rooms with their own nodes keep per-room sensing, so you can mix both: floor mode for hallways and bedrooms, per-room nodes for the living room.

| demo house: 3 rooms on 2 floors | nodes | presence per room correct | median position error |
|---|---|---|---|
| per room (6 per room) | 18 | 94 % | 0.56 m |
| floor mode (4 per floor, at the corners) | 8 | 75 % | 0.48 m |

Four corner nodes cover a single room or a small floor well. On a large floor (> ~40 m²) links along the outer walls miss people in the middle. Add 1–2 nodes on interior walls, so links cross every room, and keep mixing low and high nodes.

## Hardware requirements (server)

The server is light. Measure your own setup with `python -m wifisense.bench`.

Example: 3 rooms × 4 nodes at 20 Hz with 3 people, on a desktop x86 core:

| node firmware | `performance` | packets/s | CPU of one core | memory |
|---|---|---|---|---|
| raw CSI (`WS_SEND_RAW`) | normal | 720 | 4.2 % | ~95 MB |
| feature packets (default) | normal | 72 | 1.5 % | ~90 MB |
| feature packets | `low` | 72 | 0.9 % | ~75 MB |

These figures are for the detection engine alone. The running server adds the web UI and MQTT, roughly another 30–40 MB of memory.

A Raspberry Pi Zero 2 W / Pi 3 core is roughly 7× slower, which puts the defaults at ~10 % of one core there. `performance: low` uses fewer state updates (2/s), checks breathing every 3 s, and uses a coarser grid (0.3 m). It keeps presence, count, position and breathing accuracy; posture drops a few points (62 → 56 % in simulation).

## Using a Linux WiFi adapter

A spare adapter that supports monitor mode can act as an extra receiver
(`sources.monitor` in the config). It uses RSSI only, because standard drivers
don't expose CSI. It needs `network_mode: host` and `cap_add: [NET_ADMIN,
NET_RAW]`. It only listens to your own nodes.

## Optional: mmWave radar

A cheap mmWave radar in a room adds three things on top of WiFi:

1. **Presence evidence.** "The radar sees someone" keeps the room present,
   e.g. someone sitting very still. It never creates people on the map, and it
   never overrides privacy: when the radar reports a distance, its target is
   placed in the room and ignored if that spot is in a shared-wall strip, a
   private zone, or outside the room.
2. **Heart rate and breathing rate** from a 60 GHz vital-signs radar. Heart
   rate comes **from the radar, not WiFi**: rooms without such a radar have no
   heart rate at all. **Not a medical device**: don't use it for health or
   safety decisions.
3. **Teacher mode** (opt-in): the radar labels WiFi training data. See below.

### Supported modules

| Module | Gives | Use for |
|---|---|---|
| HLK-LD2410 (B/C) | presence, distance (one target, no angle) | presence |
| HLK-LD2450 | up to 3 targets with x/y, distance, angle, target count | presence, position, teacher |
| Seeed MR60BHA2 (60 GHz) | presence, heart rate, breathing rate, distance | vitals |

Others work too if ESPHome exposes a presence binary sensor and optionally
numeric distance/angle/heart-rate/breathing sensors.

### Getting the radar's state onto MQTT

The radar runs on its own ESP with ESPHome. The server only *listens* to MQTT
state topics, on the broker from the `mqtt:` section. Pick one:

**A. Home Assistant `mqtt_statestream`** (radar added to HA via the normal
ESPHome integration). Add to HA's `configuration.yaml`:

```yaml
mqtt_statestream:
  base_topic: homeassistant
  include:
    entities:
      - binary_sensor.radar_kamer_presence
      - sensor.radar_kamer_target_1_distance
      - sensor.radar_kamer_target_1_angle
      - sensor.radar_kamer_presence_target_count
```

The state of `sensor.x` is then published on `homeassistant/sensor/x/state`.
In the radar config you just give the entity ids (and `statestream_prefix`
if your `base_topic` differs).

**B. ESPHome's own MQTT client** (no HA in between). Add `mqtt:` to the
ESPHome YAML; each entity publishes on `<node name>/<domain>/<object id>/state`.
Give that topic per entity with `state_topic`.

### ESPHome examples

LD2450 (presence, position, teacher):

```yaml
esphome:
  name: radar-kamer
uart:
  id: ld2450_uart
  tx_pin: GPIO17
  rx_pin: GPIO16
  baud_rate: 256000
ld2450:
  id: ld2450_radar
  uart_id: ld2450_uart
binary_sensor:
  - platform: ld2450
    has_target:
      name: Presence
sensor:
  - platform: ld2450
    target_count:
      name: Presence target count
    target_1:
      distance:
        name: Target 1 distance   # mm
      angle:
        name: Target 1 angle      # degrees
# Option B only:
# mqtt:
#   broker: 192.168.1.10
```

LD2410 (presence only, distance without angle):

```yaml
ld2410:
binary_sensor:
  - platform: ld2410
    has_target:
      name: Presence
sensor:
  - platform: ld2410
    detection_distance:
      name: Detection distance    # cm
```

MR60BHA2 (vitals; e.g. the Seeed XIAO ESP32C6 kit):

```yaml
seeed_mr60bha2:
binary_sensor:
  - platform: seeed_mr60bha2
    has_target:
      name: Person
sensor:
  - platform: seeed_mr60bha2
    heart_rate:
      name: Heart rate
    breath_rate:
      name: Breathing rate
    distance:
      name: Distance              # cm
```

### Server config

```yaml
rooms:
  - name: Kamer
    width: 5
    depth: 4
    radar:
      presence_entity: binary_sensor.radar_kamer_presence          # option A
      distance_entity:                                             # option B: explicit topic
        state_topic: radar-kamer/sensor/target_1_distance/state
      angle_entity: sensor.radar_kamer_target_1_angle
      target_count_entity: sensor.radar_kamer_presence_target_count
      # heart_rate_entity: sensor.vitals_kamer_heart_rate
      # breathing_entity: sensor.vitals_kamer_breathing_rate
      # posture_entity: sensor.radar_kamer_posture   # only if something reports walking/standing/sitting/lying
      distance_unit: mm            # m | cm (default, LD2410/MR60BHA2) | mm (LD2450)
      position: {x: 2.5, y: 0.0, z: 1.2, heading: 90}
      teacher: false
```

- `position` is the radar's mounting point in room-local meters. `heading` is
  the direction it faces: 0° = +x (right on the plan), 90° = +y (down on the
  plan). A target's `angle` is added to the heading; if targets show up
  mirrored, your module counts angles the other way: flip the sign with an HA
  template sensor.
- Without an `angle_entity` (LD2410), the privacy check places the target on
  the radar's centre line at the reported distance. Aim such radars away from
  shared walls and limit their range with the module's own distance gates.
  Without a `distance_entity` the radar's presence is used as is.
- HA gets a *Heart rate (radar)* and *Breathing rate (radar)* sensor per room
  that has those entities. The room state carries `heart_rate_bpm` with
  `heart_rate_source: "radar"`. Vitals older than `vitals_timeout_s` (120 s),
  or while the radar reports nobody, are hidden.

### Teacher mode

With `teacher: true` the radar labels WiFi training data, at most once every
`teacher_interval_s` (5 s). A sample is taken only when the radar reports
presence, exactly one target (if it has a target count), a distance **and**
an angle, at a non-excluded spot, and WiFi tracks exactly one person within
`teacher_match_m` (1.5 m) of it.

- **Position**: every sample stores the WiFi position, the radar position and
  the WiFi posture features in `data_dir/radar_samples.json`. The room state
  shows the sample count and the median WiFi-vs-radar position error.
- **Posture**: LD2410/LD2450 cannot tell standing from sitting or lying, so we
  don't guess. A sample gets a posture label only when `posture_entity`
  reports one, or as *walking* when the radar target itself moves faster than
  0.35 m/s. Labelled samples go into the same kNN training as manual
  recordings (`posture_samples.json`; *Clear training* removes them).

## Contributing

Start with the [contribution guide](CONTRIBUTING.md) and follow the
[development policy](docs/DEVELOPMENT.md),
[privacy and ethics policy](docs/PRIVACY_AND_ETHICS.md) and
[code of conduct](CODE_OF_CONDUCT.md). See the [security policy](SECURITY.md)
for private vulnerability reporting and [AGENTS.md](AGENTS.md) for coding agents.

## License

[MIT](LICENSE)
