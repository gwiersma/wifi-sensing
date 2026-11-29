# Security policy

## Report a vulnerability

Report vulnerabilities privately through GitHub Security Advisories. Open the repository's **Security** tab and choose **Report a vulnerability**. Keep vulnerability details out of public issues. We aim to acknowledge reports within 7 days.

## Supported versions

Security fixes are provided for the latest minor release series.

## Scope

- Web UI and API authentication
- OTA updates and the firmware flasher
- Packet parsing
- MQTT topics and commands
- The Home Assistant add-on

## Deployment

Keep the web UI on a trusted LAN by default. Enable OIDC before exposing it beyond the LAN. See the [authentication setup](README.md#authentication-oidc).
