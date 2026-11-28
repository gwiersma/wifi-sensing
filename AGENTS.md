# AGENTS.md

WiFi CSI sensing for Home Assistant: ESP32 nodes measure Channel State
Information between each other, a Python server turns it into people, posture
and presence per room/floor, and publishes to Home Assistant over MQTT.

## Layout

- `firmware/` — ESP-IDF 5.4 app for ESP32/S3/C3/C6 (`main/main.c`, options in `main/Kconfig.projbuild`).
- `server/wifisense/` — Python package; `engine.py` is the hub (rooms, tracker, presence, layout API logic).
- `server/wifisense/static/` — dependency-free web UI (no build step, no CDN): `app.js`, `room-editor.js`, `skeleton.js`.
- `server/tests/` — pytest suite; the simulator (`sources/simulator.py`) provides ground truth.

## Working on an issue

1. Read the issue fully, then read the files it names before editing.
2. Stay inside the issue's scope. Files outside it may be edited concurrently by another agent; touching them causes merge conflicts.
3. Done means every one of these holds:
   - `cd server && .venv/bin/pytest -q` is green (create the venv with `python -m venv .venv && .venv/bin/pip install -e '.[test]'`);
   - `node --check` passes for every JS file you touched;
   - every acceptance criterion in the issue is checked off in your final summary, each with how you verified it.
4. Firmware changes: build for `esp32` and `esp32c6` with `podman run --rm -v $PWD/firmware:/project -w /project docker.io/espressif/idf:v5.4.1 idf.py set-target <t> build`.

## Conventions

- **Language**: the project is moving from Dutch to English. New code, comments, logs, API values and docs are English; user-facing text goes through the i18n layer (en default, nl translation) once it exists.
- **Packet format**: `ws_pkt_hdr_t` in `firmware/main/main.c` and `HEADER` in `server/wifisense/protocol.py` must stay byte-identical; a test checks the size.
- **Coordinates**: meters. Room data is room-local (origin top-left, y down); `plan_x/plan_y` place a room on its floor plan. Shape/box endpoints take floor coordinates.
- **Privacy is a feature, not a filter**: anything that adds a data source must keep "only our own nodes" (`accept_unknown: false`) and respect `Room.is_blocked`.
- **Honesty in the UI**: posture is an estimate; the skeleton is a rendering of it. Keep that framing in any new UI text.
- Persisted state lives in `data_dir` (`layout.json` v2, `baseline.json`, `activity.json`, `posture_samples.json`); keep loaders backward compatible.
