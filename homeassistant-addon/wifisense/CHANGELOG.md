# Changelog

## 0.1.1

Fixes and improvements from the first field test with two ESP32 nodes.

- A drifted baseline no longer keeps an empty room "occupied": still links
  follow slow drift, and quiet rooms recalibrate themselves without an away signal.
- The room status matches in every view (occupied / checking / empty); the 3D
  map shows occupied rooms without a position.
- The two-node estimate expires when nodes go offline.
- Link health: warnings for weak signal, low packet rate and offline nodes, plus
  a "Sensor problem" entity in Home Assistant.
- Router links count as room evidence; two-node rooms can be taught with
  labelled recordings.
- Firmware: the WiFi channel is included in feature packets (WSF1 v3; v2 still
  accepted), and the installer can set the router ping rate.

## 0.1.0

- Add Home Assistant add-on packaging for amd64 and aarch64.
- Read MQTT credentials from Supervisor by default and persist sensing state
  in add-on storage.
- Register the dashboard with Home Assistant ingress; all dashboard URLs are
  relative, so it works behind the ingress prefix.
- Two-node rooms get an empty / one / several occupancy estimate.
