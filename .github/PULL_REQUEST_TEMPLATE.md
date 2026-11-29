## Summary

<!-- What changed and why? -->

## Linked issue

<!-- Replace n with the issue number. -->
Closes #n

## Definition of done

<!-- Mark completed items and note any that do not apply. Include results below. -->

- [ ] Server tests pass (`cd server && pytest -q`).
- [ ] `node --check` passes for every changed JavaScript file.
- [ ] Firmware changes build for `esp32`, `esp32s3`, `esp32c3` and `esp32c6`.
- [ ] Detection or algorithm changes include before and after evaluation numbers, with falls or kind classification where relevant.
- [ ] Performance-sensitive changes include before and after benchmark results.
- [ ] Tests cover new behaviour.
- [ ] User-facing strings use i18n with `en` and `nl`.
- [ ] README changes are reflected in both `README.md` and `README.nl.md`.
- [ ] Config and persisted files stay compatible or have a migration.
- [ ] Privacy policy respected.
- [ ] Security-sensitive area touched? If checked, flag it for explicit maintainer approval and have someone other than the author merge it.

See the [development policy](https://github.com/gwiersma/wifi-sensing/blob/main/docs/DEVELOPMENT.md) and [privacy and ethics policy](https://github.com/gwiersma/wifi-sensing/blob/main/docs/PRIVACY_AND_ETHICS.md).

## Verification results

<!-- Include relevant test, build, evaluation and benchmark results. -->
