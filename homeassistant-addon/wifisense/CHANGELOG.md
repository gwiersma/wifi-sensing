# Changelog

## 0.1.0

- Add Home Assistant add-on packaging for amd64 and aarch64.
- Read MQTT credentials from Supervisor by default and persist sensing state
  in add-on storage.
- Register the dashboard with Home Assistant ingress; all dashboard URLs are
  relative, so it works behind the ingress prefix.
- Two-node rooms get an empty / one / several occupancy estimate.
