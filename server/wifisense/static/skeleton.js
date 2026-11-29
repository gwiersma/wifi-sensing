"use strict";

// Joints use metres: lateral, forward and height above the floor.
// COCO's 17 landmarks plus a neck joint to connect the head and shoulders.
const BONES = [
  ["nose", "neck"], ["nose", "leftEye"], ["nose", "rightEye"],
  ["leftEye", "leftEar"], ["rightEye", "rightEar"],
  ["neck", "leftShoulder"], ["neck", "rightShoulder"],
  ["leftShoulder", "leftElbow"], ["leftElbow", "leftWrist"],
  ["rightShoulder", "rightElbow"], ["rightElbow", "rightWrist"],
  ["leftShoulder", "leftHip"], ["rightShoulder", "rightHip"], ["leftHip", "rightHip"],
  ["leftHip", "leftKnee"], ["leftKnee", "leftAnkle"],
  ["rightHip", "rightKnee"], ["rightKnee", "rightAnkle"],
];

const POSES = ["walking", "standing", "sitting", "lying"];
const TAU = 2 * Math.PI;
const TRANSITION_SECONDS = 0.6;
const TRAIL_SECONDS = 10;
const TRAIL_SEGMENTS = 8;
const TRAIL_MIN_STEP = 0.03;  // metres between trail points
const CHILD_SCALE = 0.72;
const IDLE_BREATHS_PER_MINUTE = 16.8;
const MIN_BPM = 4, MAX_BPM = 40;
// Chest rise in metres: a little more visible when it follows a measured rate.
const IDLE_BREATH = 0.015, MEASURED_BREATH = 0.02;
const clamp = (value, min, max) => Math.min(Math.max(value, min), max);

// breath is the chest rise in metres for this frame.
function bodyPose(posture, phase, idle, speed, breath) {
  const walking = posture === "walking";
  const seated = posture === "sitting";
  const lying = posture === "lying";
  const sway = Math.sin(idle * 0.53) * 0.024;
  const stride = clamp(speed * 0.24, 0.08, 0.36);
  const bob = walking ? Math.sin(phase * 2) * 0.027 : 0;
  const hips = seated ? 0.56 : 0.91 + bob;
  const shoulders = hips + 0.48 + breath;
  const lean = seated ? -0.12 : walking ? 0.09 : 0.01;
  const neck = [sway, lean, shoulders + 0.08];
  const joints = { neck, nose: [sway, lean + 0.09, shoulders + 0.23] };

  for (const [side, sign] of [["left", -1], ["right", 1]]) {
    const legPhase = phase + (sign === 1 ? Math.PI : 0);
    const swing = Math.sin(legPhase) * stride;
    const lift = walking ? Math.max(0, Math.cos(legPhase)) : 0;
    joints[side + "Eye"] = [sway + sign * 0.034, lean + 0.075, shoulders + 0.265];
    joints[side + "Ear"] = [sway + sign * 0.085, lean + 0.005, shoulders + 0.225];
    joints[side + "Shoulder"] = [sway + sign * 0.19, lean, shoulders];
    joints[side + "Elbow"] = [sway + sign * 0.25, seated ? 0.05 : lean - (walking ? swing * 0.55 : 0.02), shoulders - 0.29];
    joints[side + "Wrist"] = [sway + sign * (seated ? 0.13 : 0.24), seated ? 0.31 : lean + (walking ? 0.17 - swing : 0.03), shoulders - (seated ? 0.33 : walking ? 0.47 : 0.55)];
    joints[side + "Hip"] = [sway * 0.55 + sign * 0.105, seated ? -0.13 : 0, hips];
    joints[side + "Knee"] = [sign * 0.125, seated ? 0.30 : 0.04 + (walking ? swing * 0.6 + lift * 0.12 : 0), seated ? 0.49 : 0.49 + bob + lift * 0.10];
    joints[side + "Ankle"] = [sign * 0.14, seated ? 0.32 : walking ? swing : 0, 0.06 + lift * 0.17];
  }

  // Rotate the upright body onto the floor around its midpoint.
  if (lying) {
    for (const joint of Object.values(joints)) {
      const [, forward, height] = joint;
      joint[1] = height - 0.86;
      joint[2] = 0.16 + forward + breath;
    }
  }

  return joints;
}

function poseWeights(posture) {
  const current = POSES.includes(posture) ? posture : "standing";
  return POSES.map((pose) => Number(pose === current));
}

// Exact critically damped spring step for a fixed target over this frame.
function follow(position, velocity, target, dt) {
  const omega = 12;
  const offset = position - target;
  const impulse = velocity + omega * offset;
  const decay = Math.exp(-omega * dt);
  return [target + (offset + impulse * dt) * decay, (velocity - omega * impulse * dt) * decay];
}

function skeletonPart(parent, tag, className, attrs = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  if (className) el.setAttribute("class", className);
  for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
  parent.append(el);
  return el;
}

class PlanSkeletons {
  // detailLabel(person) returns the compact second label line (posture, body class).
  constructor(layer, trailLayer, scale, personColor, detailLabel, personLabel) {
    this.layer = layer;
    this.trailLayer = trailLayer;
    this.scale = scale;
    this.personColor = personColor;
    this.detailLabel = detailLabel;
    this.personLabel = personLabel;
    this.tracks = new Map();
    this.origins = new Map();
    this.nextId = 0;
    this.headless = false;   // the 3D map draws the tracks: skip the SVG work
    this.labelK = 1;   // SVG units per CSS pixel (labels keep a constant screen size)
    this.frame = (now) => this.animate(now);
  }

  key(roomId, personId) {
    return JSON.stringify([roomId, personId]);
  }

  symbolId(roomId, personId) {
    return this.tracks.get(this.key(roomId, personId))?.symbolId;
  }

  // The element to reuse for this person: the skeleton, or the pet glyph.
  glyphId(roomId, personId) {
    const track = this.tracks.get(this.key(roomId, personId));
    return track && (track.body === "pet" ? `${track.symbolId}-pet` : track.symbolId);
  }

  setLayout(origins) {
    this.origins = origins;
    for (const track of this.tracks.values()) {
      this.place(track);
      this.paintTrail(track);
    }
  }

  sync(rooms) {
    for (const track of this.tracks.values()) track.present = false;
    for (const room of rooms) {
      for (const person of room.persons) {
        const key = this.key(room.id, person.id);
        let track = this.tracks.get(key);
        if (!track) {
          track = this.create(room.id, person);
          this.tracks.set(key, track);
        }
        track.present = true;
        track.target = person;
        if (person.posture !== track.posture) {
          track.posture = person.posture;
          track.fromWeights = track.weights.slice();
          track.toWeights = poseWeights(person.posture);
          track.blend = 0;
        }
        if ((person.body_class ?? null) !== track.body) this.setBody(track, person.body_class ?? null);
        if ((person.fall_state ?? null) !== track.fallState) {
          track.fallState = person.fall_state ?? null;
          track.group.classList.toggle("fall-candidate", track.fallState === "candidate");
          track.group.classList.toggle("fall-confirmed", track.fallState === "confirmed");
        }
        const title = this.personLabel(person);
        const detail = this.detailLabel(person);
        if (track.title.textContent !== title) track.title.textContent = title;
        if (track.detail.textContent !== detail) track.detail.textContent = detail;
        if (track.labelText !== title + detail) { track.labelText = title + detail; track.labelWidth = 0; }
      }
    }
    if (this.request == null && this.tracks.size) this.request = requestAnimationFrame(this.frame);
  }

  create(roomId, person) {
    const color = this.personColor(person.id);
    const trail = skeletonPart(this.trailLayer, "g", "person-trail", { opacity: 0 });
    trail.style.color = color;
    const trailPaths = Array.from({ length: TRAIL_SEGMENTS }, (_, i) =>
      skeletonPart(trail, "path", "trail-segment", { opacity: (0.08 + 0.6 * (i + 1) / TRAIL_SEGMENTS).toFixed(2) }));
    const group = skeletonPart(this.layer, "g", "person-skeleton", { opacity: 0 });
    group.style.color = color;
    skeletonPart(group, "ellipse", "skeleton-ring", { rx: 36, ry: 13 });
    skeletonPart(group, "ellipse", "skeleton-shadow", { rx: 23, ry: 8 });
    const symbolId = `live-pose-${++this.nextId}`;
    const pose = skeletonPart(group, "g", "skeleton-pose", { id: symbolId });
    const bones = skeletonPart(pose, "path", "skeleton-bones");
    const head = skeletonPart(pose, "circle", "skeleton-head", { r: 9 });
    const dots = skeletonPart(pose, "path", "skeleton-joints");
    // Labels keep a constant screen size (see --label-k in style.css).
    const label = skeletonPart(group, "g", "skeleton-label");
    const labelScale = skeletonPart(label, "g", "label-scale");
    const title = skeletonPart(labelScale, "text", "tag", { "text-anchor": "middle", y: 14 });
    const detail = skeletonPart(labelScale, "text", "tag-sub", { "text-anchor": "middle", y: 27 });
    const weights = poseWeights(person.posture);
    const moving = Math.hypot(person.vx, person.vy) > 0.05;
    const track = {
      roomId, group, pose, bones, dots, head, label, title, detail, symbolId, weights,
      trail, trailPaths, points: [], body: null, pet: null, fallState: null,
      labelBase: 0, labelShift: 0, labelWidth: 0, labelText: "",
      target: person, posture: person.posture,
      fromWeights: weights, toWeights: weights, blend: 1,
      x: person.x, y: person.y, vx: 0, vy: 0, opacity: 0,
      heading: moving ? Math.atan2(person.vy, person.vx) : 1.05,
      speed: person.speed, phase: 0, idle: this.nextId, breath: this.nextId, breathAmount: IDLE_BREATH,
    };
    this.place(track);
    return track;
  }

  // Adults and unknown bodies use the skeleton, children a smaller one, and pets a four-legged glyph.
  setBody(track, body) {
    track.body = body;
    const pet = body === "pet";
    if (pet && !track.pet) {
      track.pet = skeletonPart(track.group, "g", "pet-pose", { id: `${track.symbolId}-pet` });
      track.petPath = skeletonPart(track.pet, "path", "skeleton-bones");
      track.group.insertBefore(track.pet, track.label);
    }
    track.pose.style.display = pet ? "none" : "";
    if (track.pet) track.pet.style.display = pet ? "" : "none";
    if (body === "child") track.pose.setAttribute("transform", `scale(${CHILD_SCALE})`);
    else track.pose.removeAttribute("transform");
  }

  place(track) {
    const origin = this.origins.get(track.roomId);
    track.group.style.display = origin ? "" : "none";
    if (origin) {
      track.group.setAttribute("transform",
        `translate(${(origin.x + track.x) * this.scale} ${(origin.y + track.y) * this.scale})`);
    }
  }

  animate(now) {
    const dt = this.previousFrame == null ? 0 : Math.min((now - this.previousFrame) / 1000, 0.1);
    this.previousFrame = now;
    for (const [key, track] of this.tracks) {
      track.opacity = clamp(track.opacity + dt * (track.present ? 4 : -2.8), 0, 1);
      if (!track.present && track.opacity === 0) {
        track.group.remove();
        track.trail.remove();
        this.tracks.delete(key);
        continue;
      }
      this.step(track, dt);
      if (this.headless) continue;
      track.group.setAttribute("opacity", track.opacity);
      track.trail.setAttribute("opacity", track.opacity);
      this.place(track);
      if (this.origins.has(track.roomId)) {
        if (track.body === "pet") this.paintPet(track);
        else this.paint(track);
        this.updateTrail(track, now / 1000);
      }
    }
    if (!this.headless) this.stackLabels(dt);
    this.request = this.tracks.size ? requestAnimationFrame(this.frame) : null;
    if (this.request == null) this.previousFrame = null;
  }

  // Floor position in SVG units, or null when the room is not on the map.
  anchor(track, target = false) {
    const origin = this.origins.get(track.roomId);
    if (!origin) return null;
    const p = target ? track.target : track;
    return { x: (origin.x + p.x) * this.scale, y: (origin.y + p.y) * this.scale };
  }

  // Name and posture label size in CSS pixels, measured once per text change.
  labelSize(track) {
    if (!track.labelWidth) {
      let width = 0;
      try { width = Math.max(track.title.getComputedTextLength(), track.detail.getComputedTextLength()); } catch { /* Hidden. */ }
      track.labelWidth = width || Math.max(track.title.textContent.length * 7, track.detail.textContent.length * 6.2);
    }
    return { width: track.labelWidth + 8, height: 32 };
  }

  labelBox(track, at, k, shift = track.labelShift) {
    const { width, height } = this.labelSize(track);
    const top = at.y + track.labelBase + shift;
    return { x0: at.x - width / 2 * k, y0: top, x1: at.x + width / 2 * k, y1: top + height * k };
  }

  // Two labels close together stack downwards instead of overlapping.
  stackLabels(dt) {
    const k = this.labelK;
    const placed = [];
    const visible = [...this.tracks.values()].filter((tr) => tr.present && this.origins.has(tr.roomId));
    for (const track of visible.sort((a, b) => a.y - b.y || a.x - b.x)) {
      const at = this.anchor(track);
      let shift = 0;
      for (let i = 0; i < 4; i++) {
        const box = this.labelBox(track, at, k, shift);
        const hit = placed.find((b) => box.x0 < b.x1 && b.x0 < box.x1 && box.y0 < b.y1 && b.y0 < box.y1);
        if (!hit) break;
        shift = hit.y1 - at.y - track.labelBase + 2 * k;
      }
      track.labelShift += (shift - track.labelShift) * (1 - Math.exp(-dt * 10));
      if (Math.abs(track.labelShift - shift) < 0.5) track.labelShift = shift;
      placed.push(this.labelBox(track, at, k, shift));
      track.label.setAttribute("transform", `translate(0 ${(track.labelBase + track.labelShift).toFixed(1)})`);
    }
  }

  // Boxes (floor SVG units) that people cover: body and label, at their target
  // positions. k is SVG units per CSS pixel. Used to keep room labels clear.
  boxes(k = this.labelK) {
    const out = [];
    for (const track of this.tracks.values()) {
      if (!track.present) continue;
      const at = this.anchor(track, true);
      if (!at) continue;
      const pet = track.body === "pet", lying = track.posture === "lying", sitting = track.posture === "sitting";
      const size = track.body === "child" ? CHILD_SCALE : 1;
      const [half, height] = pet ? [50, 60] : lying ? [100 * size, 70 * size] : [45 * size, (sitting ? 125 : 180) * size];
      out.push({ x0: at.x - Math.max(half, 38), y0: at.y - height, x1: at.x + Math.max(half, 38), y1: at.y + 14 });
      out.push(this.labelBox(track, at, k));
    }
    return out;
  }

  step(track, dt) {
    const target = track.target;
    [track.x, track.vx] = follow(track.x, track.vx, target.x, dt);
    [track.y, track.vy] = follow(track.y, track.vy, target.y, dt);

    const easing = 1 - Math.exp(-dt * 8);
    if (Math.hypot(target.vx, target.vy) > 0.05) {
      const turn = Math.atan2(target.vy, target.vx) - track.heading;
      track.heading += Math.atan2(Math.sin(turn), Math.cos(turn)) * easing;
    }
    track.speed += (target.speed - track.speed) * easing;
    track.phase = (track.phase + dt * TAU * clamp(0.5 + track.speed * 0.55, 0.5, 2.25)) % TAU;
    track.idle = (track.idle + dt * TAU * 0.28) % (TAU * 100);
    // Breathe at the reported rate when there is one, otherwise the idle rate.
    const bpm = target.breathing_bpm;
    const measured = Number.isFinite(bpm) && bpm > 0;
    const rate = measured ? clamp(bpm, MIN_BPM, MAX_BPM) : IDLE_BREATHS_PER_MINUTE;
    track.breath = (track.breath + dt * TAU * rate / 60) % (TAU * 100);
    track.breathAmount += ((measured ? MEASURED_BREATH : IDLE_BREATH) - track.breathAmount) * easing;

    if (track.blend < 1) {
      track.blend = Math.min(track.blend + dt / TRANSITION_SECONDS, 1);
      const t = track.blend ** 2 * (3 - 2 * track.blend);
      track.weights = track.fromWeights.map((weight, i) => weight + (track.toWeights[i] - weight) * t);
    }
  }

  paint(track) {
    const dx = Math.cos(track.heading);
    const dy = Math.sin(track.heading);
    const joints = {};
    for (const [i, posture] of POSES.entries()) {
      const weight = track.weights[i];
      if (weight === 0) continue;
      const pose = bodyPose(posture, track.phase, track.idle, track.speed, Math.sin(track.breath) * track.breathAmount);
      for (const [name, [lateral, forward, height]] of Object.entries(pose)) {
        const point = (joints[name] ??= { x: 0, y: 0 });
        point.x += (lateral * dy + forward * dx) * this.scale * weight;
        point.y += ((forward * dy - lateral * dx) * 0.55 - height) * this.scale * weight;
      }
    }

    const position = ({ x, y }) => `${x.toFixed(1)} ${y.toFixed(1)}`;
    track.bones.setAttribute("d", BONES.map(([a, b]) => `M${position(joints[a])}L${position(joints[b])}`).join(""));
    const points = Object.values(joints);
    track.dots.setAttribute("d", points.map((point) => `M${position(point)}h0`).join(""));
    const head = [joints.leftEye, joints.rightEye, joints.leftEar, joints.rightEar];
    track.head.setAttribute("cx", head.reduce((sum, p) => sum + p.x, 0) / head.length);
    track.head.setAttribute("cy", head.reduce((sum, p) => sum + p.y, 0) / head.length);
    const base = Math.max(0, ...points.map((p) => p.y));
    track.labelBase = base;
  }

  // A simple side-view dog/cat, facing its direction of motion.
  paintPet(track) {
    const f = Math.cos(track.heading) >= 0 ? 1 : -1;
    const down = track.posture === "lying" || track.posture === "sitting";
    const walking = track.posture === "walking";
    const breath = Math.sin(track.breath) * track.breathAmount * 55;
    const y = down ? -12 : -30;
    const swing = walking ? clamp(track.speed * 10, 3, 10) : 0;
    let d = `M-24 ${y}a24 ${10 + breath} 0 1 0 48 0a24 ${10 + breath} 0 1 0 -48 0`;
    const hx = f * 31, hy = y - 11;
    d += `M${f * 20} ${y - 4}L${hx - f * 4} ${hy + 4}`;
    d += `M${hx + 8} ${hy}a8 8 0 1 0 -16 0a8 8 0 1 0 16 0`;
    d += `M${hx - f * 3} ${hy - 7}l${f * 2} -6l${f * 4} 5`;
    const wag = Math.sin(track.idle * 3) * 4;
    d += `M${-f * 23} ${y - 3}q${-f * 10} -6 ${-f * 13} ${-16 + wag}`;
    for (const [i, x] of [16, 9, -12, -19].entries()) {
      const hip = f * x;
      if (down) {
        d += `M${hip} ${y + 6}l${f * 9} 4`;
      } else {
        const step = Math.sin(track.phase + (i % 2 ? Math.PI : 0) + (i > 1 ? Math.PI / 2 : 0)) * swing;
        d += `M${hip} ${y + 6}L${hip + step} 0`;
      }
    }
    track.petPath.setAttribute("d", d);
    track.labelBase = 4;
  }

  // Keep the last TRAIL_SECONDS of positions and draw them as segments that fade with age.
  updateTrail(track, time) {
    const points = track.points;
    const last = points[points.length - 1];
    let changed = false;
    if (track.present && (!last || Math.hypot(track.x - last.x, track.y - last.y) >= TRAIL_MIN_STEP)) {
      points.push({ x: track.x, y: track.y, time });
      changed = true;
    }
    while (points.length && time - points[0].time > TRAIL_SECONDS) {
      points.shift();
      changed = true;
    }
    if (changed) this.paintTrail(track);
  }

  paintTrail(track) {
    const origin = this.origins.get(track.roomId);
    const points = track.points;
    const n = points.length;
    for (const [i, path] of track.trailPaths.entries()) {
      const from = Math.floor(i * (n - 1) / TRAIL_SEGMENTS);
      const to = Math.floor((i + 1) * (n - 1) / TRAIL_SEGMENTS);
      if (!origin || n < 2 || to <= from) {
        path.removeAttribute("d");
        continue;
      }
      let d = "";
      for (let j = from; j <= to; j++) {
        const p = points[j];
        d += `${j === from ? "M" : "L"}${((origin.x + p.x) * this.scale).toFixed(1)} ${((origin.y + p.y) * this.scale).toFixed(1)}`;
      }
      path.setAttribute("d", d);
    }
  }
}
