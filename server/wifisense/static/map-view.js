"use strict";

// Live map helpers: room icons and colours, merged walls, and the pan/zoom
// camera with mouse, wheel and touch gestures. The camera is a viewBox in SVG
// units with the element's aspect ratio; `null` means "fit the floor".

const ROOM_ICONS = ["living", "kitchen", "bed", "bath", "office", "other"];
const ROOM_COLORS = 8;
const ICON_KEYWORDS = [
  ["bath", /bath|badkamer|\bbad\b|toilet|\bwc\b|douche|shower|restroom/i],
  ["bed", /bed|slaap|sleep|nursery/i],
  ["kitchen", /kitchen|keuken|pantry/i],
  ["office", /office|study|kantoor|studeer|werk|desk/i],
  ["living", /living|lounge|woon|\bzit|family|salon|\btv\b/i],
];
const MIN_VIEW_WIDTH = 150;   // SVG units (1.5 m)
const TAP_SLOP = 6;           // CSS pixels a pointer may move and still be a tap

const iconPref = (room) => `roomIcon:${room.id}`;

// The user's choice wins; otherwise pick an icon from the room name.
function roomIcon(room) {
  const chosen = pref(iconPref(room), "");
  if (ROOM_ICONS.includes(chosen)) return chosen;
  return ICON_KEYWORDS.find(([, re]) => re.test(room.name ?? ""))?.[0] ?? "other";
}

function setRoomIcon(room, icon) {
  setPref(iconPref(room), ROOM_ICONS.includes(icon) ? icon : "");
}

function roomIconChoice(room) {
  const chosen = pref(iconPref(room), "");
  return ROOM_ICONS.includes(chosen) ? chosen : "";
}

// Stable pastel colour per room, by its position in the room list.
function roomColorIndex(rooms, id) {
  const i = rooms.findIndex((r) => r.id === id);
  return (i < 0 ? 0 : i) % ROOM_COLORS;
}

// Merge axis-aligned wall segments (SVG units) so walls that two rooms share
// are drawn once, as one continuous stroke.
function mergeWalls(segments) {
  const lines = new Map();
  for (const [x0, y0, x1, y1] of segments) {
    const horizontal = Math.abs(y0 - y1) < 1e-6;
    const key = horizontal ? `h${y0.toFixed(2)}` : `v${x0.toFixed(2)}`;
    const span = horizontal ? [Math.min(x0, x1), Math.max(x0, x1)] : [Math.min(y0, y1), Math.max(y0, y1)];
    if (!lines.has(key)) lines.set(key, []);
    lines.get(key).push(span);
  }
  let d = "";
  for (const [key, spans] of lines) {
    const c = Number(key.slice(1));
    spans.sort((p, q) => p[0] - q[0]);
    let [a, b] = spans[0];
    const emit = () => { d += key[0] === "h" ? `M${a} ${c}H${b}` : `M${c} ${a}V${b}`; };
    for (const [s, e] of spans.slice(1)) {
      if (s <= b + 0.5) b = Math.max(b, e);
      else { emit(); [a, b] = [s, e]; }
    }
    emit();
  }
  return d;
}

// ------------------------------------------------------------------ camera
const mapView = {
  camera: null,       // { x, y, width } in SVG units, or null to fit
  fit: null,          // { x, y, width, height } in SVG units
  width: 1, height: 1, // element size in CSS pixels
  pointers: new Map(),
  gesture: null,
  frame: null,
  viewBox: "",
  onChange: null,
};

function mapRect() {
  const f = mapView.fit ?? { x: 0, y: 0, width: 100, height: 100 };
  const aspect = mapView.height / mapView.width;
  if (mapView.camera) return { ...mapView.camera, height: mapView.camera.width * aspect };
  let { x, y, width, height } = f;
  if (height / width > aspect) {
    const w = height / aspect;
    x -= (w - width) / 2;
    width = w;
  } else {
    const h = width * aspect;
    y -= (h - height) / 2;
    height = h;
  }
  return { x, y, width, height };
}

function applyMapView() {
  mapView.frame = null;
  const r = mapRect();
  const box = `${r.x.toFixed(2)} ${r.y.toFixed(2)} ${r.width.toFixed(2)} ${r.height.toFixed(2)}`;
  if (box === mapView.viewBox) return;
  mapView.viewBox = box;
  plan.setAttribute("viewBox", box);
  // Labels keep a constant screen size: scale them by SVG units per CSS pixel.
  plan.style.setProperty("--label-k", clamp(r.width / mapView.width, 0.3, 10).toFixed(3));
  mapView.onChange?.();
}

function scheduleMapView() {
  mapView.frame ??= requestAnimationFrame(applyMapView);
}

// Set the floor bounds. Applies immediately so pointer maths stays consistent.
function setMapFit(fit) {
  mapView.fit = fit;
  if (mapView.frame != null) cancelAnimationFrame(mapView.frame);
  applyMapView();
}

function fitMap() {
  mapView.camera = null;
  scheduleMapView();
}

function maxViewWidth() {
  const f = mapView.fit ?? { width: 1000, height: 1000 };
  return Math.max(f.width, f.height * mapView.width / mapView.height) * 3;
}

function setCamera(x, y, width) {
  const f = mapView.fit;
  if (!f) return;
  const height = width * mapView.height / mapView.width;
  // Keep the centre of the view on the floor.
  const cx = clamp(x + width / 2, f.x, f.x + f.width);
  const cy = clamp(y + height / 2, f.y, f.y + f.height);
  mapView.camera = { x: cx - width / 2, y: cy - height / 2, width };
  scheduleMapView();
}

function zoomMap(factor, clientX, clientY) {
  const r = mapRect();
  const b = plan.getBoundingClientRect();
  if (clientX == null) { clientX = b.left + b.width / 2; clientY = b.top + b.height / 2; }
  const width = clamp(r.width / factor, MIN_VIEW_WIDTH, maxViewWidth());
  const px = r.x + (clientX - b.left) / b.width * r.width;
  const py = r.y + (clientY - b.top) / b.height * r.height;
  const k = width / r.width;
  setCamera(px - (px - r.x) * k, py - (py - r.y) * k, width);
}

function panMap(dx, dy) {
  const r = mapRect();
  const b = plan.getBoundingClientRect();
  setCamera(r.x - dx * r.width / b.width, r.y - dy * r.height / b.height, r.width);
}

// ---------------------------------------------------------------- gestures
const mapEditing = () => roomEd.active || !!ui.editing || !!planEd.mode;

function capture(id) {
  try { plan.setPointerCapture(id); } catch { /* The pointer is already gone. */ }
}

function startPan(e, target) {
  mapView.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  mapView.gesture = { kind: "pan", id: e.pointerId, x0: e.clientX, y0: e.clientY, moved: false, target };
  capture(e.pointerId);
  plan.classList.add("panning");
}

// Called first on pointerdown. Returns true when the map takes the pointer.
function mapPointerDown(e) {
  if (e.pointerType === "mouse" && e.button !== 0 && e.button !== 1) return false;
  if (roomEd.drag || ui.drag) return true;   // A second finger during an editor drag is ignored.
  if (mapView.gesture) {
    if (mapView.pointers.size !== 1) return true;
    mapView.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    capture(e.pointerId);
    mapView.gesture = { kind: "pinch", moved: true };
    return true;
  }
  const onRoom = !!e.target.closest("[data-room]");
  if (e.button === 1) {
    e.preventDefault();
    startPan(e, null);
    return true;
  }
  if (!mapEditing()) {
    if (e.target.closest(".activity-zone-movable")) return false;
    startPan(e, e.target);
    return true;
  }
  if (!onRoom && !roomEd.drawingRoom && !roomEd.drawing && !planEd.mode) {
    startPan(e, null);
    return true;
  }
  return false;
}

function pinchState() {
  const [a, b] = [...mapView.pointers.values()];
  return { dist: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
}

function mapPointerMove(e) {
  const p = mapView.pointers.get(e.pointerId);
  const g = mapView.gesture;
  if (!p || !g) return;
  if (g.kind === "pinch") {
    const before = pinchState();
    p.x = e.clientX; p.y = e.clientY;
    const after = pinchState();
    if (before.dist > 0) zoomMap(after.dist / before.dist, after.x, after.y);
    panMap(after.x - before.x, after.y - before.y);
    return;
  }
  const dx = e.clientX - p.x, dy = e.clientY - p.y;
  if (!g.moved && Math.hypot(e.clientX - g.x0, e.clientY - g.y0) < TAP_SLOP) return;
  g.moved = true;
  p.x = e.clientX; p.y = e.clientY;
  panMap(dx, dy);
}

function mapPointerUp(e) {
  if (!mapView.pointers.delete(e.pointerId)) return;
  if (plan.hasPointerCapture(e.pointerId)) plan.releasePointerCapture(e.pointerId);
  const g = mapView.gesture;
  if (g?.kind === "pinch" && mapView.pointers.size === 1) {
    const [[id, p]] = mapView.pointers;
    mapView.gesture = { kind: "pan", id, x0: p.x, y0: p.y, moved: true };
    return;
  }
  mapView.pointers.clear();
  mapView.gesture = null;
  plan.classList.remove("panning");
  if (g?.kind === "pan" && !g.moved && e.type === "pointerup" && g.target) mapTap(g.target);
}

// A tap outside the editor selects a room and opens its sheet.
function mapTap(target) {
  const roomEl = target.closest("[data-room]");
  const id = roomEl?.dataset.room ?? null;
  if (id) selectEditRoom(id);
  ui.sheet = id;
  render();
}

function initMapView() {
  const resize = () => {
    mapView.width = plan.clientWidth || 1;
    mapView.height = plan.clientHeight || 1;
    mapView.viewBox = "";
    applyMapView();
  };
  new ResizeObserver(resize).observe(plan);
  resize();
  plan.addEventListener("pointermove", mapPointerMove);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) plan.addEventListener(type, mapPointerUp);
  plan.addEventListener("wheel", (e) => {
    if (roomEd.drag || ui.drag) return;
    e.preventDefault();
    const lines = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
    zoomMap(Math.exp(-e.deltaY * lines * 0.0015), e.clientX, e.clientY);
  }, { passive: false });
  $("#map-controls").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || roomEd.drag || ui.drag) return;
    if (b.id === "map-zoom-in") zoomMap(1.4);
    else if (b.id === "map-zoom-out") zoomMap(1 / 1.4);
    else if (b.id === "map-fit") fitMap();
  });
}
