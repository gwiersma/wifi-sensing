# Real-world test plan

How to take wifi-sensing from the simulator to a real house, one step at a time.
Each phase has a goal, a setup, steps, and **pass criteria**. Don't move on until
the current phase passes: problems are much easier to find on a small setup.

Copy the [results template](#results-template) at the bottom and fill it in as
you go. If you open an issue, attach it.

## What you need

| Item | Notes |
|---|---|
| 4–6 ESP32 boards per room you want to test | ESP32-S3 or C6 recommended. **Not** ESP8266 (Wemos D1 / NodeMCU): no CSI. |
| USB power for each node | Phone chargers are fine. A USB power bank helps when walking around for placement tests. |
| A host for the container | Raspberry Pi 4/5, NUC, NAS or a Home Assistant host with Docker/Podman. |
| Home Assistant with an MQTT broker | e.g. the Mosquitto add-on. Needed from phase 5 on. |
| A tape measure | Node positions in meters matter more than anything else for localisation. |
| A second person | Needed for the multi-person tests (phase 4). |

## Phase 0: software sanity check (10 min, no hardware)

**Goal:** the container, web UI and HA integration work before any hardware is involved.

1. Start the container with `WIFISENSE_SIMULATOR=true` (see README).
2. Open `http://<host>:8080`. Wait about 40 s: the simulated rooms start empty so they can calibrate.
3. Optionally point MQTT at your broker and check that the entities appear in HA.

**Pass:**
- [ ] The web UI shows the demo house with skeletons moving next to the green "simulation truth" circles.
- [ ] `/api/state` responds.
- [ ] (Optional) The entities appear in HA.

## Phase 1: bench test with 2 nodes (30 min)

**Goal:** firmware, network and CSI stream work end to end.

1. Flash two nodes (README → *Flash the firmware*). Set the server to the container host's IP.
2. Watch the serial log of one node (`idf.py monitor`). Expected lines:
   - `connected to AP … channel N`
   - `CSI stream to …`
   - every 10 s: `N packets/10s sent, M senders seen`
3. Put both nodes on a table about 2 m apart. Open the web UI. Both MACs appear under **Unknown nodes**. Create a test room of 3 × 2 m in the map editor and place the nodes at their measured positions.
4. Open the **Links** panel.
5. Stand still outside the room, then walk between the nodes.

**Pass:**
- [ ] Both directions (A→B and B→A) show ~20 Hz (≥ 15 Hz) with 64 or more subcarriers.
- [ ] Without anyone between the nodes, the link score stays below 1.
- [ ] Walking between the nodes pushes the score above 3 within 1–2 s.
- [ ] The score drops back down within ~5 s after you leave.

**If it fails:**
- 0 Hz: the nodes are on different APs or channels. Set the same **BSSID lock** on both.
- Low rate: Wi-Fi congestion, or power save is on. The firmware disables power save; check that you flashed the right build.
- No packets at the server: firewall on UDP 5566, or broadcast blocked by a mesh. Use the server's IP instead of broadcast.

## Phase 2: one room, presence (1–2 h)

**Goal:** reliable empty/occupied for one room.

1. Install 4–6 nodes in one room:
   - spread around the walls;
   - alternate **low (~0.5 m) and high (~1.7 m)**;
   - **none on a wall shared with neighbours**.
2. Measure each node's x, y and z. Enter them in the map editor. Mark shared walls under *Privacy*.
3. Leave the room and press **Calibrate this room** (30 s). Check that all links show ✓.
4. Run these scenarios. For each, note what the room card shows over 2 minutes:

| # | Scenario | Expected |
|---|---|---|
| 2a | Room empty, door closed | `empty` the whole time |
| 2b | Room empty, someone walking in the next room / behind a shared wall | `empty` (false positives here = placement or privacy problem) |
| 2c | One person walking around | `occupied` within 2 s, count 1 |
| 2d | One person sitting still on the couch for 10 min (reading, phone) | stays `occupied` |
| 2e | One person lying still on a bed/couch for 10 min | stays `occupied` |
| 2f | Person leaves the room | `empty` within ~10 s |

**Pass:**
- [ ] 2a and 2b: no false `occupied` longer than 5 s.
- [ ] 2c and 2f behave as expected.
- [ ] 2d and 2e: `occupied` for at least 95 % of the time.

**If it fails:**
- Still people are lost: recalibrate. If it persists, add a node so more links cross the seating area.
- False positives: move nodes away from shared walls, widen the privacy strip, or lower the TX power.

## Phase 3: one room, position and posture (1 h)

**Goal:** know how accurate position and posture are in *your* room.

1. Put tape marks on the floor at 5 known spots. Write down the coordinates.
2. Stand on each mark for 30 s. Note the position the UI shows (room card → person → x, y).
3. Do the same sitting on a chair and lying on the floor/couch.
4. Record posture training samples: one person in the room, 2–3 recordings per posture at different spots (*Train posture*). Then repeat step 2–3.

**Pass (guidelines, room dependent):**
- [ ] Median position error ≤ 0.7 m (the simulator gets ~0.5 m).
- [ ] After training: standing vs sitting vs lying correct in ≥ 70 % of the samples.
- [ ] Walking is recognised while moving.

### Phase 3b: breathing rate (30 min)

1. One person sits still on the couch or lies on the bed for 3 minutes.
2. A second person counts their breaths for 60 s, three times, using a stopwatch.
3. Compare the counts with the room card's breathing rate (or the HA *Breathing rate* sensor).
4. Repeat at 1 m, 2 m and 3 m from the nearest link, and with the person reading or using a phone.

**Pass:**
- [ ] A rate appears within ~45 s of sitting still.
- [ ] The rate is within ±2 breaths/min of the manual count for at least 2 of the 3 positions.
- [ ] No rate is shown while walking, or in an empty room over 10 minutes.

### Phase 3c: fall detection (30 min, safely)

**Safety first:** never really fall. Put a thick mattress or exercise mats on
the floor. Go down quickly but in control: knees first, then lie down, within
~2 seconds. Use a spot outside couch and bed zones.

| # | Scenario | Expected |
|---|---|---|
| 3c-1 | Quick drop onto the mat, stay lying 45 s | *Possible fall* ON after ~30 s, one MQTT event |
| 3c-2 | Same, but get up after 10 s | no alarm |
| 3c-3 | Sit on the floor first (10 s), then lie down | no alarm |
| 3c-4 | Lie down on the couch/bed (zone with `allow_lying`) | no alarm |
| 3c-5 | Press *Reset fall alarm* after 3c-1 | sensor OFF |

**Pass:**
- [ ] 3c-1 triggers in at least 4 of 5 attempts.
- [ ] 3c-2 to 3c-4 never trigger.
- [ ] Over the week-long soak test (phase 7): zero false fall alarms.

## Phase 4: multiple people (1 h, two or three people)

**Goal:** know the counting limits.

| # | Scenario | Expected |
|---|---|---|
| 4a | Two people at opposite ends of the room (> 2 m apart) | count 2 |
| 4b | Two people sitting next to each other on the couch | often count 1 (known limitation: < ~1 m merges) |
| 4c | One walking, one sitting | count 2 most of the time |
| 4d | Three people spread out | count 2–3 |

**Pass:**
- [ ] 4a: correct for ≥ 80 % of the time.
- [ ] 4c: correct for ≥ 60 % of the time.
- [ ] Results for 4b/4d are recorded. These are known weak spots; the numbers help improve the algorithm.

### Phase 4b: adult / child / pet (1 h)

Needs nodes at low and high heights. A node at ~1.2 m helps children.

| # | Scenario | Expected |
|---|---|---|
| 4b-1 | Adult walks through the room, then sits | label *adult* while walking, kept while sitting |
| 4b-2 | Child (~1.0–1.4 m) walks through | *child* within ~10 s of walking |
| 4b-3 | Only the cat/dog in the room for 10 min (people out) | pet shown as *pet* or not at all; room stays *empty* most of the time |
| 4b-4 | Adult and pet together | count 1, pets 0–1 |

**Pass:**
- [ ] 4b-1 and 4b-2 are correct once decided.
- [ ] 4b-3: room shows *occupied* for < 20 % of the time (simulation: ~15 %).
- [ ] Record the numbers: real pets are the least validated part.

## Phase 5: multiple rooms and floors (half a day)

**Goal:** rooms and floors stay independent.

1. Add a second room on the **same floor** and one on **another floor**, each with ≥ 3 nodes. If you have a mesh or one AP per floor, lock each room's nodes to the same BSSID.
2. Draw the rooms in the map editor at their real positions (multi-box rooms for L-shapes).
3. Calibrate all rooms.
4. Walk: room A → room B → upstairs room C. Watch the floor tabs and the room cards.

**Pass:**
- [ ] Only the room you're in shows `occupied`. No "ghost" in the adjacent room for longer than 5 s.
- [ ] The floor counts match.
- [ ] Links between nodes in different rooms appear in the Links list without a room, and are not used.

### Phase 5b: floor mode (fewer nodes, 1 h)

1. Remove the per-room nodes on one floor. Place 4–6 floor nodes in floor coordinates: corners plus 1–2 on interior walls, alternating low and high.
2. Calibrate, then repeat phase 5's walk.

**Pass:**
- [ ] The right room shows *occupied* ≥ 70 % of the time (simulation with 4 corner nodes: 75 %).
- [ ] No room shows a person who is in the next room for longer than 10 s.

### Phase 5c: low-power host (30 min)

1. Run the container on the smallest host you have (Pi Zero 2 W / Pi 3), with `performance: low` and the default feature firmware.
2. Run `python -m wifisense.bench --performance low` there, and watch `top` during a normal hour.

**Pass:**
- [ ] CPU stays below ~25 % of one core, and memory below ~150 MB.
- [ ] The web UI stays smooth on a phone.

## Phase 6: Home Assistant (30 min)

1. Configure MQTT. Check *Settings → Devices & services → MQTT*. Expect:
   - one device per room, assigned to the right area;
   - per-floor and house entities.
2. Create a test automation, e.g. a notification when `binary_sensor.<room>_presence` turns off for 2 minutes.
3. Press the *Calibrate empty room* button entity in HA.

**Pass:**
- [ ] All entities are available and update within ~1 s of the web UI.
- [ ] The automation fires.
- [ ] Calibration starts from HA.
- [ ] Restart HA: the entities come back. Restart the container: the entities go `unavailable` and come back.

## Phase 7: soak test (1 week)

**Goal:** stable over days, with real life happening.

1. Let it run. Use HA history to compare presence with what you know (sleep, work hours, holidays).
2. Check daily:
   - the container logs for errors;
   - the node packet rates (Links panel);
   - the Activity overlay, which should show where people actually sit and lie.

**Pass:**
- [ ] No crashes, and no node offline for more than a few minutes.
- [ ] Presence matches reality for ≥ 95 % of the time.
- [ ] False `occupied` while away: < 1 per day per room.
- [ ] The zone suggestions from the activity map make sense.

## Results template

```markdown
## wifi-sensing field test – <date>

Hardware: <board types>, <n> nodes in <n> rooms, host: <pi/nuc/…>
Firmware: <git sha>, server: <git sha / image tag>
Wi-Fi: <router/mesh model>, channel <n>, BSSID lock: yes/no, TX power: <dBm>

| Phase | Result | Notes |
|---|---|---|
| 0 Software | pass/fail | |
| 1 Bench | pass/fail | link rates: … |
| 2 Presence | pass/fail | false positives: …, still-person retention: …% |
| 3 Position/posture | pass/fail | median error: … m, posture: …% (before/after training) |
| 3b Breathing | pass/fail | error vs. manual count at 1/2/3 m: … |
| 3c Falls | pass/fail | detected …/5, false alarms … |
| 4b Adult/child/pet | pass/fail | correct …/…, pet-only occupied …% |
| 5b Floor mode | pass/fail | nodes …, right room …% |
| 5c Low-power host | pass/fail | host …, CPU …%, RSS … MB |
| 4 Multi-person | pass/fail | 4a …%, 4b …, 4c …%, 4d … |
| 5 Multi-room/floor | pass/fail | ghost detections: … |
| 6 Home Assistant | pass/fail | |
| 7 Soak (days: n) | pass/fail | uptime, false positives/day: … |

Room sketch / photos of node placement: …
```
