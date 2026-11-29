"use strict";

// 3D "dollhouse" view of the live map: a hand-written projection renderer on
// Canvas 2D. World coordinates are metres (x, y on the floor, z up). The camera
// orbits the vertical axis at a fixed isometric pitch, so projection is a small
// affine map per frame. Floors, shadows and links go down first. Walls, people
// and nodes are sorted back to front, with translucent front walls.
//
// It reuses the live state, the floor/room selection and the pose synthesis of
// the 2D map: people come from `skeletons.tracks` (already eased and animated)
// and joints from bodyPose() in skeleton.js.

const PITCH = 33 * Math.PI / 180;
const PITCH_SIN = Math.sin(PITCH), PITCH_COS = Math.cos(PITCH);
const DEFAULT_YAW = Math.PI / 4;
const FIT_FRACTION = 0.85;
const WALL_THICKNESS = 0.12;               // metres
const WALL_PIECE = 0.5;                    // walls are split so depth sorting stays correct
const SLAB_DEPTH = 0.16;
const TILE = 0.5;                          // floor tile grid in metres
const MIN_ZOOM = 0.35, MAX_ZOOM = 9;
const PET_STANDING = 0.3, PET_LYING = 0.11, PET_SITTING = 0.2;
const LABEL_HEIGHT = 30;
const ROOM_LABEL_FONT = "600 11px system-ui, sans-serif";
const DASH_LINK = [7, 6], DASH_NONE = [];

const JOINTS = ["neck", "nose", "leftEye", "rightEye", "leftEar", "rightEar", "leftShoulder", "rightShoulder",
  "leftElbow", "rightElbow", "leftWrist", "rightWrist", "leftHip", "rightHip", "leftKnee", "rightKnee",
  "leftAnkle", "rightAnkle"];
const JOINT_COUNT = JOINTS.length;
// The sphere covers the facial landmarks.
const HUMAN_BONES = Int8Array.from(BONES.filter(([, b]) => !/Eye|Ear/.test(b))
  .flatMap(([a, b]) => [JOINTS.indexOf(a), JOINTS.indexOf(b)]));
// Pet joints: 0 rump, 1 chest, 2 head, 3 nose, 4 tail tip, 5-8 limb tops (FL, FR, BL, BR), 9-12 paws, 13-14 ears.
const PET_JOINT_COUNT = 15;
const PET_BONES = Int8Array.from([0, 1, 1, 2, 2, 3, 0, 4, 1, 5, 1, 6, 0, 7, 0, 8, 5, 9, 6, 10, 7, 11, 8, 12, 2, 13, 2, 14]);
const MAX_JOINTS = 24;

const byDepth = (a, b) => a.key - b.key;

class Map3D {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.active = false;
    this.want = false;
    this.w = 1; this.h = 1; this.dpr = 1;
    this.yaw = DEFAULT_YAW; this.zoom = 1; this.panX = 0; this.panY = 0;
    this.cos = Math.cos(DEFAULT_YAW); this.sin = Math.sin(DEFAULT_YAW);
    this.cx = 0; this.cy = 0; this.zc = 0;
    this.fitWidth = 4; this.fitHeight = 4;
    this.fitScale = 50; this.sc = 50;
    this.X = 0; this.Y = 0;                       // result of project()
    this.floorKey = "";
    this.rooms = []; this.slabs = []; this.walls = []; this.people = []; this.nodes = []; this.links = [];
    this.items = []; this.floorsInfo = [];
    this.images = new Map();
    this.theme = null; this.themeKey = "";
    this.acc = new Float64Array(MAX_JOINTS * 3);
    this.sx = new Float64Array(MAX_JOINTS); this.sy = new Float64Array(MAX_JOINTS);
    this.roomLabelSlots = new Map();
    this.pointers = new Map();
    this.gesture = null;
    this.raf = null; this.time = 0;
    this.reduceMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
    this.tick = (now) => this.frame(now);
    this.bind();
  }

  // ------------------------------------------------------------ activation
  // Called from render(): decide whether the 3D view shows, then rebuild the scene.
  sync(st) {
    if (!this.started) { this.started = true; $("#wall-height").value = pref("wall3d", "1"); }
    this.want = pref("map3d", "0") === "1";
    const locked = roomEd.active || !!ui.editing || !!planEd.mode || floorNodeEditing() || roomEd.drawingRoom;
    const on = this.want && !locked;
    $("#view-2d").setAttribute("aria-pressed", String(!on));
    $("#view-3d").setAttribute("aria-pressed", String(on));
    const toggle = $("#view-3d");
    toggle.disabled = locked;
    toggle.title = locked ? t("view3dLocked") : "";
    $("#wall-height").hidden = !on;
    if (on !== this.active) this.setActive(on);
    if (on) this.update(st);
  }

  setActive(on) {
    this.active = on;
    this.canvas.hidden = !on;
    plan.parentElement.classList.toggle("mode-3d", on);
    plan.closest(".plan-wrap").classList.toggle("view-3d", on);
    skeletons.headless = on;
    if (!on) {
      this.pointers.clear();
      this.gesture = null;
      if (this.raf != null) cancelAnimationFrame(this.raf);
      this.raf = null;
      return;
    }
    this.resize();
    this.raf = requestAnimationFrame(this.tick);
  }

  setWant(on) {
    setPref("map3d", on ? "1" : "0");
    if (ui.state) render();
  }

  // ------------------------------------------------------------------ theme
  readTheme() {
    const root = document.documentElement;
    const key = `${root.dataset.theme ?? ""}|${matchMedia("(prefers-color-scheme: dark)").matches}`;
    if (key === this.themeKey && this.theme) return;
    this.themeKey = key;
    const cs = getComputedStyle(root);
    const v = (name) => cs.getPropertyValue(name).trim();
    this.theme = {
      bg: v("--d3-bg"), wallX: v("--d3-wall-x"), wallY: v("--d3-wall-y"), wallTop: v("--d3-wall-top"),
      slab: v("--d3-slab"), ink: v("--ink"), muted: v("--muted"), accent: v("--accent"), bad: v("--bad"),
      low: v("--low"), high: v("--high"), panel: v("--panel"),
      rc: Array.from({ length: ROOM_COLORS }, (_, i) => v(`--rc-${i}`) || "#888"),
    };
  }

  // ------------------------------------------------------------------ scene
  update(st) {
    this.readTheme();
    const all = ui.floor === "__all";
    const floors = all ? [...st.floors].sort((a, b) => a.level - b.level) : [selectedFloor()].filter(Boolean);
    const groups = floors.map((floor) => ({ floor, rooms: st.rooms.filter((r) => r.floor === floor.name) }))
      .filter((g) => g.rooms.length);
    if (!groups.length && !all) groups.push({ floor: null, rooms: visibleRooms() });

    // The floor stack uses a shared footprint to keep floors apart while orbiting.
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const grow = (x, y) => { x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y); };
    for (const g of groups) {
      for (const r of g.rooms) for (const b of localBoxes(r)) { grow(r.plan_x + b.x, r.plan_y + b.y); grow(r.plan_x + b.x + b.width, r.plan_y + b.y + b.depth); }
      for (const n of g.floor ? floorNodesOf(g.floor) : []) grow(n.x, n.y);
    }
    if (!Number.isFinite(x0)) { x0 = y0 = 0; x1 = y1 = 4; }
    const radius = Math.max(1.5, Math.hypot(x1 - x0, y1 - y0) / 2 + 0.3);
    const gap = groups.length > 1 ? 2 * radius * Math.tan(PITCH) + 2.2 : 0;
    const floorKey = `${ui.floor}|${groups.length}`;
    if (floorKey !== this.floorKey) {
      this.floorKey = floorKey;
      this.zoom = 1; this.panX = this.panY = 0;
      this.roomLabelSlots.clear();
    }

    const showNodes = $("#opt-nodes").checked, showLinks = $("#opt-links").checked;
    const showHeat = $("#opt-heat").checked;
    const showZones = $("#opt-zones").checked, showPrivacy = $("#opt-privacy").checked;
    const wallH = Number($("#wall-height").value) || 1;
    const linkScore = new Map(st.links.map((l) => [`${l.tx}>${l.rx}`, l]));
    const online = st.online || {};
    const rooms = [], slabs = [], walls = [], nodes = [], links = [], infos = [];
    const roomById = new Map();

    for (const [gi, g] of groups.entries()) {
      const zOff = gi * gap;
      const segs = [];
      let fx0 = Infinity, fy1 = -Infinity;
      for (const r of g.rooms) {
        const boxes = localBoxes(r).map((b) => ({ x0: r.plan_x + b.x, y0: r.plan_y + b.y, x1: r.plan_x + b.x + b.width, y1: r.plan_y + b.y + b.depth }));
        const big = boxes.reduce((m, b) => (b.x1 - b.x0) * (b.y1 - b.y0) > (m.x1 - m.x0) * (m.y1 - m.y0) ? b : m, boxes[0]);
        const clip = (z) => {
          const x = Math.max(0, z.x), y = Math.max(0, z.y);
          const w = Math.min(r.width, z.x + z.width) - x, d = Math.min(r.depth, z.y + z.depth) - y;
          return w > 0 && d > 0 ? { x0: r.plan_x + x, y0: r.plan_y + y, x1: r.plan_x + x + w, y1: r.plan_y + y + d } : null;
        };
        this.ctx.font = ROOM_LABEL_FONT;
        const room = {
          id: r.id, name: r.name, zOff, boxes, color: this.theme.rc[roomColorIndex(st.rooms, r.id)],
          selected: ui.room === r.id, plan_x: r.plan_x, plan_y: r.plan_y,
          labelBox: big, labelWidth: this.ctx.measureText(r.name).width + 4,
          // renderPlan() has already painted the current live image into this canvas.
          heat: showHeat && r.image ? ui.heatCache.get(r.id) : null, width: r.width, depth: r.depth,
          zones: showZones ? roomZones(r, "zones").map((z) => ({ ...clip(z), name: z.name, occupied: !!z.occupied })).filter((z) => z.x0 != null) : [],
          privacy: showPrivacy ? effectiveExclusions(r).map(clip).filter(Boolean) : [],
          fall: r.possible_fall && r.fall ? { x: r.plan_x + r.fall.x, y: r.plan_y + r.fall.y } : null,
          presence: r.presence,
        };
        // Occupied without a position (2 nodes, someone still): say so on the floor label.
        const unlocated = unlocatedCount(r);
        room.label = unlocated ? `${r.name} · ${unlocated} · ${t("positionUnknown")}` : r.name;
        room.labelWidth = this.ctx.measureText(room.label).width + 4;
        rooms.push(room);
        roomById.set(r.id, room);
        for (const b of boxes) { slabs.push({ b, room }); fx0 = Math.min(fx0, b.x0); fy1 = Math.max(fy1, b.y1); }
        for (const [a, b, c, d] of shapePaths(localBoxes(r)).segments) {
          segs.push([a + r.plan_x * S, b + r.plan_y * S, c + r.plan_x * S, d + r.plan_y * S]);
        }
        if (showNodes) {
          for (const n of ui.editing === r.id ? ui.editNodes : r.nodes) {
            nodes.push({ kind: 2, key: 0, x: r.plan_x + n.x, y: r.plan_y + n.y, z: zOff + n.z, zf: zOff, cls: nodeClass(n.z), off: online[n.mac] === false, floor: false });
          }
        }
        if (showLinks) {
          const pos = new Map(r.nodes.map((n) => [n.mac, n]));
          const excluded = new Set(r.excluded_links ?? []);
          for (const key of r.links) {
            if (excluded.has(key)) continue;
            const [tx, rx] = key.split(">");
            const a = pos.get(tx), b = pos.get(rx), l = linkScore.get(key);
            if (!a || !b || !l) continue;
            links.push({ ax: r.plan_x + a.x, ay: r.plan_y + a.y, az: zOff + a.z, bx: r.plan_x + b.x, by: r.plan_y + b.y, bz: zOff + b.z, s: Math.min((l.score ?? 0) / 6, 1) });
          }
        }
      }
      if (g.floor) {
        const fnodes = floorNodesOf(g.floor);
        if (showNodes) {
          for (const n of fnodes) {
            nodes.push({ kind: 2, key: 0, x: n.x, y: n.y, z: zOff + n.z, zf: zOff, cls: nodeClass(n.z), off: online[n.mac] === false, floor: true });
          }
        }
        if (showLinks && fnodes.length) {
          const pos = new Map(fnodes.map((n) => [n.mac.toLowerCase(), n]));
          for (const l of st.links) {
            const a = pos.get(l.tx.toLowerCase()), b = pos.get(l.rx.toLowerCase());
            if (a && b) links.push({ ax: a.x, ay: a.y, az: zOff + a.z, bx: b.x, by: b.y, bz: zOff + b.z, s: Math.min((l.score ?? 0) / 6, 1) });
          }
        }
        const url = hasPlanImage(g.floor) && !all && floorPlanShown(g.floor) ? floorPlanUrl(g.floor) : null;
        infos.push({ name: all ? g.floor.name : "", x: fx0, y: fy1, zOff, plan: url ? { url, p: g.floor.plan } : null });
      }
      // One wall per shared line: merge in SVG units, then cut into pieces.
      for (const [a, b, c, d] of mergeWallSegments(segs)) {
        const ax = a / S, ay = b / S, bx = c / S, by = d / S;
        const horizontal = ay === by;
        const len = horizontal ? bx - ax : by - ay;
        const n = Math.max(1, Math.round(len / WALL_PIECE));
        const half = WALL_THICKNESS / 2;
        for (let i = 0; i < n; i++) {
          const s0 = (horizontal ? ax : ay) + len * i / n - (i === 0 ? half : 0);
          const s1 = (horizontal ? ax : ay) + len * (i + 1) / n + (i === n - 1 ? half : 0);
          const box = horizontal
            ? { x0: s0, x1: s1, y0: ay - half, y1: ay + half }
            : { x0: ax - half, x1: ax + half, y0: s0, y1: s1 };
          walls.push({ ...box, kind: 0, key: 0, zOff, h: wallH, horizontal, start: i === 0, end: i === n - 1 });
        }
      }
    }

    // People come from the 2D map's eased tracks, so both views always agree.
    const people = [];
    for (const tr of skeletons.tracks.values()) {
      const room = roomById.get(tr.roomId);
      if (!room) continue;
      const person = tr.target;
      const title = personLabel(person), detail = personDetail(person);
      const ctx = this.ctx;
      ctx.font = "600 11px system-ui, sans-serif";
      const tw = ctx.measureText(title).width;
      ctx.font = "10px system-ui, sans-serif";
      const dw = ctx.measureText(detail).width;
      people.push({
        kind: 1, key: 0, tr, room, color: color(person.id), title, detail, lw: Math.max(tw, dw) + 14,
        pet: tr.body === "pet", child: tr.body === "child", dim: tr.dim ? 0.45 : 1,
      });
    }
    this.rooms = rooms; this.slabs = slabs; this.walls = walls; this.nodes = nodes; this.links = links;
    this.people = people; this.floorsInfo = infos;
    this.items = [...walls, ...people, ...nodes];
    for (const id of this.roomLabelSlots.keys()) if (!roomById.has(id)) this.roomLabelSlots.delete(id);
    this.setFitBounds(x0, y0, x1, y1);
    for (const info of infos) if (info.plan) this.image(info.plan.url);
  }

  image(url) {
    let img = this.images.get(url);
    if (!img) {
      img = new Image();
      img.src = url;
      this.images.set(url, img);
    }
    return img;
  }

  // Measure the geometry in the default camera basis, in projected metres.
  setFitBounds(x0, y0, x1, y1) {
    const c = Math.cos(DEFAULT_YAW), s = Math.sin(DEFAULT_YAW);
    this.cx = (x0 + x1) / 2;
    this.cy = (y0 + y1) / 2;
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    const point = (x, y, z) => {
      const dx = x - this.cx, dy = y - this.cy;
      const u = dx * c - dy * s, v = (dx * s + dy * c) * PITCH_SIN - z * PITCH_COS;
      left = Math.min(left, u); right = Math.max(right, u);
      top = Math.min(top, v); bottom = Math.max(bottom, v);
    };
    const box = (b, low, high) => {
      for (const x of [b.x0, b.x1]) for (const y of [b.y0, b.y1]) {
        point(x, y, low);
        point(x, y, high);
      }
    };
    for (const { b, room } of this.slabs) box(b, room.zOff - SLAB_DEPTH, room.zOff);
    for (const wall of this.walls) box(wall, wall.zOff, wall.zOff + wall.h);
    for (const n of this.nodes) { point(n.x, n.y, n.zf); point(n.x, n.y, n.z); }
    for (const l of this.links) { point(l.ax, l.ay, l.az); point(l.bx, l.by, l.bz); }
    if (!Number.isFinite(left)) box({ x0, y0, x1, y1 }, -SLAB_DEPTH, 0);

    // Turn the projected midpoint back into an orbit pivot.
    const u = (left + right) / 2;
    this.cx += u * c; this.cy -= u * s;
    this.zc = -(top + bottom) / (2 * PITCH_COS);
    this.fitWidth = Math.max(0.1, right - left);
    this.fitHeight = Math.max(0.1, bottom - top);
    this.fitScale = this.computeFit();
  }

  computeFit() {
    return FIT_FRACTION * Math.min(this.w / this.fitWidth, this.h / this.fitHeight);
  }

  // ---------------------------------------------------------------- camera
  resize() {
    this.dpr = Math.min(window.devicePixelRatio || 1, 2);
    this.w = this.canvas.clientWidth || 1;
    this.h = this.canvas.clientHeight || 1;
    this.canvas.width = Math.round(this.w * this.dpr);
    this.canvas.height = Math.round(this.h * this.dpr);
    this.fitScale = this.computeFit();
  }

  fit() { this.yaw = DEFAULT_YAW; this.zoom = 1; this.panX = this.panY = 0; }

  zoomBy(factor, px = this.w / 2, py = this.h / 2) {
    const zoom = clamp(this.zoom * factor, MIN_ZOOM, MAX_ZOOM);
    const k = zoom / this.zoom;
    // Keep the point under the cursor in place.
    this.panX = (px - this.w / 2) - ((px - this.w / 2) - this.panX) * k;
    this.panY = (py - this.h / 2) - ((py - this.h / 2) - this.panY) * k;
    this.zoom = zoom;
  }

  control(id) {
    if (id === "map-zoom-in") this.zoomBy(1.4);
    else if (id === "map-zoom-out") this.zoomBy(1 / 1.4);
    else if (id === "map-fit") this.fit();
  }

  // Project a world point into this.X / this.Y (CSS pixels).
  project(x, y, z) {
    const dx = x - this.cx, dy = y - this.cy;
    this.X = this.w / 2 + this.panX + (dx * this.cos - dy * this.sin) * this.sc;
    this.Y = this.h / 2 + this.panY + ((dx * this.sin + dy * this.cos) * PITCH_SIN - (z - this.zc) * PITCH_COS) * this.sc;
  }

  depth(x, y) { return (x - this.cx) * this.sin + (y - this.cy) * this.cos; }

  // Floor point under a screen position, for a floor at height z.
  unproject(px, py, z) {
    const rx = (px - this.w / 2 - this.panX) / this.sc;
    const ry = ((py - this.h / 2 - this.panY) / this.sc + (z - this.zc) * PITCH_COS) / PITCH_SIN;
    this.X = this.cx + rx * this.cos + ry * this.sin;
    this.Y = this.cy - rx * this.sin + ry * this.cos;
  }

  // ----------------------------------------------------------------- input
  bind() {
    const c = this.canvas;
    new ResizeObserver(() => { if (this.active) this.resize(); }).observe(c);
    c.addEventListener("pointerdown", (e) => this.down(e));
    c.addEventListener("pointermove", (e) => this.move(e));
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) c.addEventListener(type, (e) => this.up(e));
    c.addEventListener("contextmenu", (e) => e.preventDefault());
    c.addEventListener("dblclick", () => this.fit());
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      const lines = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
      const b = c.getBoundingClientRect();
      this.zoomBy(Math.exp(-e.deltaY * lines * 0.0015), e.clientX - b.left, e.clientY - b.top);
    }, { passive: false });
    c.addEventListener("keydown", (e) => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (step) this.yaw += step * Math.PI / 4;
      else if (e.key === "+" || e.key === "=") this.zoomBy(1.2);
      else if (e.key === "-") this.zoomBy(1 / 1.2);
      else if (e.key === "0") this.fit();
      else return;
      e.preventDefault();
    });
    const q = (id) => document.querySelector(id);   // app.js ($, pref) loads after this file
    q("#view-2d").addEventListener("click", () => this.setWant(false));
    q("#view-3d").addEventListener("click", () => this.setWant(true));
    q("#wall-height").addEventListener("change", (e) => { setPref("wall3d", e.target.value); if (ui.state) this.update(ui.state); });
  }

  down(e) {
    if (e.pointerType === "mouse" && ![0, 1, 2].includes(e.button)) return;
    this.canvas.focus({ preventScroll: true });
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    try { this.canvas.setPointerCapture(e.pointerId); } catch { /* The pointer is already gone. */ }
    const pan = e.button === 1 || e.button === 2 || e.shiftKey;
    this.gesture = this.pointers.size > 1
      ? { kind: "pinch", moved: true }
      : { kind: pan ? "pan" : "orbit", x0: e.clientX, y0: e.clientY, moved: false };
    this.canvas.classList.add("dragging");
  }

  move(e) {
    const p = this.pointers.get(e.pointerId), g = this.gesture;
    if (!p || !g) return;
    if (g.kind === "pinch" && this.pointers.size >= 2) {
      let ox = 0, oy = 0, nx = 0, ny = 0, od = 0, nd = 0, i = 0, fx = 0, fy = 0, sx = 0, sy = 0;
      for (const [id, q] of this.pointers) {
        const cur = id === e.pointerId ? { x: e.clientX, y: e.clientY } : q;
        if (i === 0) { fx = q.x; fy = q.y; sx = cur.x; sy = cur.y; } else {
          od = Math.hypot(q.x - fx, q.y - fy);
          nd = Math.hypot(cur.x - sx, cur.y - sy);
          ox = (q.x + fx) / 2; oy = (q.y + fy) / 2; nx = (cur.x + sx) / 2; ny = (cur.y + sy) / 2;
        }
        i++;
      }
      const b = this.canvas.getBoundingClientRect();
      if (od > 0) this.zoomBy(nd / od, nx - b.left, ny - b.top);
      this.panX += nx - ox; this.panY += ny - oy;
      p.x = e.clientX; p.y = e.clientY;
      return;
    }
    const dx = e.clientX - p.x, dy = e.clientY - p.y;
    if (!g.moved && Math.hypot(e.clientX - g.x0, e.clientY - g.y0) < TAP_SLOP) return;
    g.moved = true;
    p.x = e.clientX; p.y = e.clientY;
    if (g.kind === "orbit") this.yaw += dx * 0.009;
    else { this.panX += dx; this.panY += dy; }
  }

  up(e) {
    if (!this.pointers.delete(e.pointerId)) return;
    const g = this.gesture;
    if (this.pointers.size === 1 && g?.kind === "pinch") {
      const [[, q]] = this.pointers;
      this.gesture = { kind: "orbit", x0: q.x, y0: q.y, moved: true };
      return;
    }
    if (this.pointers.size) return;
    this.gesture = null;
    this.canvas.classList.remove("dragging");
    if (g && !g.moved && e.type === "pointerup" && g.kind !== "pinch") this.tap(e);
  }

  // A tap selects the room under the finger and opens its sheet, like the 2D map.
  tap(e) {
    const b = this.canvas.getBoundingClientRect();
    let hit = null;
    for (const room of this.rooms) {
      this.unproject(e.clientX - b.left, e.clientY - b.top, room.zOff);
      if (room.boxes.some((q) => this.X >= q.x0 && this.X <= q.x1 && this.Y >= q.y0 && this.Y <= q.y1)) hit = room;
    }
    if (hit) selectEditRoom(hit.id);
    ui.sheet = hit?.id ?? null;
    render();
  }

  // ------------------------------------------------------------------ draw
  frame(now) {
    this.raf = null;
    if (!this.active) return;
    this.time = now / 1000;
    this.draw();
    this.raf = requestAnimationFrame(this.tick);
  }

  // Fill a quad given by four projected world corners.
  quad(ax, ay, az, bx, by, bz, cx, cy, cz, dx, dy, dz) {
    const ctx = this.ctx;
    ctx.beginPath();
    this.project(ax, ay, az); ctx.moveTo(this.X, this.Y);
    this.project(bx, by, bz); ctx.lineTo(this.X, this.Y);
    this.project(cx, cy, cz); ctx.lineTo(this.X, this.Y);
    this.project(dx, dy, dz); ctx.lineTo(this.X, this.Y);
    ctx.closePath();
  }

  // Box faces that point at the camera: the two side faces and optionally the top.
  prism(x0, y0, x1, y1, zb, zt, top, sideX, sideY, seam) {
    const ctx = this.ctx, s = this.sin, c = this.cos;
    const paint = (color) => {
      ctx.fillStyle = color;
      ctx.fill();
      if (seam) { ctx.strokeStyle = color; ctx.lineWidth = 0.8; ctx.stroke(); }
    };
    if (sideX) {
      const x = s > 0 ? x1 : x0;
      if (Math.abs(s) > 1e-3) { this.quad(x, y0, zb, x, y1, zb, x, y1, zt, x, y0, zt); paint(sideX); }
    }
    if (sideY) {
      const y = c > 0 ? y1 : y0;
      if (Math.abs(c) > 1e-3) { this.quad(x0, y, zb, x1, y, zb, x1, y, zt, x0, y, zt); paint(sideY); }
    }
    if (top) { this.quad(x0, y0, zt, x1, y0, zt, x1, y1, zt, x0, y1, zt); paint(top); }
  }

  draw() {
    const ctx = this.ctx, th = this.theme;
    if (!th) return;
    this.cos = Math.cos(this.yaw); this.sin = Math.sin(this.yaw);
    this.sc = this.fitScale * this.zoom;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.globalAlpha = 1;
    ctx.fillStyle = th.bg;
    ctx.fillRect(0, 0, this.w, this.h);
    ctx.lineJoin = "round"; ctx.lineCap = "round";

    this.drawSlabs();
    for (const info of this.floorsInfo) if (info.plan) this.drawPlanImage(info);
    for (const room of this.rooms) if (room.heat) this.drawHeat(room);
    this.drawFloorMarks();
    this.drawGroundShadows();
    this.drawLinks();

    const items = this.items;
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      const depth = it.kind === 0 ? this.depth((it.x0 + it.x1) / 2, (it.y0 + it.y1) / 2)
        : it.kind === 1 ? this.depth(it.room.plan_x + it.tr.x, it.room.plan_y + it.tr.y)
          : this.depth(it.x, it.y);
      const floor = it.kind === 1 ? it.room.zOff : it.kind === 0 ? it.zOff : it.zf;
      it.key = floor * PITCH_SIN + depth * PITCH_COS;
    }
    items.sort(byDepth);
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (it.kind === 0) this.drawWall(it);
      else if (it.kind === 1) this.drawPerson(it);
      else this.drawNode(it);
    }
    this.drawLabels();
  }

  drawSlabs() {
    const ctx = this.ctx, th = this.theme, slabs = this.slabs;
    ctx.globalAlpha = 1;
    // Edges first so neighbouring rooms never cover each other's tops.
    for (let i = 0; i < slabs.length; i++) {
      const { b, room } = slabs[i];
      this.prism(b.x0, b.y0, b.x1, b.y1, room.zOff - SLAB_DEPTH, room.zOff, null, th.slab, th.slab, true);
    }
    for (let i = 0; i < slabs.length; i++) {
      const { b, room } = slabs[i], z = room.zOff;
      this.quad(b.x0, b.y0, z, b.x1, b.y0, z, b.x1, b.y1, z, b.x0, b.y1, z);
      ctx.fillStyle = room.color;
      ctx.fill();
      if (room.presence) {      // same glow as the 2D map's occupied rooms
        ctx.globalAlpha = 0.22; ctx.fillStyle = th.accent; ctx.fill(); ctx.globalAlpha = 1;
      }
      // Subtle tile grid.
      ctx.beginPath();
      for (let x = b.x0 + TILE; x < b.x1 - 1e-6; x += TILE) {
        this.project(x, b.y0, z); ctx.moveTo(this.X, this.Y);
        this.project(x, b.y1, z); ctx.lineTo(this.X, this.Y);
      }
      for (let y = b.y0 + TILE; y < b.y1 - 1e-6; y += TILE) {
        this.project(b.x0, y, z); ctx.moveTo(this.X, this.Y);
        this.project(b.x1, y, z); ctx.lineTo(this.X, this.Y);
      }
      ctx.globalAlpha = 0.13; ctx.strokeStyle = th.ink; ctx.lineWidth = 1; ctx.stroke(); ctx.globalAlpha = 1;
    }
  }

  drawHeat(room) {
    const ctx = this.ctx, c = this.cos * this.sc, s = this.sin * this.sc;
    this.project(room.plan_x, room.plan_y, room.zOff);
    ctx.save();
    ctx.transform(c, s * PITCH_SIN, -s, c * PITCH_SIN, this.X, this.Y);
    ctx.beginPath();
    for (const b of room.boxes) ctx.rect(b.x0 - room.plan_x, b.y0 - room.plan_y, b.x1 - b.x0, b.y1 - b.y0);
    ctx.clip();
    ctx.globalAlpha = 0.35;
    ctx.drawImage(room.heat, 0, 0, room.width, room.depth);
    ctx.restore();
  }

  drawPlanImage(info) {
    const img = this.images.get(info.plan.url), p = info.plan.p;
    if (!img?.complete || !img.naturalWidth) return;
    const ctx = this.ctx, k = p.scale_m_per_px * this.sc, a = p.rotation_deg * Math.PI / 180;
    const cr = Math.cos(a), sr = Math.sin(a), c = this.cos, s = this.sin;
    // image pixel → floor metres (rotate, scale, translate) → screen.
    const m00 = c * cr + (-s) * sr, m01 = c * -sr + -s * cr;
    const m10 = PITCH_SIN * (s * cr + c * sr), m11 = PITCH_SIN * (s * -sr + c * cr);
    this.project(p.x0, p.y0, info.zOff);
    ctx.save();
    ctx.transform(m00 * k, m10 * k, m01 * k, m11 * k, this.X, this.Y);
    ctx.globalAlpha = planEd.opacity ?? p.opacity ?? 0.5;
    ctx.drawImage(img, 0, 0);
    ctx.restore();
  }

  // Zones, privacy zones, the selected outline, and fall pulses.
  drawFloorMarks() {
    const ctx = this.ctx, th = this.theme;
    const pulse = this.reduceMotion ? 0.5 : 0.5 + 0.5 * Math.sin(this.time * 4);
    for (const room of this.rooms) {
      const z = room.zOff;
      for (const q of room.zones) {
        this.quad(q.x0, q.y0, z, q.x1, q.y0, z, q.x1, q.y1, z, q.x0, q.y1, z);
        ctx.globalAlpha = q.occupied ? 0.4 : 0.2;
        ctx.fillStyle = q.occupied ? th.accent : th.low;
        ctx.fill();
        ctx.globalAlpha = 0.8; ctx.strokeStyle = q.occupied ? th.accent : th.low; ctx.lineWidth = 1.2; ctx.stroke();
      }
      for (const q of room.privacy) this.hatch(q, z);
      if (room.selected) {
        ctx.globalAlpha = 0.95; ctx.strokeStyle = th.accent; ctx.lineWidth = 2;
        for (const b of room.boxes) {
          this.quad(b.x0, b.y0, z, b.x1, b.y0, z, b.x1, b.y1, z, b.x0, b.y1, z);
          ctx.stroke();
        }
      }
      if (room.fall) {
        this.project(room.fall.x, room.fall.y, z);
        ctx.globalAlpha = 0.25 + 0.5 * pulse; ctx.strokeStyle = th.bad; ctx.fillStyle = th.bad; ctx.lineWidth = 2.5;
        const r = this.sc * (0.35 + 0.35 * pulse);
        ctx.beginPath(); ctx.ellipse(this.X, this.Y, r, r * PITCH_SIN, 0, 0, TAU); ctx.fill(); ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
  }

  // Privacy zones: tinted and hatched on the floor.
  hatch(q, z) {
    const ctx = this.ctx, th = this.theme;
    this.quad(q.x0, q.y0, z, q.x1, q.y0, z, q.x1, q.y1, z, q.x0, q.y1, z);
    ctx.globalAlpha = 0.16; ctx.fillStyle = th.bad; ctx.fill();
    ctx.save();
    ctx.clip();
    ctx.beginPath();
    for (let u = Math.ceil(q.x0 + q.y0); u < q.x1 + q.y1; u += 0.3) {
      this.project(u - q.y0, q.y0, z); ctx.moveTo(this.X, this.Y);
      this.project(u - q.y1, q.y1, z); ctx.lineTo(this.X, this.Y);
    }
    ctx.globalAlpha = 0.55; ctx.strokeStyle = th.bad; ctx.lineWidth = 1; ctx.stroke();
    ctx.restore();
  }

  drawWall(w) {
    const th = this.theme, ctx = this.ctx;
    // Walls near the camera are see-through so people behind them stay visible.
    const front = this.depth((w.x0 + w.x1) / 2, (w.y0 + w.y1) / 2) > 0.2;
    // Only draw an end face at the end of a wall, where the cut is visible.
    const cap = (w.horizontal ? this.sin : this.cos) > 0 ? w.end : w.start;
    const sideX = !w.horizontal || cap ? th.wallX : null;
    const sideY = w.horizontal || cap ? th.wallY : null;
    ctx.globalAlpha = front ? 0.48 : 1;
    this.prism(w.x0, w.y0, w.x1, w.y1, w.zOff, w.zOff + w.h, null, sideX, sideY, true);
    ctx.globalAlpha = 1;
    this.prism(w.x0, w.y0, w.x1, w.y1, w.zOff, w.zOff + w.h, th.wallTop, null, null, true);
  }

  drawGroundShadows() {
    for (const p of this.people) {
      if (p.tr.opacity <= 0.01) continue;
      const size = p.pet ? 0.36 : p.child ? 0.44 * CHILD_SCALE : 0.44;
      this.project(p.room.plan_x + p.tr.x, p.room.plan_y + p.tr.y, p.room.zOff);
      this.drawGroundShadow(size * this.sc, p.tr.opacity * 0.44);
    }
    for (const n of this.nodes) {
      this.project(n.x, n.y, n.zf);
      this.drawGroundShadow(Math.max(4, 0.15 * this.sc), 0.45);
    }
  }

  drawGroundShadow(radius, opacity) {
    const ctx = this.ctx;
    ctx.save();
    ctx.translate(this.X, this.Y);
    ctx.scale(radius, radius * PITCH_SIN);
    const shade = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
    shade.addColorStop(0, "rgba(0,0,0,1)");
    shade.addColorStop(1, "rgba(0,0,0,0)");
    ctx.globalAlpha = opacity;
    ctx.fillStyle = shade;
    ctx.fillRect(-1, -1, 2, 2);
    ctx.restore();
  }

  drawNode(n) {
    const ctx = this.ctx, th = this.theme;
    const base = n.off ? th.bad : n.cls === "low" ? th.low : n.cls === "high" ? th.high : th.muted;
    this.project(n.x, n.y, n.zf);
    const fx = this.X, fy = this.Y;
    this.project(n.x, n.y, n.z);
    ctx.globalAlpha = 0.5; ctx.strokeStyle = base; ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.moveTo(fx, fy); ctx.lineTo(this.X, this.Y); ctx.stroke();
    const r = clamp(0.075 * this.sc, 3, 13);
    const glow = ctx.createRadialGradient(this.X, this.Y, r / 2, this.X, this.Y, r * 3);
    glow.addColorStop(0, base);
    glow.addColorStop(1, "transparent");
    ctx.fillStyle = glow;
    ctx.globalAlpha = 0.48; ctx.beginPath(); ctx.arc(this.X, this.Y, r * 3, 0, TAU); ctx.fill();
    ctx.fillStyle = base;
    ctx.globalAlpha = 1; ctx.beginPath();
    if (n.floor) { ctx.moveTo(this.X, this.Y - r); ctx.lineTo(this.X + r, this.Y); ctx.lineTo(this.X, this.Y + r); ctx.lineTo(this.X - r, this.Y); ctx.closePath(); } else ctx.arc(this.X, this.Y, r, 0, TAU);
    ctx.fill();
    ctx.strokeStyle = th.panel; ctx.lineWidth = 1.5; ctx.stroke();
    ctx.globalAlpha = 1;
  }

  drawLinks() {
    const ctx = this.ctx, th = this.theme, links = this.links;
    if (!links.length) return;
    ctx.setLineDash(DASH_LINK);
    for (let i = 0; i < links.length; i++) {
      const l = links[i];
      ctx.globalAlpha = 0.12 + 0.75 * l.s;
      ctx.strokeStyle = l.s > 0.15 ? th.accent : th.muted;
      ctx.lineWidth = 1 + 2.5 * l.s;
      ctx.beginPath();
      this.project(l.ax, l.ay, l.az); ctx.moveTo(this.X, this.Y);
      this.project(l.bx, l.by, l.bz); ctx.lineTo(this.X, this.Y);
      ctx.stroke();
    }
    ctx.setLineDash(DASH_NONE);
    ctx.globalAlpha = 1;
  }

  // ---------------------------------------------------------------- people
  // Blend the pose weights like the 2D skeleton, into this.acc (lateral, forward, height).
  humanJoints(tr) {
    const acc = this.acc;
    acc.fill(0, 0, JOINT_COUNT * 3);
    const breath = Math.sin(tr.breath) * tr.breathAmount;
    for (let p = 0; p < POSES.length; p++) {
      const weight = tr.weights[p];
      if (weight === 0) continue;
      const pose = bodyPose(POSES[p], tr.phase, tr.idle, tr.speed, breath);
      for (let j = 0; j < JOINT_COUNT; j++) {
        const a = pose[JOINTS[j]];
        acc[j * 3] += a[0] * weight; acc[j * 3 + 1] += a[1] * weight; acc[j * 3 + 2] += a[2] * weight;
      }
    }
  }

  // A four-legged figure: body, head, tail and four legs that trot while walking.
  petJoints(tr) {
    const acc = this.acc, posture = tr.posture;
    const down = posture === "lying", sit = posture === "sitting", walking = posture === "walking";
    const back = (down ? PET_LYING : sit ? PET_SITTING : PET_STANDING) + Math.sin(tr.breath) * tr.breathAmount * 0.6;
    const L = 0.22, swing = walking ? clamp(tr.speed * 0.14, 0.04, 0.12) : 0;
    const wag = Math.sin(tr.idle * 3) * 0.05;
    const set = (j, lat, fwd, h) => { acc[j * 3] = lat; acc[j * 3 + 1] = fwd; acc[j * 3 + 2] = h; };
    set(0, 0, -L, sit ? back - 0.05 : back);
    set(1, 0, L, back);
    set(2, 0, L + 0.13, back + (down ? 0.03 : 0.11));
    set(3, 0, L + 0.22, back + (down ? 0.02 : 0.07));
    set(4, wag, -L - 0.17, back + (down ? 0.03 : 0.12));
    set(13, -0.04, L + 0.1, back + (down ? 0.07 : 0.17)); set(14, 0.04, L + 0.1, back + (down ? 0.07 : 0.17));
    for (let i = 0; i < 4; i++) {
      const front = i < 2, side = i % 2 ? 0.1 : -0.1;
      const fwd = front ? L - 0.02 : -L + 0.03;
      const phase = tr.phase + (i % 2 ? Math.PI : 0) + (front ? 0 : Math.PI);
      set(5 + i, side, fwd, sit && !front ? back - 0.05 : back);
      if (down || (sit && !front)) set(9 + i, side * 1.4, fwd + (down ? 0.07 : 0.1), 0.02);
      else set(9 + i, side, fwd + Math.sin(phase) * swing, Math.max(0, Math.cos(phase)) * swing * 0.5);
    }
  }

  drawPerson(p) {
    const tr = p.tr, ctx = this.ctx, th = this.theme;
    if (tr.opacity <= 0.01) return;
    const room = p.room, z = room.zOff;
    const px = room.plan_x + tr.x, py = room.plan_y + tr.y;
    const sinH = Math.sin(tr.heading), cosH = Math.cos(tr.heading);
    const pet = p.pet, k = p.child ? CHILD_SCALE : 1;
    if (pet) this.petJoints(tr); else this.humanJoints(tr);
    const n = pet ? PET_JOINT_COUNT : JOINT_COUNT, acc = this.acc;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let j = 0; j < n; j++) {
      const lat = acc[j * 3] * k, fwd = acc[j * 3 + 1] * k, h = acc[j * 3 + 2] * k;
      this.project(px + lat * sinH + fwd * cosH, py + fwd * sinH - lat * cosH, z + h);
      this.sx[j] = this.X; this.sy[j] = this.Y;
      x0 = Math.min(x0, this.X); y0 = Math.min(y0, this.Y);
      x1 = Math.max(x1, this.X); y1 = Math.max(y1, this.Y);
    }
    if (tr.fallState) {
      this.project(px, py, z);
      const pulse = this.reduceMotion ? 0.5 : 0.5 + 0.5 * Math.sin(this.time * 4.5);
      const confirmed = tr.fallState === "confirmed";
      ctx.globalAlpha = tr.opacity * (confirmed ? 0.9 : 0.2 + 0.7 * pulse);
      ctx.strokeStyle = confirmed ? th.bad : p.color; ctx.lineWidth = 3;
      const radius = (pet ? 0.3 : 0.38) * k * this.sc;
      const r = radius * (1.1 + (confirmed ? 0 : 0.35 * pulse));
      ctx.beginPath(); ctx.ellipse(this.X, this.Y, r, r * PITCH_SIN, 0, 0, TAU); ctx.stroke();
    }
    ctx.globalAlpha = tr.opacity * p.dim;
    // Light edging keeps the pose legible over the floor tint.
    const bones = pet ? PET_BONES : HUMAN_BONES;
    ctx.beginPath();
    for (let i = 0; i < bones.length; i += 2) {
      ctx.moveTo(this.sx[bones[i]], this.sy[bones[i]]);
      ctx.lineTo(this.sx[bones[i + 1]], this.sy[bones[i + 1]]);
    }
    const lw = clamp((pet ? 0.075 : 0.11) * this.sc, 4, 18) * k;
    const outline = Math.max(1, lw * 0.2);
    ctx.strokeStyle = "rgba(255,252,245,.9)"; ctx.lineWidth = lw + 2 * outline; ctx.stroke();
    ctx.strokeStyle = p.color; ctx.lineWidth = lw; ctx.stroke();

    // Offset the highlight towards the light source to shade the head sphere.
    const hx = pet ? this.sx[2] : (this.sx[2] + this.sx[3] + this.sx[4] + this.sx[5]) / 4;
    const hy = pet ? this.sy[2] : (this.sy[2] + this.sy[3] + this.sy[4] + this.sy[5]) / 4;
    const r = Math.max(pet ? 2.5 : 3, (pet ? 0.07 : 0.12) * this.sc) * k;
    ctx.beginPath(); ctx.arc(hx, hy, r, 0, TAU);
    ctx.fillStyle = p.color; ctx.fill();
    const light = ctx.createRadialGradient(hx - r * 0.35, hy - r * 0.4, 0, hx, hy, r);
    light.addColorStop(0, "rgba(255,255,255,.85)");
    light.addColorStop(0.6, "rgba(255,255,255,0)");
    light.addColorStop(1, "rgba(0,0,0,.35)");
    ctx.fillStyle = light; ctx.fill();
    ctx.strokeStyle = "rgba(255,252,245,.9)"; ctx.lineWidth = outline; ctx.stroke();
    ctx.globalAlpha = 1;
    p.bodyBox = growBox({
      x0: Math.min(x0, hx - r), y0: Math.min(y0, hy - r),
      x1: Math.max(x1, hx + r), y1: Math.max(y1, hy + r),
    }, (lw / 2) + outline);
  }

  roomLabelCandidates(room) {
    const { x0, y0, x1, y1 } = room.labelBox;
    const half = room.labelWidth / 2, height = 8;
    const c = Math.abs(this.cos), s = Math.abs(this.sin);
    // Invert the projection to leave room for a horizontal badge inside each edge.
    const insetX = Math.min((x1 - x0) / 4, WALL_THICKNESS / 2 + (c * half + s * height / PITCH_SIN) / this.sc);
    const insetY = Math.min((y1 - y0) / 4, WALL_THICKNESS / 2 + (s * half + c * height / PITCH_SIN) / this.sc);
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    const left = x0 + insetX, right = x1 - insetX, top = y0 + insetY, bottom = y1 - insetY;
    const anchors = [
      ["centre", cx, cy], ["top", cx, top], ["bottom", cx, bottom],
      ["left", left, cy], ["right", right, cy],
      ["top-left", left, top], ["top-right", right, top],
      ["bottom-left", left, bottom], ["bottom-right", right, bottom],
    ];
    return anchors.map(([slot, x, y]) => {
      this.project(x, y, room.zOff);
      return {
        slot, x: this.X, y: this.Y,
        box: { x0: this.X - half, x1: this.X + half, y0: this.Y - height, y1: this.Y + height },
      };
    });
  }

  // Draw badges after geometry, using projected bounds in CSS pixels.
  drawLabels() {
    const ctx = this.ctx, th = this.theme;
    const viewport = { x0: 4, y0: 4, x1: this.w - 4, y1: this.h - 4 };
    const fits = (b) => b.x0 >= viewport.x0 && b.x1 <= viewport.x1 && b.y0 >= viewport.y0 && b.y1 <= viewport.y1;
    const visible = this.items.filter((p) => p.kind === 1 && p.tr.opacity > 0.05 && overlapArea(p.bodyBox, viewport));
    const placed = [];
    const pulse = this.reduceMotion ? 0.5 : 0.5 + 0.5 * Math.sin(this.time * 4.5);
    ctx.textAlign = "center"; ctx.textBaseline = "alphabetic";
    for (const p of visible.reverse()) {
      const { tr, bodyBox } = p;
      const w = Math.min(p.lw, viewport.x1 - viewport.x0);
      if (w <= 14) continue;
      const x0 = clamp((bodyBox.x0 + bodyBox.x1 - w) / 2, viewport.x0, viewport.x1 - w);
      const x1 = x0 + w;
      const above = bodyBox.y0 - 4;
      let box = stackLabelBox({ x0, x1, y0: above - LABEL_HEIGHT, y1: above }, placed, 3, -1);
      if (!fits(box)) {
        const below = bodyBox.y1 + 4;
        box = stackLabelBox({ x0, x1, y0: below, y1: below + LABEL_HEIGHT }, placed, 3);
      }
      if (!fits(box)) continue;
      placed.push(box);

      const y = box.y0, x = (x0 + x1) / 2;
      ctx.globalAlpha = tr.opacity * p.dim * 0.94;
      ctx.fillStyle = th.panel;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(x0, y, w, LABEL_HEIGHT, 7); else ctx.rect(x0, y, w, LABEL_HEIGHT);
      ctx.fill();
      ctx.globalAlpha = tr.opacity * (tr.fallState ? 0.4 + 0.6 * pulse : 0.8);
      ctx.strokeStyle = tr.fallState ? th.bad : p.color; ctx.lineWidth = tr.fallState ? 2 : 1.2; ctx.stroke();
      ctx.globalAlpha = tr.opacity * p.dim; ctx.fillStyle = th.ink;
      ctx.font = "600 11px system-ui, sans-serif"; ctx.fillText(p.title, x, y + 13, w - 14);
      ctx.fillStyle = th.muted; ctx.font = "10px system-ui, sans-serif"; ctx.fillText(p.detail, x, y + 25, w - 14);
    }

    const obstacles = [...placed, ...visible.map((p) => p.bodyBox)];
    const clear = (box) => obstacles.every((other) => !overlapArea(box, other));
    ctx.globalAlpha = 1; ctx.textBaseline = "middle";
    ctx.fillStyle = th.ink; ctx.strokeStyle = th.panel; ctx.lineWidth = 3;
    ctx.textAlign = "left"; ctx.font = "700 12px system-ui, sans-serif";
    for (const info of this.floorsInfo) {
      if (!info.name) continue;
      this.project(info.x, info.y + 0.5, info.zOff);
      const x = this.X, y = this.Y + 6;
      const box = { x0: x - 2, x1: x + ctx.measureText(info.name).width + 2, y0: y - 9, y1: y + 9 };
      if (!clear(box)) continue;
      ctx.strokeText(info.name, x, y); ctx.fillText(info.name, x, y);
      obstacles.push(box);
    }
    ctx.textAlign = "center"; ctx.font = ROOM_LABEL_FONT;
    for (const room of this.rooms) {
      const slots = this.roomLabelCandidates(room).filter((slot) => fits(slot.box) && clear(slot.box));
      if (!slots.length) continue;
      const best = chooseRoomLabelSlot(slots, obstacles, this.roomLabelSlots.get(room.id));
      this.roomLabelSlots.set(room.id, best.slot);
      ctx.strokeText(room.label, best.x, best.y); ctx.fillText(room.label, best.x, best.y);
      obstacles.push(best.box);
    }
  }
}

const map3d = new Map3D(document.querySelector("#plan-3d"));
