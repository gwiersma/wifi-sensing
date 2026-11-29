---
name: Field test report
about: Share results from the real-world test plan
---

## wifi-sensing field test

Follow the [real-world test plan](https://github.com/gwiersma/wifi-sensing/blob/main/docs/TESTPLAN.md). Mark each phase pass, fail or not tested. Anonymise attachments and get consent before sharing recordings.

- Test date:
- Hardware (board types, number of nodes and rooms, host):
- Firmware commit and server commit or image tag:
- Wi-Fi (router or mesh model, channel, BSSID lock on/off, TX power in dBm):

| Phase | Result | Notes |
| --- | --- | --- |
| 0 Software | | |
| 1 Bench | | Link rates |
| 2 Presence | | False positives, still-person retention (%) |
| 3 Position/posture | | Median position error (m), posture accuracy (%) before and after training |
| 3b Breathing | | Error vs. manual count at 1, 2 and 3 m |
| 3c Falls | | Detections out of 5, false alarms |
| 4 Multi-person | | Results for 4a, 4b, 4c and 4d |
| 4b Adult/child/pet | | Correct classifications, pet-only occupied (%) |
| 5 Multi-room/floor | | Ghost detections |
| 5b Floor mode | | Number of nodes, time in the correct room (%) |
| 5c Low-power host | | Host, CPU (%), RSS (MB) |
| 6 Home Assistant | | |
| 7 Soak | | Days tested, uptime, false positives per day |

## Room sketch or photos of node placement

<!-- Optional. Remove identifying details. -->
