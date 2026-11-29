# WiFi Sensing → Home Assistant

> 🇬🇧 English: [README.md](README.md) · Testplan (EN): [docs/TESTPLAN.md](docs/TESTPLAN.md)

Aanwezigheidsdetectie met WiFi (Channel State Information) voor Home Assistant:
**meerdere personen per ruimte**, hun **positie** en **houding** (lopend / staand /
zittend / liggend), voor **meerdere ruimtes op meerdere verdiepingen**.

```
 ESP32 nodes (per ruimte)            container "wifisense"                  Home Assistant
┌──────────────────────┐  UDP   ┌───────────────────────────────┐  MQTT  ┌────────────────────┐
│ ESP-NOW sensing frames│──────▶│ CSI per link → baseline/score  │──────▶│ per ruimte: device  │
│ CSI van elkaars frames│ 5566  │ radio tomografie per ruimte    │       │  + area, personen,  │
└──────────────────────┘        │ tracker + houding (heur./kNN)  │       │  houding, zones     │
 Linux WiFi-adapter (optioneel)  │ web UI :8080                   │       │ per verdieping/huis │
 in monitor mode ──── RSSI ────▶│                                │       └────────────────────┘
                                 └───────────────────────────────┘
```

## Hoe het werkt

1. **Elke ESP32 node** verbindt met je WiFi en zendt ~20× per seconde een klein
   ESP-NOW broadcast-frame (OFDM 6 Mbps). Alle andere nodes meten daarop de CSI:
   de amplitude per subcarrier. Met *N* nodes in een ruimte heb je *N·(N−1)*
   links. Optioneel pingt de node de router, wat een extra link AP → node oplevert.
2. **De container** berekent per link hoe sterk het kanaal afwijkt van de
   lege-ruimte baseline. Snelle fluctuaties duiden op beweging; een verschoven
   amplitudeprofiel of RSSI-demping duidt op een (stilzittend) persoon.
3. **Radio tomografie** per ruimte: elke link is gevoelig in een smalle ellips
   rond de lijn tussen zender en ontvanger. Uit alle linkscores wordt een
   warmtekaart van de ruimte gereconstrueerd. Pieken daarin zijn **personen**,
   die een tracker over de tijd volgt.
4. **Houding**: de nodes hangen op verschillende hoogtes (laag ≈ 0,5 m,
   hoog ≈ 1,7 m).
   * Een staand persoon verstoort lage en hoge links.
   * Een zittend persoon verstoort vooral lage links.
   * Een liggend persoon verstoort bijna alleen lage links.

   Samen met beweging en snelheid geeft dat een eerste schatting. Met eigen
   voorbeeldopnames (webinterface) train je een kNN-model dat de schatting
   vervangt.
5. **Home Assistant** krijgt alles via MQTT auto-discovery:
   * per ruimte een apparaat (in de juiste area);
   * per verdieping aanwezigheid en aantal personen;
   * totalen voor het hele huis.

## Hardware

| Onderdeel | Advies |
|---|---|
| Nodes | ESP32, ESP32-S3, ESP32-C3 of ESP32-C6 (getest: compileert voor alle vier met ESP-IDF 5.4). S3/C6 met externe antenne werkt het best. |
| **Niet** | ESP8266-boards zoals de **Wemos D1 / D1 mini** en NodeMCU: de ESP8266 heeft geen CSI. Wel bruikbaar: de pin-compatibele *D1 mini ESP32*, *Lolin S3 mini* of *Lolin C3 mini*. |
| Aantal | Minimaal 3, liever 4–6 per ruimte. Mix lage en hoge nodes voor de houdingsschatting. |
| Voeding | USB-lader; plaats nodes vast (verschuiven = opnieuw kalibreren). |
| Optioneel | Linux-host met WiFi-adapter die monitor mode ondersteunt (bijv. RT3070/RT5370, MT7612U) als extra ontvanger. |

**Plaatsing per ruimte:** zet nodes langs de wanden, rondom het gebied dat je
wil meten, om-en-om laag (stopcontacthoogte) en hoog (kast/plank). Hoe meer
links het gebied kruisen, hoe beter personen te scheiden zijn. Een node op een
gedeelde muur mag in de config bij twee ruimtes staan.

## 1. Firmware flashen

Vereist [ESP-IDF 5.4](https://docs.espressif.com/projects/esp-idf/) (of de
container `espressif/idf:v5.4.1`).

```bash
cd firmware
idf.py set-target esp32s3        # of esp32 / esp32c3 / esp32c6
idf.py menuconfig                # → "WiFi Sensing node": SSID, wachtwoord, server
idf.py -p /dev/ttyUSB0 flash monitor
```

Of zonder lokale installatie:

```bash
podman run --rm -it -v $PWD/firmware:/project -w /project --device /dev/ttyUSB0 \
  docker.io/espressif/idf:v5.4.1 idf.py set-target esp32s3 menuconfig flash
```

Instellingen in `menuconfig` → *WiFi Sensing node*:

| Optie | Uitleg |
|---|---|
| SSID / wachtwoord | je WiFi-netwerk |
| Vast access point (BSSID) | **belangrijk bij mesh / meerdere verdiepingen**, zie hieronder |
| Server host/IP | IP van de container-host. Laat je `255.255.255.255` staan, dan gaat het als broadcast (zero-config). |
| ESP-NOW zend-rate | standaard 20 Hz |
| Ping de router | extra AP → node link; handig bij weinig nodes |

De seriële monitor toont het **MAC-adres** van de node. Dat heb je nodig voor
de config. Nieuwe nodes verschijnen ook vanzelf in de webinterface onder
"Onbekende nodes".

### Meerdere accesspoints of mesh-wifi

**Verbind alle nodes die dezelfde ruimte meten met hetzelfde
2,4GHz-accesspoint.** Een mesh zendt vaak één netwerknaam (SSID) uit via
meerdere accesspoints. ESP-NOW gebruikt het kanaal waarop de node is verbonden.
Daardoor kunnen twee nodes met dezelfde netwerknaam allebei de server
bereiken terwijl ze elkaar niet kunnen meten.

1. Zoek in de router of meshcontroller de **2,4GHz-BSSID** op. Dat is het
   MAC-adres van de radio van het accesspoint.
2. Vul in de USB-installer bij **Geavanceerde opties → Vast access point
   (BSSID)** op elke node voor die ruimte hetzelfde adres in. Gebruik het
   IPv4-adres van de server en UDP-poort `5566`, tenzij je de poort hebt
   gewijzigd. Broadcastverkeer komt soms niet door het meshnetwerk.
3. Controleer vóór het kalibreren of **Links** in het dashboard actieve
   metingen tussen twee ESP32-nodes toont. Een link van een accesspoint naar
   een node bevestigt alleen dat de server metingen van die node ontvangt.

Ruimtes op verschillende verdiepingen kunnen verschillende accesspoints
gebruiken als elke ruimte met een eigen groep nodes wordt gemeten.

### Meten met twee ESP32-nodes

Zet de nodes uit elkaar. Staat het accesspoint bij de ruimte, open dan
**Indeling → Accesspoint gebruiken voor metingen**. Vul de 2,4GHz-BSSID en
de werkelijke positie en hoogte in meters in. Staat het accesspoint naast
de lijn tussen de ESP32's, dan krijg je maximaal drie verschillende
meetpaden. Laat de nodes de gateway pingen, controleer de extra links in
het dashboard en kalibreer de lege ruimte.

Twee ESP32's alleen meten verstoring langs één pad. Meerdere mensen langs
datzelfde pad tellen of mensen ver van het pad detecteren blijft
onbetrouwbaar. Een accesspoint helpt als de extra meetpaden door het gebied
lopen dat je wilt meten.

## 2. Container starten

```bash
cp config/config.example.yaml config/config.yaml   # ruimtes, verdiepingen, nodes, MQTT invullen
docker compose up -d --build                        # of: podman-compose up -d --build
```

Open daarna `http://<host>:8080`.

**Demo zonder hardware:** zet `WIFISENSE_SIMULATOR: "true"` in
`docker-compose.yml` (of `sources.simulator.enabled: true`). Je krijgt dan een
gesimuleerd huis met een woonkamer, keuken en slaapkamer op twee verdiepingen.
De echte (gesimuleerde) posities staan als stippellijn naast de detecties.

Lokaal zonder container:

```bash
cd server && python -m venv .venv && .venv/bin/pip install -e '.[test]'
WIFISENSE_SIMULATOR=1 WIFISENSE_DATA_DIR=./data .venv/bin/wifisense -c ../config/config.yaml
.venv/bin/pytest
```

### Een Linux WiFi-interface gebruiken

De container kan een WiFi-adapter van de host als extra ontvanger gebruiken. Die
vangt in monitor mode de ESP-NOW frames van de nodes op en meet de RSSI. Gewone
Linux-drivers geven geen CSI vrij, dus dit levert grovere RSSI-links op. Die
tellen gewoon mee in de tomografie en de aanwezigheidsdetectie.

```yaml
sources:
  monitor:
    enabled: true
    interface: wlan1
    channel: 6          # kanaal van het AP waar de nodes van die ruimte op zitten
    room: Woonkamer
    x: 3.0
    y: 0.0
    z: 1.2
```

Daarnaast in `docker-compose.yml`: `cap_add: [NET_ADMIN, NET_RAW]` (host
networking staat al aan). Gebruik een **aparte** adapter: in monitor mode kan
hij niet tegelijk je normale WiFi-verbinding zijn.

## 3. Koppelen aan Home Assistant

1. Zorg dat je een MQTT broker hebt (bijv. de *Mosquitto broker* add-on) en dat
   de MQTT-integratie in Home Assistant actief is.
2. Vul `mqtt:` in `config.yaml` in, of zet `MQTT_HOST`/`MQTT_USERNAME`/`MQTT_PASSWORD`
   als environment variables in compose.
3. Herstart de container. De apparaten verschijnen vanzelf onder
   *Instellingen → Apparaten & diensten → MQTT*:

| Apparaat | Entiteiten |
|---|---|
| **WiFi Sensing** (huis) | `binary_sensor` Iemand thuis · `sensor` Personen totaal · personen per houding · per verdieping *bezet* + *personen* · knop *Kalibreer alle ruimtes* |
| **WiFi Sensing ‹ruimte›** (area = ruimte) | `binary_sensor` Aanwezigheid, Beweging, per zone *bezet* · `sensor` Aantal personen, Houdingen (met attribuut `persons`: positie + houding per persoon), personen per houding, per zone · knop *Kalibreer lege ruimte* |

Voorbeeld-automatisering (licht uit als de woonkamer 5 minuten leeg is):

```yaml
automation:
  - alias: Woonkamer leeg → licht uit
    trigger:
      - platform: state
        entity_id: binary_sensor.wifisense_woonkamer_presence
        to: "off"
        for: "00:05:00"
    action:
      - service: light.turn_off
        target: { area_id: woonkamer }
```

Of een melding als iemand langer dan 2 minuten op de grond ligt buiten het bed:
gebruik `sensor.wifisense_woonkamer_posture_liggend` > 0 met `for: 00:02:00`.

## 4. Kalibreren en trainen

1. **Indeling**: zet in de webinterface (*Nodes → indeling bewerken*) elke node
   op de juiste plek en hoogte. Onbekende nodes kun je met één klik toevoegen.
   De indeling wordt opgeslagen in `/data/layout.json`.
2. **Kalibratie**: verlaat de ruimte en klik *Kalibreer deze ruimte*, of gebruik
   de knop in Home Assistant. Dit duurt 30 s. Zonder kalibratie bouwt het systeem
   zelf een baseline uit de rustigste momenten. Dat werkt, maar is minder goed
   voor stilzittende personen. Kalibreer opnieuw als je meubels verschuift.
3. **Houding trainen** (optioneel, maar sterk aanbevolen): ga met één persoon in
   de ruimte staan, zitten of liggen en klik *Opnemen*. Neem per houding een
   paar opnames op verschillende plekken. Vanaf ~10 voorbeelden over minimaal
   twee houdingen gebruikt het systeem het getrainde model in plaats van de
   heuristiek.

## Privacy: buren niet monitoren

Onder de AVG mag je je buren niet in hun eigen woning monitoren. WiFi gaat door
muren, dus houd daar bij de inrichting rekening mee.

**Wat het systeem al doet:**
* **Alleen links tussen je eigen nodes.** De firmware meet alleen CSI op
  frames van je eigen nodes (herkenbaar ESP-NOW-kenmerk) en van je eigen
  router. Telefoons, laptops en routers van de buren worden genegeerd; hun
  MAC-adressen worden nergens opgeslagen of verstuurd.
* **Een link telt alleen binnen zijn eigen ruimte**: zender én ontvanger moeten
  in die ruimte staan.
* **De Linux monitor-bron** gebruikt alleen je eigen nodes zolang
  `accept_unknown: false` blijft staan (standaard). **Zet dat niet aan**: dan
  wordt de signaalsterkte van elk apparaat in de buurt meegenomen.
* **Alles blijft lokaal**: geen cloud, MQTT alleen naar je eigen broker.

**Uitsluitingsgebieden** (per ruimte, ook te tekenen in de webinterface):

```yaml
rooms:
  - name: Woonkamer
    shared_walls: [left]        # muur met de buren: top / bottom / left / right
    shared_wall_margin: 0.75    # strook (m) langs die muur waar niets gedetecteerd wordt
    exclude_zones:              # extra vrije rechthoeken, bijv. langs een dun tussenwandje
      - {name: buren, x: 5.5, y: 0, width: 0.5, depth: 4.5}
```

In die gebieden geldt:
* cellen worden nooit als persoon gezien;
* het warmtebeeld is er altijd 0;
* links die voor meer dan de helft door zo'n gebied lopen, tellen niet mee
  voor aanwezigheid en positie.

**Plaatsing:**
1. Zet **geen nodes op een gedeelde muur**. Gebruik binnenmuren, zodat links
   dóór je eigen ruimte lopen en niet langs de buurmuur.
2. Verlaag het **zendvermogen** (`menuconfig` → *Maximaal zendvermogen*) zolang
   alle links nog ~20 Hz halen. De sensing-frames komen dan minder ver door
   muren.
3. Kalibreer op een moment dat het bij de buren rustig is.

## Testen

Er zijn vier niveaus, van snel naar realistisch:

1. **Unit- en integratietests** (± 15 s) testen o.a.:
   * het pakketformaat (gelijk aan de firmware-struct);
   * radiotap-parsing;
   * config met meerdere verdiepingen en gedeelde nodes;
   * dat een persoon in de juiste ruimte wordt gedetecteerd en níét in de lege
     ruimte op de andere verdieping;
   * opslag van de baseline;
   * de REST/WebSocket-API;
   * de Home Assistant discovery-payloads.

   ```bash
   cd server && .venv/bin/pytest
   ```

2. **Kwaliteitsmeting tegen de simulator**: sneller dan realtime, met bekende
   waarheid. Je krijgt aanwezigheid, aantal personen, plaatsfout en een
   houding-verwarringsmatrix. Gebruik dit als je drempels of algoritmes
   aanpast.

   ```bash
   cd server && .venv/bin/python -m wifisense.evaluate --persons 1 2 3 --duration 300
   ```

3. **Container + webinterface met simulator**: `WIFISENSE_SIMULATOR=true` en
   open `http://<host>:8080`. De gesimuleerde echte posities staan als groene
   stippellijn naast de detecties. Met MQTT aan zie je de entiteiten direct in
   Home Assistant verschijnen.

4. **Met echte hardware**:
   1. Flash 1 node en kijk in `idf.py monitor` naar `verbonden met AP …` en
      `… pakketten/10s verstuurd`.
   2. Flash de rest. In de webinterface verschijnen ze onder *Onbekende
      nodes*. Plaats ze, en open *Links*: elke link moet ~20 Hz halen.
   3. Kalibreer met een lege ruimte en loop rond. De linkscores (*Links*) en
      de warmtekaart moeten meebewegen.
   4. Ga stilzitten: de persoon moet blijven staan (statische verstoring).
      Neem daarna per houding een paar trainingsopnames.
   5. Controleer in Home Assistant de entiteiten van de ruimte. Test ook een
      ruimte op een andere verdieping: die moet leeg blijven als jij er niet
      bent.

Firmware compileren zonder lokale ESP-IDF:

```bash
podman run --rm -v $PWD/firmware:/project -w /project docker.io/espressif/idf:v5.4.1 \
  idf.py set-target esp32s3 build
```

## Eerlijke verwachtingen

* **Aanwezigheid en beweging** per ruimte werken goed en robuust.
* **Aantal personen en positie** werken met 4–6 goed geplaatste nodes per
  ruimte redelijk tot ±0,5 m. Mensen die dicht bij elkaar zitten (< ~1 m)
  smelten samen tot één detectie.
* **Houding** is de lastigste stap. Zonder hoogteverschil tussen nodes kan het
  systeem alleen *bewegend/stil* onderscheiden. Met lage + hoge nodes en een
  paar trainingsopnames is staan/zitten/liggen goed bruikbaar. Het blijft een
  schatting (zie de zekerheid per persoon), geen camera-skelet.
* WiFi-CSI is gevoelig voor omgeving: verschoven meubels, open of dichte deuren
  en ander WiFi-verkeer op het kanaal. De baseline past zich langzaam aan; bij
  grote veranderingen opnieuw kalibreren.

## Projectstructuur

```
firmware/                 ESP-IDF project (ESP32/S3/C3/C6)
server/wifisense/
  protocol.py             UDP pakketformaat (gelijk aan ws_pkt_hdr_t in main.c)
  link.py                 per-link features, baseline, score
  tomography.py           radio tomografie + piekdetectie
  posture.py              houding: heuristiek + kNN
  engine.py               ruimtes, tracker, aanwezigheid, kalibratie, training
  mqtt_ha.py              Home Assistant MQTT discovery
  web.py, static/         webinterface (FastAPI + WebSocket)
  sources/                udp (ESP32), monitor (Linux WiFi), simulator
config/config.example.yaml
docker-compose.yml
```
