# Development policy

## Branches and pull requests

- Keep `main` releasable at all times. Name branches `<author>/<issue>-<slug>`.
- Scope each PR to one issue. Reference it with `Closes #n` and squash merge approved PRs.
- Write commit messages with an imperative subject of at most 72 characters and a body explaining why the change is needed. Apply this to the squash commit too.

## Definition of done

- [ ] `cd server && pytest -q` passes with the test environment active. See the [local setup](../CONTRIBUTING.md#run-locally).
- [ ] `node --check` passes on every changed JavaScript file.
- [ ] If anything under `firmware/` changes, ESP-IDF builds pass for `esp32`, `esp32s3`, `esp32c3` and `esp32c6`.
- [ ] Detection or algorithm changes include before and after numbers from `python -m wifisense.evaluate` in the PR. Where relevant, include `--falls N` for simulated falls or `--kinds` to run `evaluate_kinds` for adult, child and pet classification.
- [ ] Performance-sensitive changes include before and after results from `python -m wifisense.bench` in the PR.
- [ ] Tests cover new behaviour.
- [ ] User-facing strings go through i18n with both English (`en`, the default) and Dutch (`nl`) translations.
- [ ] `README.md` and `README.nl.md` are updated together when README content changes.
- [ ] Config and persisted files stay backward compatible or come with a migration. This includes `layout.json` v2, `baseline.json`, `posture_samples.json` and `activity.json`.

## Review

- Every PR needs at least one human maintainer review. Agent-authored PRs always need approval from a human.
- Security-sensitive changes need explicit maintainer approval. A maintainer other than the author must merge them. This covers `auth.py` and OIDC, OTA, the flasher and installer, privacy exclusions, and network-facing parsers in `protocol.py` and `sources/`.

## Compatibility and releases

- Use Semantic Versioning. Tags of the form `vX.Y.Z` trigger releases of the container image and firmware.
- UDP packets are versioned by their magic and version fields. `WSC1` identifies raw CSI and `WSF1` identifies features. Keep the server compatible with older node firmware for at least one minor release. For each supported packet version, the corresponding header layouts in `firmware/main/main.c` and `server/wifisense/protocol.py` must stay byte-identical.
- Keep Home Assistant `unique_id` values stable. Deprecate old entities without renaming their IDs.

## Dependencies and code style

- Justify new Python dependencies, keep them to a minimum and pin them to compatible ranges in `server/pyproject.toml`.
- Keep the web UI free of runtime CDN dependencies and build steps. Place vendored libraries under `server/wifisense/static/` and add their licences to [vendor-licenses.txt](../server/wifisense/static/vendor-licenses.txt).
- Review Renovate PRs like any other PR.
- Match the existing style. Use English for names, comments and logs, use Python type hints, and keep modules small with docstrings that explain why they exist.

## Accuracy claims

- Keep README and UI claims within what the evidence supports. Document new detection features with simulator numbers and label them **unverified** until field tests confirm them.
- Describe posture as an estimate and skeletons as visualisations of that estimate.
- Include **“not a medical device”** with features that could be mistaken for medical monitoring.
