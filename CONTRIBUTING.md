# Contributing

wifi-sensing is an [MIT-licensed](LICENSE) project. Bug reports, code, documentation and field-test results are welcome.

## Get started

- [ ] Find an open [GitHub issue](https://github.com/gwiersma/wifi-sensing/issues) or file one if none covers the change. Check for existing work, including issues labelled `agent:codex` or `agent:claude`.
- [ ] Fork and clone the repository. Create a branch named `<author>/<issue>-<slug>` from `main` and keep it focused on one issue.
- [ ] Read the [development policy](docs/DEVELOPMENT.md), [privacy and ethics policy](docs/PRIVACY_AND_ETHICS.md) and [code of conduct](CODE_OF_CONDUCT.md). See the [security policy](SECURITY.md) for private vulnerability reporting.

## Run locally

From the repository root, set up the Python 3.11+ server and run the tests and simulator.

```bash
cd server
python -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
WIFISENSE_SIMULATOR=1 WIFISENSE_DATA_DIR=./data .venv/bin/wifisense -c ../config/config.example.yaml
```

Open `http://localhost:8080` and give the simulator about 40 seconds to calibrate. The web UI lives in `server/wifisense/static/`. Run `node --check <file.js>` on each changed JavaScript file.

From `server/`, run the simulator evaluation before and after detection changes.

```bash
.venv/bin/python -m wifisense.evaluate --persons 1 2 3 --duration 300
```

See the [definition of done](docs/DEVELOPMENT.md#definition-of-done) for targeted evaluations and benchmarks.

From the repository root, build all four targets for firmware changes using Podman and ESP-IDF.

```bash
(
  for target in esp32 esp32s3 esp32c3 esp32c6; do
    podman run --rm -v "$PWD/firmware:/project" -w /project \
      docker.io/espressif/idf:v5.4.1 idf.py set-target "$target" build || exit 1
  done
)
```

## Submit a pull request or field-test report

- [ ] Open a PR against `main`, link the issue with `Closes #n`, complete the checklist and include the relevant test results.
- [ ] For field testing, follow the [test plan](docs/TESTPLAN.md) and open a **Field test report** issue using its [results template](docs/TESTPLAN.md#results-template). Anonymise anything you attach.
