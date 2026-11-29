# Privacy and ethics policy

These requirements apply to every contribution.

- [ ] Keep sensing data and processing local. The system has no cloud dependency. Telemetry requires explicit opt-in.
- [ ] Use only the user's own nodes and keep `accept_unknown: false` by default. Features that identify specific individuals, track people across homes, or monitor neighbours or third parties are prohibited.
- [ ] Honour configured privacy exclusions and shared walls for every data source. Use the room's exclusion checks, including `Room.is_blocked`, where applicable.
- [ ] Present breathing, heart rate (radar only), fall detection and sleep monitoring as assistive features with the label **“not a medical device”**. Never market them as safety-critical.
- [ ] Treat CSI sessions as records of people's activity. Get consent from the people involved before recording or sharing a session. Anonymise test data posted in issues, including any identifying details in logs, layouts or photos.

Maintainers will decline feature requests that conflict with this policy.
