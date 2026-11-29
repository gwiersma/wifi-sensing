# Changelog

## 0.1.0

- Add Home Assistant add-on packaging for amd64 and aarch64.
- Read MQTT credentials from Supervisor by default and persist sensing state
  in add-on storage.
- Register the dashboard with Home Assistant ingress. Dashboard URLs still
  need to be made relative to the ingress prefix.
