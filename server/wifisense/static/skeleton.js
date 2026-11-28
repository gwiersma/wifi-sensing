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

const LEGACY_POSES = { walking: "lopend", standing: "staand", sitting: "zittend", lying: "liggend" };
const POSES = Object.keys(LEGACY_POSES);
const legacyPosture = (key) => Object.hasOwn(LEGACY_POSES, key) ? LEGACY_POSES[key] : key;
const canonicalPosture = (key) => POSES.find((pose) => LEGACY_POSES[pose] === key) ?? key;
const TAU = 2 * Math.PI;
const TRANSITION_SECONDS = 0.6;
const clamp = (value, min, max) => Math.min(Math.max(value, min), max);

function bodyPose(posture, phase, idle, speed) {
  const walking = posture === "walking";
  const seated = posture === "sitting";
  const lying = posture === "lying";
  const breath = Math.sin(idle) * 0.015;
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
  const key = canonicalPosture(posture);
  const current = POSES.includes(key) ? key : "standing";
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
  constructor(layer, scale, personColor, postureLabel) {
    this.layer = layer;
    this.scale = scale;
    this.personColor = personColor;
    this.postureLabel = postureLabel;
    this.tracks = new Map();
    this.origins = new Map();
    this.nextId = 0;
    this.frame = (now) => this.animate(now);
  }

  key(roomId, personId) {
    return JSON.stringify([roomId, personId]);
  }

  symbolId(roomId, personId) {
    return this.tracks.get(this.key(roomId, personId))?.symbolId;
  }

  setLayout(origins) {
    this.origins = origins;
    for (const track of this.tracks.values()) this.place(track);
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
        const title = person.label;
        const detail = `${this.postureLabel(person.posture)} · ${Math.round(person.confidence * 100)}%`;
        if (track.title.textContent !== title) track.title.textContent = title;
        if (track.detail.textContent !== detail) track.detail.textContent = detail;
      }
    }
    if (this.request == null && this.tracks.size) this.request = requestAnimationFrame(this.frame);
  }

  create(roomId, person) {
    const group = skeletonPart(this.layer, "g", "person-skeleton", { opacity: 0 });
    group.style.color = this.personColor(person.id);
    skeletonPart(group, "ellipse", "skeleton-shadow", { rx: 23, ry: 8 });
    const symbolId = `live-pose-${++this.nextId}`;
    const pose = skeletonPart(group, "g", "skeleton-pose", { id: symbolId });
    const bones = skeletonPart(pose, "path", "skeleton-bones");
    const head = skeletonPart(pose, "circle", "skeleton-head", { r: 9 });
    const dots = skeletonPart(pose, "path", "skeleton-joints");
    const title = skeletonPart(group, "text", "tag", { "text-anchor": "middle" });
    const detail = skeletonPart(group, "text", "tag-sub", { "text-anchor": "middle" });
    const weights = poseWeights(person.posture);
    const moving = Math.hypot(person.vx, person.vy) > 0.05;
    const track = {
      roomId, group, bones, dots, head, title, detail, symbolId, weights,
      target: person, posture: person.posture,
      fromWeights: weights, toWeights: weights, blend: 1,
      x: person.x, y: person.y, vx: 0, vy: 0, opacity: 0,
      heading: moving ? Math.atan2(person.vy, person.vx) : 1.05,
      speed: person.speed, phase: 0, idle: this.nextId,
    };
    this.place(track);
    return track;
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
        this.tracks.delete(key);
        continue;
      }
      track.group.setAttribute("opacity", track.opacity);
      this.step(track, dt);
      this.place(track);
      if (this.origins.has(track.roomId)) this.paint(track);
    }
    this.request = this.tracks.size ? requestAnimationFrame(this.frame) : null;
    if (this.request == null) this.previousFrame = null;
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
      const pose = bodyPose(posture, track.phase, track.idle, track.speed);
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
    track.title.setAttribute("y", base + 18);
    track.detail.setAttribute("y", base + 34);
  }
}
