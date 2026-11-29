# Development

## Run the server locally

From the repository root, create a virtual environment and install the server
with its test dependencies.

```bash
cd server
python -m venv .venv
.venv/bin/pip install -e '.[test]'
```

Start the app with a simulated room. Open [the dashboard](http://localhost:8080/)
once the server starts.

```bash
WIFISENSE_SIMULATOR=1 WIFISENSE_DATA_DIR=./data .venv/bin/wifisense -c ../config/config.example.yaml
```

## Run the checks

From `server/`, run the Python suite with `.venv/bin/pytest -q`. The browser
UI uses plain JavaScript in `server/wifisense/static/` with no build step.
Check each changed JavaScript file with `node --check`.

For detection changes, run the same evaluation before and after the change and
include both results in the pull request.

```bash
.venv/bin/python -m wifisense.evaluate --persons 1 2 3 --duration 300
```

To evaluate a two-node setup, add `--two-nodes`. Add `--with-access-point`
to the same command to include a third position that only transmits. Compare
the exact count by actual room occupancy as people enter and leave.

Use the [field-test plan](docs/TESTPLAN.md) to verify behavior with real nodes.

## Build firmware

Build at least the ESP32 and ESP32-C6 targets before submitting firmware changes.
CI builds all four supported targets. Run these commands from the repository root.

```bash
podman run --rm -v "$PWD/firmware:/project" -w /project docker.io/espressif/idf:v5.4.1 idf.py set-target esp32 build
podman run --rm -v "$PWD/firmware:/project" -w /project docker.io/espressif/idf:v5.4.1 idf.py set-target esp32c6 build
```

Keep the packet header in `firmware/main/main.c` byte-identical to the one in
`server/wifisense/protocol.py`.
