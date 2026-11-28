# Contributing

Thanks for helping! Field-test reports are as valuable as code. If you ran the
[test plan](docs/TESTPLAN.md), please open an issue with your results template
filled in.

## Development setup

```bash
cd server
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q                                    # tests (~30 s)
WIFISENSE_SIMULATOR=1 WIFISENSE_DATA_DIR=./data .venv/bin/wifisense -c ../config/config.example.yaml
```

The web UI is plain JS in `server/wifisense/static/`: no build step, no
dependencies. Check syntax with `node --check`.

## Changing detection

Detection changes must be backed by numbers. Run the evaluation before and
after your change, and put both outputs in the PR:

```bash
.venv/bin/python -m wifisense.evaluate --persons 1 2 3 --duration 300
```

## Firmware

ESP-IDF 5.4. Build for at least `esp32` and `esp32c6` before opening a PR. CI
builds all four targets. The packet header in `firmware/main/main.c` and
`server/wifisense/protocol.py` must stay byte-identical.

## Pull requests

- Keep PRs focused; one issue per PR.
- Tests and `node --check` must be green.
- User-facing text goes through i18n (English default, Dutch translation).
- New data sources must keep the privacy guarantees: see the Privacy section
  of the README.

## Issues and agents

Work is tracked as GitHub issues. Issues labelled `agent:codex` or
`agent:claude` are being worked on by coding agents. [AGENTS.md](AGENTS.md)
holds the instructions they follow, and is a good orientation for humans too.
