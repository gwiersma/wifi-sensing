# wifi-sensing

> 🇬🇧 English: [README.md](README.md)

> [!WARNING]
> **Work in progress: nog niet getest in een echt huis.** Alles is ontwikkeld en gemeten met de ingebouwde **simulator**. De firmware bouwt en de tests van de server slagen, maar er is nog geen echte installatie met ESP32's gevalideerd. Nauwkeurigheidscijfers in deze README zijn simulatieresultaten.
>
> Gebruik het niet voor veiligheid, gezondheid of beveiliging. Veldtestverslagen via [docs/TESTPLAN.md](docs/TESTPLAN.md) zijn zeer welkom.

Camera-vrije aanwezigheidsdetectie voor Home Assistant met WiFi **Channel State
Information (CSI)** van goedkope ESP32-borden. Het detecteert **personen per ruimte**, hun **positie** en een geschatte **houding** (lopen / staan / zitten /
liggen), in **meerdere ruimtes en op meerdere verdiepingen**.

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

**Status:** work in progress. Het werkt in simulatie en is klaar voor de eerste veldtests, maar is nog niet getest in echte huizen. In simulatie is aanwezigheid betrouwbaar; tellen, houding en volwassene/kind/huisdier zijn schattingen. Zie [eerlijke verwachtingen](#eerlijke-verwachtingen) en het [testplan voor de echte wereld](docs/TESTPLAN.md).

## Hoe het werkt

1. **Elke node** maakt verbinding met je WiFi en zendt ongeveer 20×/s een klein
   ESP-NOW-frame uit (OFDM 6 Mbps). Alle andere nodes meten hiervan de CSI: de
   amplitude van elke subcarrier. *N* nodes in een ruimte geven *N·(N−1)* links.
2. **De server** berekent hoeveel elke link afwijkt van de baseline van de lege
   ruimte. Snelle fluctuaties betekenen beweging; een verschoven amplitudeprofiel
   of dalende RSSI betekent dat er iemand is, ook als die stilzit.
3. **Radio-tomografie** reconstrueert uit alle linkscores een warmtekaart van elke
   ruimte. Een iteratieve stap scheidt meerdere personen, waarna een tracker ze
   in de tijd volgt.
4. **Houding** komt van nodes op verschillende hoogtes (laag ≈ 0,5 m, hoog ≈
   1.7 m):
   - staan verstoort lage en hoge links;
   - zitten verstoort vooral lage links;
   - liggen verstoort bijna alleen lage links.

   Beweging en snelheid voegen *lopen* toe. Neem in de webinterface enkele
   voorbeelden op om een classifier per huis te trainen.
5. **Home Assistant** gets everything via MQTT discovery:
   - één apparaat per ruimte, toegewezen aan de bijbehorende area;
   - totalen per verdieping en voor het huis.

## Hardware

| | |
|---|---|
| Nodes | ESP32, ESP32-S3, ESP32-C3 or ESP32-C6. S3/C6 with an external antenna work best. **Not** ESP8266 boards (Wemos D1, NodeMCU): they have no CSI. Pin-compatible alternatives: *D1 mini ESP32*, *Lolin S3/C3 mini*. |
| Per ruimte | At least 3, ideally 4: two low (~0.5 m, at the outlet) and two high (~1.7 m). Spread the **low** nodes around the ruimte (opposite walls): persoonen lying down are only seen by low links. No separate middle node needed: the diagonal links between low and high nodes cover middle heights. A third height (~1.2 m) only helps for adult/child estimation. |
| Host | Anything that runs a container: Raspberry Pi 4/5, NUC, NAS, HA host. |

## Snel starten

### 1. Probeer het zonder hardware

```bash
git clone https://github.com/gwiersma/wifi-sensing && cd wifi-sensing
WIFISENSE_SIMULATOR=true docker compose up -d --build
```

Open `http://<host>:8080`. Na ongeveer 40 seconden verschijnt een gesimuleerd
huis met drie persoonen. De groene gestippelde cirkels zijn de gesimuleerde waarheid.

### 2. Flash de nodes

#### Vanuit het webdashboard

Open **Install ESP32 firmware** in the dashboard’s **Nodes** card. Use desktop
Chrome or Edge on HTTPS, or open `http://localhost:8080/flash` when the server
runs on the same computer as the browser. An HTTP address on your LAN cannot
access the browser’s USB serial interface.

1. Plug an ESP32, ESP32-S3, ESP32-C3 or ESP32-C6 into the computer with a USB data cable.
2. Enter the Wi-Fi network and the WiFi Sensing server’s IPv4 address or hostname.
   The default UDP port is 5566. For a mesh, enter the access point’s BSSID under
   **Advanced options** so the nodes in the ruimte use the same radio channel.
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

#### Vanaf de opdrachtregel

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

**Mesh WiFi or one AP per verdieping:** ESP-NOW only works between nodes on the
**same channel**. Lock all nodes of a ruimte to the same AP with *Lock to access
point (BSSID)*. Send to the server's IP rather than broadcast.

#### Nodes via het netwerk bijwerken

Netwerkupdates vereisen borden met minimaal 4 MB flash. Flash each node once
via USB with the new partition table. In the USB installer's **Advanced
options**, enter the server's HTTP(S) origin as seen by the ESP32 and the
OTA node token. Place the node in a ruimte in the dashboard so the server accepts
its version and progress reports.

Schakel OTA in de serverconfiguratie in and set two different random secrets
of 32–64 URL-safe characters. De server also reads these tokens from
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
nodes. De pagina toont the current firmware version and update progress.
Uploaded images and queued jobs are held in memory until the server restarts.

Houd de OTA-eindpunten en nodes op een vertrouwd lokaal netwerk. Prefer HTTPS
with a certificate trusted by the ESP-IDF certificate bundle. For HTTPS the
node uses NTP to set its clock after power loss. Plain HTTP exposes the node
token and update traffic to devices that can inspect or alter the connection.
Give only the node token to devices and keep the administrator token for the
web UI. ESP-IDF signed application verification can be enabled for deployments
that require an additional image authenticity check. The bootloader retains
the previous image, and firmware confirms the new slot after Wi-Fi and sensing
initialize. If Wi-Fi never connects, the firmware requests rollback.

### 3. Start de server

```bash
cp config/config.example.yaml config/config.yaml   # MQTT, language; rooms can also be drawn in the UI
docker compose up -d --build
```

The web UI has no login by default; see [Authenticatie (OIDC)](#authentication-oidc)
before making it reachable beyond your LAN.

Then, in the web UI:
1. **Teken je plattegrond:**
   - verdiepings;
   - ruimtes as one or more boxes in meters (an L-shaped ruimte = two boxes);
   - zones.
2. **Plaats de nodes** at their measured positions and heights.
3. **Kalibreer** each ruimte while it is empty (30 s).
4. Optionally **train postures**: one persoon, a few 15 s recordings per posture.

### 4. Home Assistant

1. Enable MQTT in `config.yaml`, or set `MQTT_HOST`, `MQTT_USERNAME` and `MQTT_PASSWORD` in compose.
2. Set `language: en | nl` for entity names.

Apparaten verschijnen onder *Settings → Devices & services → MQTT*:

| Device | Entities |
|---|---|
| **WiFi Sensing** (house) | Someone home · People total · persoonen per posture · per verdieping *bezet* and *persoonen* · *Kalibreer all ruimtes* button |
| **WiFi Sensing ‹ruimte›** (area = ruimte) | Aanwezigheid · Beweging · Aantal personen · Houdings (attribute `persoons` with position and posture) · persoonen per posture · per zone *bezet* and *persoonen* · *Kalibreer empty ruimte* button |

De ruimte-apparaten tonen ook diagnostiek for their placed nodes. Packet rate
sums the active links involving each node, and RSSI is the median of the most
recent readings on those links. A shared node appears on its first configured
ruimte device. The house device lists offline node IDs in the **Nodes offline**
sensor's attributes.

### Automatisch opnieuw kalibreren wanneer iedereen weg is

Publish `on` to `wifisense/cmd/away` when everyone leaves and `off` when someone
returns. Substitute your configured MQTT base topic if it differs. De server
waits for every ruimte to report no presence with live sensing data for
`calibration.auto_after_s` seconds (default 600) and starts a 30-second
calibration at most once per `calibration.auto_interval_h` hours (default 24).
It discards the new samples if presence returns or a ruimte loses coverage.
Each ruimte device reports its last successful calibration time.

Zonder away-signaal kalibreert elke ruimte zichzelf ook: na
`calibration.room_auto_after_s` seconden (standaard 1800) zonder aanwezigheid,
gevolgde persoon, ademhaling of beweging op een van de links neemt de ruimte de
laatste ~30 s rustige metingen als nieuwe basislijn, hooguit eens per
`calibration.room_auto_interval_h` uur (standaard 6). Het meten stopt hiervoor
niet. Zet `room_auto_after_s: 0` om dit uit te zetten.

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

### Home Assistant-blueprints

Ready-made automations in [`homeassistant/blueprints/`](homeassistant/blueprints/).
Each entity input only lists WiFi Sensing entities (MQTT devices from
manufacturer `wifisense`). Requires Home Assistant 2024.10 or newer.

| Blueprint | Wat het doet | |
|---|---|---|
| **Room lights** | Turns lights on when a ruimte's *Aanwezigheid* turns on and off after the ruimte has been empty for the off delay (default 120 s). | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Froom_lights.yaml) |
| **Zone scene** | Activates a scene when a zone's *bezet* (or a bed's *in bed*) sensor turns on, and optionally another scene once it has been empty for a while. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Fzone_scene.yaml) |
| **Away mode and recalibration** | Follows a persoon group, `zone.home` or alarm panel: runs your away and return actions and publishes `on`/`off` to `<base>/cmd/away`, so the server recalibrates the empty ruimtes. Set the topic if your `base_topic` is not `wifisense`. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Faway_calibration.yaml) |
| **Mogelijke val notification** | Sends an actionable notification to a phone with the Companion app when a ruimte's *Mogelijke val* turns on. *OK, reset* presses the ruimte's *Reset fall alarm* button; *Send help*, or no answer within the timeout (default 5 min), runs your escalation actions. Needs `detection.fall_detection: true`. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Ffall_notification.yaml) |
| **Melding node offline** | Runs your notification action when a selected node stays offline for five minutes by default. Choose a different delay if needed. A node that comes back online before the delay expires cancels the alert. | [Import blueprint](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fraw.githubusercontent.com%2Fgwiersma%2Fwifi-sensing%2Fmain%2Fhomeassistant%2Fblueprints%2Fnode_offline_alert.yaml) |

## Kubernetes (Helm)

Installeer vanuit de hoofdmap van de repository met Helm 3 op een
Kubernetes-cluster zoals k3s.

```bash
helm upgrade --install wifisense ./charts/wifisense \
  --namespace wifisense --create-namespace
```

ESP32-nodes die UDP-broadcasts op poort 5566 sturen, hebben
`hostNetwork: true` nodig. Dit is de standaardinstelling. De Kubernetes-node
waarop de pod draait, moet op hetzelfde LAN zitten als de ESP32-nodes. Open
`http://<pod-node-ip>:8080` voor het dashboard. Stel voor unicast
`hostNetwork: false` en `service.type: LoadBalancer` of `NodePort` in. Laat de
ESP32-nodes sturen naar het LoadBalancer-IP op UDP-poort 5566 of naar een
node-IP op de UDP-NodePort van de Service. De Service biedt ook HTTP via
TCP-poort 8080 of de HTTP-NodePort.

Gebruik `-f values.yaml` met je eigen instellingen. Zet de serverinstellingen
onder `config`, of verwijs met `existingConfigMap` naar een ConfigMap met de
sleutel `config.yaml`. Stel `persistence.size` in voor het volume `/data`, of
gebruik `persistence.existingClaim` om een bestaande PVC te gebruiken. Bewaar
MQTT-inloggegevens, OIDC- en sessiegeheimen en API- en OTA-tokens in `secrets`
of een `existingSecret`. De sleutels in de Secret zijn namen van
omgevingsvariabelen. Gebruik `WIFISENSE_API_TOKENS` voor een JSON-lijst van
API-tokenobjecten met `name`, `token` en `role`. Plaats bestaande resources in
de namespace van de release en herstart de Deployment na een wijziging aan
een bestaande ConfigMap of Secret. Alle instellingen en Secret-sleutels
staan in de [chartwaarden](charts/wifisense/values.yaml).

Stel voor Ingress `ingress.enabled`, `ingress.className` (bijvoorbeeld
`nginx` of `traefik`) en `ingress.host` in. Het pad `/` stuurt het dashboard
en de WebSocket op `/ws` door. Stel opties voor je controller in via
`ingress.annotations` en configureer TLS via `ingress.tls`. Stel voor OIDC
achter Ingress `auth.public_base_url` in op de publieke URL en zet
`auth.trust_proxy: true` in de serverconfiguratie.

Zet voor een Linux-wifi-adapter in monitormodus `monitor.enabled` aan, laat
`hostNetwork: true` staan en gebruik `nodeSelector` om de pod op de node met
de adapter te plaatsen. Stel de interface in via
`config.sources.monitor.interface`. In deze modus draait de pod als root met
`NET_ADMIN` en `NET_RAW`.


### Beveiligingsinstellingen

De standaardinstellingen van de chart volgen het Kubernetes-*restricted*-profiel voor zover de app dat toelaat:
- de pod draait non-root (uid/gid 10001) met `seccompProfile: RuntimeDefault` en zonder serviceaccount-token;
- `allowPrivilegeEscalation: false`, `privileged: false` en **`readOnlyRootFilesystem: true`**, waarbij alleen `/data` (PVC) en een kleine `/tmp` schrijfbaar zijn;
- **`capabilities.drop: [ALL]`**.

Alles is aan te passen via `podSecurityContext` en `securityContext` in `values.yaml`.

Er is **één uitzondering**: `monitor.enabled: true` voegt `NET_ADMIN` en `NET_RAW` toe en draait als root, omdat een WiFi-adapter in monitor mode een raw socket nodig heeft. Laat dit uit als je die bron niet gebruikt.

`networkPolicy.enabled` beperkt:
- HTTP tot `httpFrom`;
- UDP 5566 tot `csiFrom`;
- uitgaand verkeer, optioneel, tot DNS plus je eigen regels (MQTT, OIDC).

De meeste CNI's handhaven NetworkPolicies niet voor `hostNetwork`-pods; ze werken dus alleen met `hostNetwork: false`. `hostNetwork`/`hostPort` voldoen niet aan de *baseline*-Pod-Security-Standard. Gebruik met de standaardinstelling een namespace met het label `pod-security.kubernetes.io/enforce=privileged`, of `hostNetwork: false` met een LoadBalancer/NodePort-Service; dat werkt onder *restricted*.

## Authenticatie (OIDC)

> [!WARNING]
> Met de standaard `auth.mode: none` there is **no login**: anyone who can reach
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

Registreer deze URL’s bij de provider:

| | URL |
|---|---|
| Redirect URI | `<public_base_url>/auth/callback` |
| Post-logout redirect URI | `<public_base_url>/auth/logged-out` |

**Rollen.** *Admin* (members of `allowed_groups` or listed in `allowed_emails`)
can do everything. *Viewer* (`viewer_groups` / `viewer_emails`) sees the
dashboard, the read-only API and the WebSocket; admin controls are hidden and the
server rejects their requests. Email lists only match when the provider marks
the address as verified (`email_verified: true`); groups are the more robust
choice. A user in no list is refused, unless you set `default_role`.

| Route group | Anonymous | Viewer | Admin |
|---|---|---|---|
| `GET /healthz`, `/auth/login`, `/auth/callback`, `/auth/me`, `/auth/logged-out` | ✓ | ✓ | ✓ |
| Dashboard `/`, `/static/*`, `GET /api/*` (state, ruimtes, verdiepings, plans, activity), API docs, WebSocket `/ws` | – | ✓ | ✓ |
| Everything that changes something (`POST`/`PUT`/`DELETE /api/*`: layout, ruimtes, verdiepings, verdieping plans, calibration, training, reset fall, activity) | – | – | ✓ |
| `/flash`, `/ota`, `/api/ota/*` (admins also still need the OTA admin token) | – | – | ✓ |
| `/api/ota/node`, `/api/ota/image/*` (ESP32 nodes, OTA node token) | node token | node token | node token |

**Sessies en CSRF.** After login the browser gets a signed `HttpOnly`,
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

## Privacy: monitor je buren niet

WiFi goes through walls, so the system is built to stay inside your home.

**Ingebouwd:**
- **Own frames only.** Nodes only measure frames from your own nodes and your
  own router. Other persoonen's devices are ignored and their MACs are never
  stored.
- **Same-ruimte links only.** A link only counts when both ends are in the same
  ruimte.
- **Local only.** Everything runs locally: no cloud.

**Je configureert (per ruimte):**
- **Shared walls:** mark them and set a strip width.
- **Private zones:** extra rectangles.

  In both, nothing is ever detected, the heat map stays empty, and links that
  run mostly through them are ignored. The UI warns when a node sits on a
  shared wall.

**Plaatsing:**
- Mount nodes on interior walls.
- Lower the TX power in `menuconfig` until links barely keep ~20 Hz.
- Keep the monitor-mode source on `accept_unknown: false` (the default).

## Testen

### CSI opnemen en afspelen

Run a standalone capture with the server's configuration and data directory to
use its saved layout. Stop the running server first if both use the same UDP
port. Replay uses the recorded layout and its own temporary data directory.

```bash
wifisense -c config/config.yaml record --out session.csi.gz --duration 600
wifisense replay session.csi.gz --speed 10
```

`--speed 0` runs without waiting between samples. Simulated sessions include
ground truth so replay can report presence, count, location and posture
accuracy. Opnames bevatten only configured links within a ruimte and apply its
privacy exclusions. They still contain the layout, node addresses, and
measurements that can reveal activity. Get consent before recording and sharing
sessions involving other persoonen.

| Wat | Hoe |
|---|---|
| Unit-/integratietests | `cd server && python -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest` |
| Quality vs. simulated truth | `.venv/bin/python -m wifisense.evaluate --persoons 1 2 3` |
| Firmware build | `podman run --rm -v $PWD/firmware:/project -w /project docker.io/espressif/idf:v5.4.1 idf.py set-target esp32s3 build` |
| In je huis | Follow [docs/TESTPLAN.md](docs/TESTPLAN.md), from a 2-node bench test to a one-week soak test. |

## Eerlijke verwachtingen

Simulatieresultaten for one ruimte with 6 nodes
(`python -m wifisense.evaluate`):

| | 1 persoon | 2 persoonen | 3 persoonen |
|---|---|---|---|
| aanwezigheid correct | 94 % | 100 % | 100 % |
| aantal exact goed | 91 % | 40 % | 32 % |
| mediane positioneringsfout | 0.5 m | 0.8 m | 0.8 m |

- **Aanwezigheid en beweging** per ruimte are the strong part.
- **Tellen:** persoonen closer than ~1 m merge into one detection. Someone lying
  down (only low links) is easily missed next to someone standing.
- **Houding** is an estimate: train it per house. The skeletons in the UI are a
  *rendering* of the estimated posture, not measured joints.
- **Breathing rate** is reported only for a persoon who is still (sitting,
  lying, sleeping), from CSI amplitude in the 6–30 breaths/min band. It also
  keeps a motionless persoon "present". In simulation the error is well under
  1 breath/min, but the simulated chest motion is idealised; expect ±1–3
  breaths/min at home, and nothing at all when two persoonen share one spot (e.g.
  one bed). **Not a medical device.** Heart rate is deliberately not derived
  from WiFi: see the mmWave radar issue.
- **Mogelijke val** (per ruimte, **experimental, off by default**: set
  `detection.fall_detection: true`). In simulation it catches ~70 % of falls
  with ~2 false alarms per 30 min of very lying-heavy activity. Training
  postures per house should help. Someone goes from upright to lying on the
  verdieping within ~2.5 s (no sitting phase in between) and is still down after
  30 s. Lying down on purpose (sitting first) or inside a zone marked
  `allow_lying` (couch, bed) does not trigger it. HA gets a `binary_sensor`,
  a one-shot MQTT event (`<base>/ruimte/<id>/event`) and a reset button. This is
  an **assistive signal, not a certified fall alarm**. Check it with the test
  plan before relying on it.
- **Sleep monitoring** per zone marked `bed: true`:
  - *in bed*, which turns on after 20 s lying or sitting in the zone, and stays on while a still sleeper only shows up as breathing;
  - *restlessness* (0–100);
  - *breathing rate*;
  - *times out of bed* (resets at 18:00).

  For comfort and automations (e.g. night lights), **not a medical device**.
- **Adult / child / pet** per tracked persoon (`body_class`). The body's height decides:
  - adults reach links at ≥ 1.35 m while walking;
  - children (~1.0–1.4 m) reach the middle band but barely the high band;
  - pets (0.25–0.6 m) only ever the lowest band.

  Adult vs. child is decided while the persoon moves (a standing child looks like a sitting adult), and a track that once looked human never becomes a pet. Pets are shown on the map but **don't count as persoonen** for presence. HA gets *Adults*, *Children* and *Pets* per ruimte.

  In simulation (`evaluate_kinds`):
  - adults 100 %, children 95 %, pets 100 % correct once decided (15–46 % stay *unknown* for a while);
  - a pet alone still makes a ruimte look bezet about 17 % of the time;
  - cat vs. dog is not distinguished.

  Real-world accuracy is unverified. Nodes at three heights help children.
- Echte huizen verschillen van simulatie. Please share results from the test plan.

## Twee nodes per ruimte

Twee nodes geven een ruimte één meetlijn. Tomografie kan mensen op één lijn niet
plaatsen of twee mensen daarop uit elkaar houden. Een ruimte met twee nodes (of een
verdieping in vloermodus met twee nodes) krijgt daarom ook een **bezettingsschatting**:

- de totale verstoring van de ruimte (gemiddelde en maximale linkscore, beweging) wordt
  elke 2 s vergeleken met een referentietabel (`occupancy_model.json`);
- de laatste minuut beslist: `empty`, `one` of `several` (twee of meer);
- `several` zet het aantal personen op minstens 2, en `one`/`several` telt als bewijs
  voor aanwezigheid.

De state bevat per ruimte `occupancy: {class, confidence, probabilities}`; de
ruimtekaart toont het als schatting. Drie of meer personen zijn niet te onderscheiden van twee. De afweging: iets vaker
onterecht "2+" bij één persoon, in ruil voor überhaupt zien dat er twee mensen zijn.

| 2 nodes + router, onbekende simulatieruns | zonder schatting | met schatting |
|---|---|---|
| aanwezigheid correct | 84 % | 85 % |
| aantal correct, leeg | 97 % | 91 % |
| aantal correct, 1 persoon | 81 % | 73 % |
| aantal correct, 2+ personen (als "minstens 2") | 0 % | 62 % |
| klasse correct (leeg / één / meerdere) | – | 91 % / 78 % / 81 % |

**Leer je eigen kamer**: in de ruimtekaart neemt *Leer deze kamer* 2 minuten de
getallen van de ruimte op met het label *Leeg*, *1 persoon* of *2+ personen* (lokaal
opgeslagen in `occupancy_samples.json`). Opnames uit je eigen kamer tellen vier keer
zo zwaar als simulatierijen, dus een paar van elk passen de schatting aan je huis aan.

Alleen simulatie; echte huizen wijken af. Maak of vergroot de tabel met
`python -m wifisense.occupancy_train` en meet hem met `--evaluate`. Posities,
houding en een exact aantal vragen 3 of meer nodes.

## Minder nodes: vloermodus

In plaats van 3–4 nodes per ruimte you can sense a **whole verdieping** with a few nodes.
Give the verdieping nodes in verdieping coordinates (`verdiepings[].nodes`, or `PUT
/api/verdiepings/{id}/layout`) and leave the ruimtes without nodes of their own.
- De verdieping wordt als één gebied gemeten.
- Personen worden toegewezen aan de ruimte whose shape contains them.
- When the verdieping is clvroeg bezet but nobody can be located, the ruimte(s) with the most disturbed link length get presence.

Rooms with their own nodes keep per-ruimte sensing, so you can mix both: verdieping mode for hallways and bedruimtes, per-ruimte nodes for the living ruimte.

| demo house: 3 ruimtes on 2 verdiepings | nodes | presence per ruimte correct | mediane positioneringsfout |
|---|---|---|---|
| per ruimte (6 per ruimte) | 18 | 94 % | 0.56 m |
| verdieping mode (4 per verdieping, at the corners) | 8 | 75 % | 0.48 m |

Four corner nodes cover a single ruimte or a small verdieping well. On a large verdieping (> ~40 m²) links along the outer walls miss persoonen in the middle. Add 1–2 nodes on interior walls, so links cross every ruimte, and keep mixing low and high nodes.

## Hardwarevereisten (server)

De server is light. Measure your own setup with `python -m wifisense.bench`.

Voorbeeld: 3 ruimtes × 4 nodes at 20 Hz with 3 persoonen, on a desktop x86 core:

| node firmware | `performance` | packets/s | CPU of one core | memory |
|---|---|---|---|---|
| raw CSI (`WS_SEND_RAW`) | normal | 720 | 4.2 % | ~95 MB |
| feature packets (default) | normal | 72 | 1.5 % | ~90 MB |
| feature packets | `low` | 72 | 0.9 % | ~75 MB |

Deze cijfers gelden alleen voor de detectie-engine. The running server adds the web UI and MQTT, roughly another 30–40 MB of memory.

A Raspberry Pi Zero 2 W / Pi 3 core is roughly 7× slower, which puts the defaults at ~10 % of one core there. `performance: low` uses fewer state updates (2/s), checks breathing every 3 s, and uses a coarser grid (0.3 m). It keeps presence, count, position and breathing accuracy; posture drops a few points (62 → 56 % in simulation).

## Een Linux-WiFi-adapter gebruiken

Een reserve-adapter that supports monitor mode can act as an extra receiver
(`sources.monitor` in the config). It uses RSSI only, because standard drivers
don't expose CSI. It needs `network_mode: host` and `cap_add: [NET_ADMIN,
NET_RAW]`. It only listens to your own nodes.

## Optioneel: mmWave-radar

Een goedkope mmWave-radar in a ruimte voegt drie dingen toe bovenop WiFi:

1. **Aanwezigheid evidence.** "The radar sees someone" keeps the ruimte present,
   e.g. someone sitting very still. It never creates persoonen on the map, and it
   never overrides privacy: when the radar reports a distance, its target is
   placed in the ruimte and ignored if that spot is in a shared-wall strip, a
   private zone, or outside the ruimte.
2. **Heart rate and breathing rate** from a 60 GHz vital-signs radar. Heart
   rate comes **from the radar, not WiFi**: ruimtes without such a radar have no
   heart rate at all. **Not a medical device**: don't use it for health or
   safety decisions.
3. **Teacher mode** (opt-in): the radar labels WiFi training data. Zie below.

### Ondersteunde modules

| Module | Levert | Gebruik voor |
|---|---|---|
| HLK-LD2410 (B/C) | presence, distance (one target, no angle) | presence |
| HLK-LD2450 | up to 3 targets with x/y, distance, angle, target count | presence, position, teacher |
| Zieed MR60BHA2 (60 GHz) | presence, heart rate, breathing rate, distance | vitals |

Others work too if ESPHome exposes a presence binary sensor and optionally
numeric distance/angle/heart-rate/breathing sensors.

### De radarstatus naar MQTT krijgen

De radar draait op een eigen ESP met ESPHome. De server only *listens* to MQTT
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

### ESPHome-voorbeelden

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

MR60BHA2 (vitals; e.g. the Zieed XIAO ESP32C6 kit):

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

### Serverconfiguratie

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

- `position` is the radar's mounting point in ruimte-local meters. `heading` is
  the direction it faces: 0° = +x (right on the plan), 90° = +y (down on the
  plan). A target's `angle` is added to the heading; if targets show up
  mirrored, your module counts angles the other way: flip the sign with an HA
  template sensor.
- Without an `angle_entity` (LD2410), the privacy check places the target on
  the radar's centre line at the reported distance. Aim such radars away from
  shared walls and limit their range with the module's own distance gates.
  Without a `distance_entity` the radar's presence is used as is.
- HA gets a *Heart rate (radar)* and *Breathing rate (radar)* sensor per ruimte
  that has those entities. The ruimte state carries `heart_rate_bpm` with
  `heart_rate_source: "radar"`. Vitals older than `vitals_timeout_s` (120 s),
  or while the radar reports nobody, are hidden.

### Teacher mode

With `teacher: true` the radar labels WiFi training data, at most once every
`teacher_interval_s` (5 s). A sample is taken only when the radar reports
presence, exactly one target (if it has a target count), a distance **and**
an angle, at a non-excluded spot, and WiFi tracks exactly one persoon within
`teacher_match_m` (1.5 m) of it.

- **Position**: every sample stores the WiFi position, the radar position and
  the WiFi posture features in `data_dir/radar_samples.json`. The ruimte state
  shows the sample count and the median WiFi-vs-radar position error.
- **Houding**: LD2410/LD2450 cannot tell standing from sitting or lying, so we
  don't guess. A sample gets a posture label only when `posture_entity`
  reports one, or as *walking* when the radar target itself moves faster than
  0.35 m/s. Labelled samples go into the same kNN training as manual
  recordings (`posture_samples.json`; *Clear training* removes them).

## Bijdragen

Begin met de [bijdragegids](CONTRIBUTING.md) en volg het
[ontwikkelbeleid](docs/DEVELOPMENT.md), het
[privacy- en ethiekbeleid](docs/PRIVACY_AND_ETHICS.md) en de
[gedragscode](CODE_OF_CONDUCT.md). In het [beveiligingsbeleid](SECURITY.md)
staat hoe je kwetsbaarheden vertrouwelijk meldt. Voor programmeeragenten zijn
er instructies in [AGENTS.md](AGENTS.md).

## Licentie

[MIT](LICENSE)
