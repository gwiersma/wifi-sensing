"use strict";

const roomEd = {
  active: false,
  addingRoom: false,
  drawingRoom: false,
  draft: null,
  box: null,
  drawing: false,
  zone: null,
  drag: null,
  busy: false,
  changes: new Map(),
  follow: null,
  activity: new Map(),
  resetting: null,
  zoneConfig: new Map(),   // room ID → configured zones with allow_lying/bed (not in the live state)
  bedSupported: false,     // the server knows bed zones (sleep monitoring, #12)
};

const floorEd = { creating: false, changes: new Map() };

function selectedFloor() {
  return ui.state?.floors.find((floor) => floor.id === ui.floor);
}

function floorControlsLocked() {
  return ui.editing || floorNodeEditing() || ui.layoutBusy || roomEd.busy || roomEd.drag || roomEd.resetting;
}

// Keep successful edits visible while waiting for the WebSocket snapshot.
function applyFloorChanges(st) {
  if (!floorEd.changes.size) return st;
  const floors = new Map(st.floors.map((f) => [f.id, f]));
  let { rooms } = st;
  for (const [id, { saved, expires }] of floorEd.changes) {
    const live = floors.get(id);
    const confirmed = saved ? live?.name === saved.name && live.level === saved.level &&
      JSON.stringify(live.plan ?? null) === JSON.stringify(saved.plan ?? null) : !live;
    if (confirmed || Date.now() > expires) {
      floorEd.changes.delete(id);
    } else if (!saved) {
      floors.delete(id);
    } else {
      floors.set(id, { count: 0, presence: false, ...live, ...saved });
      if (live && live.name !== saved.name) {
        rooms = rooms.map((r) => r.floor === live.name ? { ...r, floor: saved.name } : r);
      }
    }
  }
  return { ...st, rooms, floors: [...floors.values()].sort((a, b) => a.level - b.level) };
}

// ------------------------------------------------------------- floor plan image
// The image is only a tracing guide beneath the meter grid. Rooms and boxes still snap to the grid.
const PLAN_TYPES = ["image/png", "image/jpeg", "image/svg+xml"];
const MAX_PLAN_BYTES = 10 * 1024 * 1024;
const planEd = { mode: null, points: [], floor: null, opacity: null, sizes: new Map() };

const floorPlanUrl = (floor) => `/api/floors/${encodeURIComponent(floor.id)}/plan?v=${floor.plan.version}`;
const hasPlanImage = (floor) => !!floor?.plan?.format;
const planRound = (v, d = 3) => Number(v.toFixed(d));

// Map an image pixel to floor meters: translate(x0, y0) · rotate · scale.
function planToFloor(p, px, py) {
  const a = p.rotation_deg * Math.PI / 180, s = p.scale_m_per_px;
  return {
    x: p.x0 + (Math.cos(a) * px - Math.sin(a) * py) * s,
    y: p.y0 + (Math.sin(a) * px + Math.cos(a) * py) * s,
  };
}

function floorPlanSize(url) {
  let entry = planEd.sizes.get(url);
  if (!entry) {
    entry = { width: 0, height: 0, loaded: false };
    planEd.sizes.set(url, entry);
    const img = new Image();
    img.onload = () => {
      // An SVG without width and height has no intrinsic size.
      entry.width = img.naturalWidth || 1000;
      entry.height = img.naturalHeight || 1000;
      entry.loaded = true;
      render();
    };
    img.onerror = () => {
      entry.error = true;
      render();
    };
    img.src = url;
  }
  return entry.loaded ? entry : null;
}

function floorPlanShown(floor) {
  if (ui.floor === "__all" || !hasPlanImage(floor)) return false;
  return (roomEd.active && !ui.editing) || $("#opt-floorplan").checked;
}

// Draw the image and calibration marks. Return its floor bounds in meters when shown.
function renderFloorPlanLayer() {
  const floor = selectedFloor();
  const p = floor?.plan;
  const size = floorPlanShown(floor) ? floorPlanSize(floorPlanUrl(floor)) : null;
  plan.classList.toggle("has-floorplan", !!size);
  plan.classList.toggle("plan-calibrating", !!planEd.mode);
  if (!size) {
    renderMarkup($("#plan-image"), "");
    renderMarkup($("#plan-marks"), "");
    return null;
  }
  const opacity = planEd.opacity ?? p.opacity;
  renderMarkup($("#plan-image"), `<image href="${esc(floorPlanUrl(floor))}" width="${size.width}" height="${size.height}"
    preserveAspectRatio="none" opacity="${opacity}"
    transform="translate(${p.x0 * S} ${p.y0 * S}) rotate(${p.rotation_deg}) scale(${p.scale_m_per_px * S})"/>`);
  const marks = planEd.points.map((pt) => planToFloor(p, pt.x, pt.y));
  renderMarkup($("#plan-marks"), (marks.length === 2
    ? `<line class="plan-mark-line" x1="${marks[0].x * S}" y1="${marks[0].y * S}" x2="${marks[1].x * S}" y2="${marks[1].y * S}"/>` : "")
    + marks.map((m) => `<circle class="plan-mark" cx="${m.x * S}" cy="${m.y * S}" r="7"/>`).join(""));
  const corners = [[0, 0], [size.width, 0], [0, size.height], [size.width, size.height]]
    .map(([x, y]) => planToFloor(p, x, y));
  return {
    minX: Math.min(...corners.map((c) => c.x)), maxX: Math.max(...corners.map((c) => c.x)),
    minY: Math.min(...corners.map((c) => c.y)), maxY: Math.max(...corners.map((c) => c.y)),
  };
}

function stopPlanCalibration() {
  planEd.mode = null;
  planEd.points = [];
}

function startPlanCalibration(mode) {
  const again = planEd.mode === mode;
  stopPlanCalibration();
  if (!again) {
    stopRoomDrawing();
    roomEd.drawing = false;
    roomEd.box = null;
    planEd.mode = mode;
  }
  editStatus(again ? "" : mode === "scale" ? "calibrateFirstPoint" : "clickPlanOrigin", false, "#floor-status");
  render();
}

// Handle a click on the plan while calibrating. Return true when the click was used.
function floorPlanPointer(e) {
  if (!planEd.mode) return false;
  e.preventDefault();
  const floor = selectedFloor();
  const img = $("#plan-image image");
  if (!img || !hasPlanImage(floor)) {
    stopPlanCalibration();
    render();
    return true;
  }
  const pt = new DOMPoint(e.clientX, e.clientY).matrixTransform(img.getScreenCTM().inverse());
  if (planEd.mode === "origin") {
    // The clicked pixel becomes 0,0 on the grid.
    const offset = planToFloor({ ...floor.plan, x0: 0, y0: 0 }, pt.x, pt.y);
    stopPlanCalibration();
    void savePlan(floor, "savingFloorPlan", () => api("PUT", `${floorUrl(floor)}/plan-calibration`,
      { x0: planRound(-offset.x), y0: planRound(-offset.y) }));
    return true;
  }
  if (planEd.points.length >= 2) planEd.points = [];
  planEd.points.push({ x: pt.x, y: pt.y });
  editStatus(planEd.points.length === 1 ? "calibrateSecondPoint" : "calibrateEnterDistance", false, "#floor-status");
  render();
  if (planEd.points.length === 2) $("#floorplan-distance")?.focus();
  return true;
}

const floorUrl = (floor) => `/api/floors/${encodeURIComponent(floor.id)}`;

async function savePlan(floor, statusKey, request) {
  if (floorControlsLocked()) return;
  roomEd.busy = true;
  editStatus(statusKey, false, "#floor-status");
  render();
  try {
    const saved = await request();
    floorEd.changes.set(floor.id, { saved, expires: Date.now() + 5000 });
    editStatus("", false, "#floor-status");
  } catch (err) {
    editStatus("saveFailed", true, "#floor-status", { detail: err.message });
  } finally {
    planEd.opacity = null;
    roomEd.busy = false;
    render();
  }
}

function uploadFloorPlan(floor, file) {
  if (!PLAN_TYPES.includes(file.type)) {
    editStatus("floorPlanWrongType", true, "#floor-status");
    return;
  }
  if (file.size > MAX_PLAN_BYTES) {
    editStatus("floorPlanTooLarge", true, "#floor-status");
    return;
  }
  const body = new FormData();
  body.append("file", file);
  stopPlanCalibration();
  void savePlan(floor, "uploadingFloorPlan", () => api("PUT", `${floorUrl(floor)}/plan`, body));
}

function applyPlanScale(floor) {
  const input = $("#floorplan-distance");
  const meters = input.valueAsNumber;
  const [a, b] = planEd.points;
  if (!Number.isFinite(meters) || meters <= 0) {
    editStatus("invalidDistance", true, "#floor-status");
    input.focus();
    return;
  }
  const pixels = Math.hypot(b.x - a.x, b.y - a.y);
  if (pixels < 1) {
    editStatus("samePoints", true, "#floor-status");
    planEd.points = [];
    render();
    return;
  }
  const scale = Number((meters / pixels).toPrecision(6));
  // Keep the first point where it is on the floor.
  const fixed = planToFloor(floor.plan, a.x, a.y);
  const moved = planToFloor({ ...floor.plan, x0: 0, y0: 0, scale_m_per_px: scale }, a.x, a.y);
  stopPlanCalibration();
  void savePlan(floor, "savingFloorPlan", () => api("PUT", `${floorUrl(floor)}/plan-calibration`, {
    scale_m_per_px: scale, x0: planRound(fixed.x - moved.x), y0: planRound(fixed.y - moved.y),
  }));
}

function renderFloorPlanEditor() {
  const floor = selectedFloor();
  const el = $("#floorplan-form");
  const show = roomEd.active && !!floor && !floorEd.creating && ui.floor !== "__all";
  if (!show || planEd.floor !== floor?.id || !hasPlanImage(floor) || roomEd.drawingRoom || roomEd.drawing) {
    if (planEd.mode) editStatus("", false, "#floor-status");
    stopPlanCalibration();
  }
  planEd.floor = floor?.id ?? null;
  const live = $("#opt-floorplan").closest("label");
  live.hidden = roomEd.active || !hasPlanImage(floor) || ui.floor === "__all";
  el.hidden = !show;
  if (!show) {
    renderMarkup(el, "");
    return;
  }
  const p = floor.plan;
  const image = hasPlanImage(floor);
  const pressed = (mode) => `aria-pressed="${planEd.mode === mode}"`;
  const field = (key, label, step, extra = "") => `<label><span data-i18n="${label}"></span>
    <input type="number" data-plan="${key}" step="${step}" value="${p[key]}" required ${extra}></label>`;
  renderMarkup(el, `<fieldset aria-labelledby="floorplan-title" aria-describedby="floorplan-hint">
    <h3 id="floorplan-title" data-i18n="floorPlan"></h3>
    <p class="hint" id="floorplan-hint" data-i18n="floorPlanHint"></p>
    <div class="row">
      <label class="file-button"><span data-i18n="${image ? "replaceFloorPlan" : "uploadFloorPlan"}"></span>
        <input type="file" id="floorplan-file" accept="image/png,image/jpeg,image/svg+xml,.png,.jpg,.jpeg,.svg"></label>
      ${image ? `<button type="button" id="floorplan-scale" class="ghost" ${pressed("scale")} data-i18n="calibrateScale"></button>
      <button type="button" id="floorplan-origin" class="ghost" ${pressed("origin")} data-i18n="setPlanOrigin"></button>
      <button type="button" id="floorplan-remove" class="ghost" data-i18n="removeFloorPlan"></button>` : ""}
    </div>
    ${planEd.mode === "scale" && planEd.points.length === 2 ? `<div class="row floorplan-distance">
      <label><span data-i18n="calibrateDistance"></span>
        <input type="number" id="floorplan-distance" min="0.01" step="any" required></label>
      <button type="button" id="floorplan-apply-scale" data-i18n="applyScale"></button>
    </div>` : ""}
    ${planEd.mode ? `<button type="button" id="floorplan-cancel" class="link" data-i18n="cancel"></button>` : ""}
    ${image ? `<div class="floorplan-fields">
      <label><span data-i18n="floorPlanOpacity"></span>
        <input type="range" id="floorplan-opacity" min="0" max="1" step="0.05" value="${p.opacity}"></label>
      ${field("x0", "floorPlanX", "0.1")}
      ${field("y0", "floorPlanY", "0.1")}
      ${field("rotation_deg", "floorPlanRotation", "0.5", 'min="-360" max="360"')}
      ${field("scale_m_per_px", "floorPlanScale", "any", 'min="0.000001"')}
    </div>` : ""}
  </fieldset>`);
  el.querySelector("fieldset").disabled = !!floorControlsLocked();
}

function initFloorPlanEditor() {
  const live = $("#opt-floorplan");
  live.checked = pref("#opt-floorplan", "true") === "true";
  live.addEventListener("change", () => {
    setPref("#opt-floorplan", String(live.checked));
    render();
  });
  const el = $("#floorplan-form");
  el.addEventListener("change", (e) => {
    const floor = selectedFloor();
    if (!floor) return;
    const input = e.target;
    if (input.id === "floorplan-file") {
      const [file] = input.files;
      input.value = "";
      if (file) uploadFloorPlan(floor, file);
    } else if (input.id === "floorplan-opacity") {
      void savePlan(floor, "savingFloorPlan", () =>
        api("PUT", `${floorUrl(floor)}/plan-calibration`, { opacity: input.valueAsNumber }));
    } else if (input.dataset.plan) {
      if (!input.checkValidity() || !Number.isFinite(input.valueAsNumber)) {
        input.reportValidity();
        return;
      }
      void savePlan(floor, "savingFloorPlan", () =>
        api("PUT", `${floorUrl(floor)}/plan-calibration`, { [input.dataset.plan]: input.valueAsNumber }));
    }
  });
  el.addEventListener("input", (e) => {
    if (e.target.id !== "floorplan-opacity") return;
    planEd.opacity = e.target.valueAsNumber;
    renderPlan(ui.state);
  });
  el.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.id === "floorplan-distance") {
      e.preventDefault();
      applyPlanScale(selectedFloor());
    } else if (e.key === "Enter" && e.target.dataset.plan) {
      e.preventDefault();
      e.target.blur();
    } else if (e.key === "Escape" && planEd.mode) {
      stopPlanCalibration();
      editStatus("", false, "#floor-status");
      render();
    }
  });
  el.addEventListener("click", (e) => {
    const floor = selectedFloor();
    const id = e.target.id;
    if (!floor) return;
    if (id === "floorplan-scale") startPlanCalibration("scale");
    else if (id === "floorplan-origin") startPlanCalibration("origin");
    else if (id === "floorplan-apply-scale") applyPlanScale(floor);
    else if (id === "floorplan-cancel") {
      stopPlanCalibration();
      editStatus("", false, "#floor-status");
      render();
    } else if (id === "floorplan-remove" && confirm(t("confirmRemoveFloorPlan", { name: floor.name }))) {
      stopPlanCalibration();
      void savePlan(floor, "savingFloorPlan", () => api("DELETE", `${floorUrl(floor)}/plan`));
    }
  });
}

function renderFloorEditor() {
  renderFloorPlanEditor();
  const floor = selectedFloor();
  const form = $("#floor-form");
  const creating = floorEd.creating;
  const empty = !!floor && !visibleRooms().length;
  const hint = $("#empty-floor");
  hint.hidden = !empty;
  hint.textContent = t("emptyFloor");
  form.hidden = !creating && (!roomEd.active || !floor);
  if (form.hidden) {
    renderMarkup(form, "");
    return;
  }
  renderMarkup(form, `<fieldset class="row" data-floor-id="${creating ? "" : esc(floor.id)}">
    <label><span data-i18n="floorName"></span>
      <input name="name" type="text" required value="${creating ? "" : esc(floor.name)}">
    </label>
    <label><span data-i18n="level"></span>
      <input name="level" type="number" step="1" ${creating ? 'data-i18n-placeholder="automatic"' : `required value="${floor.level}"`}>
    </label>
    <button type="submit" data-i18n="${creating ? "createFloor" : "saveFloor"}"></button>
    ${creating ? `<button type="button" id="cancel-floor" class="ghost" data-i18n="cancel"></button>`
      : `<button type="button" id="delete-floor" class="ghost" aria-describedby="floor-delete-hint" data-i18n="deleteFloor"></button>`}
  </fieldset>
  <p id="floor-delete-hint" class="hint" hidden data-i18n="deleteFloorHint"></p>`);
  form.querySelector("fieldset").disabled = !!floorControlsLocked();
  if (!creating) {
    $("#delete-floor").disabled = !empty;
    $("#floor-delete-hint").hidden = empty;
  }
}

async function saveFloor(method, id, body) {
  if (floorControlsLocked()) return;
  roomEd.busy = true;
  editStatus("savingFloor", false, "#floor-status");
  render();
  try {
    const saved = await api(method, id ? `/api/floors/${encodeURIComponent(id)}` : "/api/floors", body);
    floorEd.changes.set(id ?? saved.id, { saved: method === "DELETE" ? null : saved, expires: Date.now() + 5000 });
    if (method === "POST") {
      ui.floor = saved.id;
      setPref("floor", saved.id);
      floorEd.creating = false;
      selectEditRoom(null);
      stopRoomDrawing();
    }
    editStatus("", false, "#floor-status");
  } catch (err) {
    editStatus("saveFailed", true, "#floor-status", { detail: err.message });
  } finally {
    roomEd.busy = false;
    render();
  }
}

function initFloorEditor() {
  initFloorPlanEditor();
  const form = $("#floor-form");
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const { name, level } = form.elements;
    const value = name.value.trim();
    if (!value) {
      editStatus("floorNameRequired", true, "#floor-status");
      return;
    }
    const body = { name: value };
    if (level.value !== "") body.level = level.valueAsNumber;
    const creating = floorEd.creating;
    void saveFloor(creating ? "POST" : "PUT", creating ? null : selectedFloor().id, body);
  });
  form.addEventListener("click", (e) => {
    if (e.target.id === "cancel-floor") {
      floorEd.creating = false;
      editStatus("", false, "#floor-status");
      render();
    } else if (e.target.id === "delete-floor" && !visibleRooms().length) {
      const floor = selectedFloor();
      if (confirm(t("confirmDeleteFloor", { name: floor.name }))) {
        void saveFloor("DELETE", floor.id);
      }
    }
  });
}

const snap = (n) => Math.round(n * 10) / 10;
const roomUrl = (id) => `/api/rooms/${encodeURIComponent(id)}`;
// Keep the zone flags when saving; omit them when unknown (private zones have none).
const zoneData = ({ name, x, y, width, depth, allow_lying, bed }) => ({
  name, x, y, width, depth,
  ...(typeof allow_lying === "boolean" && { allow_lying }),
  ...(typeof bed === "boolean" && { bed }),
});
const sameZone = (a, b) => a.name === b.name && ["x", "y", "width", "depth"].every((k) => a[k] === b[k]);
const WALLS = ["top", "bottom", "left", "right"];
const PRIVACY_FIELDS = ["exclude_zones", "shared_walls", "shared_wall_margin"];
const DEFAULT_SHARED_WALL_MARGIN = 0.75;
const roomZones = (room, field) => field === "zones" ? zonesWithFlags(room) : room[field] ?? [];

// The live state has no zone flags yet; take them from the room configuration.
function zonesWithFlags(room) {
  const config = roomEd.zoneConfig.get(room.id) ?? [];
  return (room.zones ?? []).map((z, i) => {
    if (typeof z.allow_lying === "boolean" && (typeof z.bed === "boolean" || !roomEd.bedSupported)) return z;
    const c = config[i] && sameZone(config[i], z) ? config[i] : config.find((item) => sameZone(item, z));
    const bed = z.bed ?? c?.bed ?? false;
    return { ...z, allow_lying: (z.allow_lying ?? c?.allow_lying ?? false) || bed, bed };
  });
}

function storeZoneConfig(room) {
  if (!room?.id || !Array.isArray(room.zones)) return;
  roomEd.zoneConfig.set(room.id, room.zones);
  if (room.zones.some((z) => Object.hasOwn(z, "bed"))) roomEd.bedSupported = true;
}

async function loadZoneConfig() {
  try {
    const { rooms } = await api("GET", "/api/rooms");
    for (const room of rooms) storeZoneConfig(room);
    render();
  } catch { /* Flags stay unknown; saving keeps what the server has only when known. */ }
}

function configuredNodes(room) {
  const nodes = new Map(room.nodes.map((node) => [node.mac, node]));
  if (room.access_point) nodes.set(room.access_point.mac, room.access_point);
  return nodes;
}

function sameRoomField(live, saved, field) {
  if (field === "areas") {
    const a = localBoxes(live), b = localBoxes(saved);
    return a.length === b.length && a.every((box, i) => sameBox(box, b[i]));
  }
  if (field === "nodes") {
    return [...configuredNodes(saved).values()].every((node) => live.nodes.some((n) =>
      n.mac === node.mac && n.id === node.id && n.x === node.x && n.y === node.y && n.z === node.z));
  }
  if (field === "zones" || field === "exclude_zones") {
    const a = roomZones(live, field), b = roomZones(saved, field);
    return a.length === b.length && a.every((z, i) => sameZone(z, b[i]));
  }
  if (field === "shared_walls") {
    const a = live.shared_walls ?? [], b = saved.shared_walls ?? [];
    return a.length === b.length && a.every((wall) => b.includes(wall));
  }
  return live[field] === saved[field];
}

// The PUT response contains settings. The next live update contains the exclusion strips.
function effectiveExclusions(room) {
  if (room.exclusions) return room.exclusions;
  const { width, depth, shared_wall_margin: m = DEFAULT_SHARED_WALL_MARGIN } = room;
  const strips = {
    top: { x: 0, y: 0, width, depth: m },
    bottom: { x: 0, y: depth - m, width, depth: m },
    left: { x: 0, y: 0, width: m, depth },
    right: { x: width - m, y: 0, width: m, depth },
  };
  return [...roomZones(room, "exclude_zones"), ...(room.shared_walls ?? []).map((wall) => strips[wall])];
}

// Show successful edits until the live state confirms them.
function applyRoomChanges(st) {
  if (!roomEd.changes.size) return st;
  const rooms = new Map(st.rooms.map((r) => [r.id, r]));
  for (const [id, change] of roomEd.changes) {
    const live = rooms.get(id);
    const { saved, keys, expires } = change;
    const confirmed = !saved ? !live : live && keys.every((k) => sameRoomField(live, saved, k));
    if (confirmed || Date.now() > expires) {
      roomEd.changes.delete(id);
    } else if (!saved) {
      rooms.delete(id);
    } else {
      const room = { ...(live || {
        persons: [], nodes: saved.nodes, links: [], count: 0, motion_level: 0, presence: false,
      }), id };
      for (const key of keys) room[key] = saved[key];
      if (keys.includes("nodes")) {
        const nodes = new Map(live?.nodes.map((node) => [node.mac, node]));
        for (const [mac, node] of configuredNodes(saved)) nodes.set(mac, node);
        room.nodes = [...nodes.values()];
      }
      if (keys.includes("zones")) {
        room.zones = saved.zones.map((z, i) => live?.zones[i] && sameZone(live.zones[i], z) ? live.zones[i] : z);
      }
      if (live && keys.includes("areas") && (!sameRoomField(live, saved, "areas") ||
          room.plan_x !== live.plan_x || room.plan_y !== live.plan_y)) {
        room.persons = [];
        room.simulation = null;
        room.exclusions = null;
        room.image = null;
      }
      if (live && (room.width !== live.width || room.depth !== live.depth ||
          PRIVACY_FIELDS.some((k) => keys.includes(k) && !sameRoomField(live, saved, k)))) {
        room.image = null;
        room.exclusions = null;
      }
      rooms.set(id, room);
    }
  }
  return { ...st, rooms: [...rooms.values()] };
}

const editStatuses = new Map();

function translateEditStatuses() {
  for (const [el, { key, values }] of editStatuses) el.textContent = t(key, values);
}

function editStatus(key = "", error = false, target = "#room-edit-status", values) {
  const el = $(target);
  if (key) editStatuses.set(el, { key, values });
  else editStatuses.delete(el);
  el.textContent = key ? t(key, values) : "";
  el.hidden = !key;
  el.classList.toggle("error", error);
}

async function saveRoom(method, id, body, onSaved, endpoint) {
  if (roomEd.busy || roomEd.drag || roomEd.resetting || ui.layoutBusy || ui.editing) return false;
  roomEd.busy = true;
  const privacy = PRIVACY_FIELDS.some((k) => Object.hasOwn(body ?? {}, k));
  const status = privacy ? "#privacy-status" : "#room-edit-status";
  editStatus("saving", false, status);
  render();
  try {
    const url = id ? roomUrl(id) : "/api/rooms";
    const saved = await api(method, endpoint ? `${url}/${endpoint}` : url, body);
    storeZoneConfig(saved);
    const key = saved.id ?? id;
    const previous = roomEd.changes.get(key);
    const shapeKeys = ["areas", "width", "depth", "plan_x", "plan_y", "zones", ...PRIVACY_FIELDS];
    const updated = method === "POST" ? ["name", "floor", ...shapeKeys]
      : endpoint === "shape" ? [...shapeKeys, "nodes"] : Object.keys(body ?? {});
    const keys = [...new Set([...(previous?.keys ?? []), ...updated])];
    roomEd.changes.set(key, { saved: method === "DELETE" ? null : saved, keys, expires: Date.now() + 5000 });
    const old = ui.state.rooms.find((r) => r.id === key);
    if (method === "DELETE" || endpoint === "shape" || (old && (saved.width !== old.width || saved.depth !== old.depth))) {
      roomEd.activity.delete(key);
      ui.heatCache.delete(key);
    }
    onSaved?.(saved);
    editStatus("", false, status);
    return true;
  } catch (err) {
    editStatus("saveFailed", true, status, { detail: err.message });
    return false;
  } finally {
    roomEd.busy = false;
    render();
  }
}

function selectEditRoom(id, zone = null, field = "zones") {
  if (ui.room !== id) {
    roomEd.drawing = false;
    roomEd.box = null;
    editStatus("", false, "#privacy-status");
    ui.room = id;
    if (id) setPref("room", id);
  }
  roomEd.zone = zone == null ? null : { room: id, index: zone, field };
}

function selectedZone(room, field = roomEd.zone?.field) {
  if (room && roomEd.zone?.room === room.id && roomEd.zone.field === field) {
    return roomZones(room, field)[roomEd.zone.index];
  }
}

function renderRoomEditor() {
  const room = selectedRoom();
  const active = roomEd.active;
  const disabled = roomEd.busy || !!roomEd.drag || !!roomEd.resetting || ui.layoutBusy || !!ui.editing || floorNodeEditing();
  renderBoxEditor(disabled);
  const toggle = $("#edit-rooms"), addRoom = $("#new-room"), addZone = $("#new-zone");
  toggle.disabled = disabled || !ui.state.floors.length;
  toggle.setAttribute("aria-pressed", active);
  addRoom.hidden = !active;
  addRoom.disabled = disabled;
  addRoom.setAttribute("aria-expanded", active && roomEd.addingRoom);
  addZone.hidden = !active;
  addZone.disabled = disabled || !room;
  addZone.setAttribute("aria-pressed", roomEd.drawing === "zones");

  const create = $("#create-room");
  create.hidden = !active || !roomEd.addingRoom;
  create.querySelector("fieldset").disabled = disabled;
  const el = $("#room-editor");
  const details = $("#room-details-panel");
  const privacy = $("#privacy-controls");
  el.hidden = !active || !room || floorNodeEditing();
  if (el.hidden) {
    renderMarkup(details, "");
    renderMarkup(privacy, "");
    editStatus("", false, "#privacy-status");
    return;
  }
  const options = ui.state.floors.map((f) => f.name);
  if (!options.includes(room.floor)) options.push(room.floor);
  const zone = selectedZone(room, "zones");
  const rooms = visibleRooms();
  renderMarkup(details, `
    <h3 data-i18n="editRoom"></h3>
    ${rooms.length > 1 ? `<label class="room-picker"><span data-i18n="roomOnFloor"></span> <select id="room-picker">
      ${rooms.map((r) => `<option value="${esc(r.id)}" ${r.id === room.id ? "selected" : ""}>${esc(r.name)}</option>`).join("")}
    </select></label>` : ""}
    <form class="room-form" id="room-details" data-room-id="${esc(room.id)}">
      <fieldset>
        <label><span data-i18n="name"></span> <input type="text" name="name" value="${esc(room.name)}" required></label>
        <label><span data-i18n="floor"></span> <select name="floor">
          ${options.map((name) => `<option value="${esc(name)}" ${room.floor === name ? "selected" : ""}>${esc(name)}</option>`).join("")}
          <option value="" data-i18n="newFloorOption"></option>
        </select></label>
        <label hidden><span data-i18n="newFloor"></span> <input type="text" name="newFloor" disabled></label>
        <label><span data-i18n="roomIcon"></span> <select id="room-icon">
          <option value="" data-i18n="icon.auto"></option>
          ${ROOM_ICONS.map((icon) => `<option value="${icon}" ${roomIconChoice(room) === icon ? "selected" : ""} data-i18n="icon.${icon}"></option>`).join("")}
        </select></label>
        <div class="row">
          <button type="submit" data-i18n="save"></button>
          <button type="button" class="link" id="delete-room" data-i18n="deleteRoom"></button>
        </div>
      </fieldset>
    </form>
    ${room.zones.length ? `<label class="zone-picker"><span data-i18n="zone"></span> <select id="zone-picker">
      <option value="" data-i18n="selectZone"></option>
      ${room.zones.map((z, i) => `<option value="${i}" ${zone && roomEd.zone.index === i ? "selected" : ""}>${esc(z.name)}</option>`).join("")}
    </select></label>` : ""}
    ${zone ? `<form id="zone-details" class="room-form">
      <fieldset>
        <label><span data-i18n="zoneName"></span> <input type="text" name="name" value="${esc(zone.name)}" required></label>
        <label class="check"><input type="checkbox" name="allow_lying" ${zone.allow_lying ? "checked" : ""} ${zone.bed ? "disabled" : ""}>
          <svg class="zone-flag-icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#icon-living"/></svg>
          <span data-i18n="allowLying"></span></label>
        <label class="check"><input type="checkbox" name="bed" ${zone.bed ? "checked" : ""} ${roomEd.bedSupported ? "" : "disabled"}>
          <svg class="zone-flag-icon" viewBox="0 0 24 24" aria-hidden="true"><use href="#icon-bed"/></svg>
          <span data-i18n="bedZone"></span></label>
        <p class="hint" data-i18n="${roomEd.bedSupported ? "zoneFlagsHint" : "bedUnsupported"}"></p>
        <div class="row">
          <button type="submit" data-i18n="save"></button>
          <button type="button" class="link" id="delete-zone" data-i18n="deleteZone"></button>
        </div>
      </fieldset>
    </form>` : ""}`);
  const exclusions = roomZones(room, "exclude_zones");
  const privateZone = selectedZone(room, "exclude_zones");
  renderMarkup(privacy, `
    <fieldset class="privacy-fields" data-room-id="${esc(room.id)}" aria-labelledby="privacy-title" aria-describedby="privacy-hint">
      <div class="shared-walls">
        ${WALLS.map((wall) => `
          <label><input type="checkbox" data-wall="${wall}" ${room.shared_walls?.includes(wall) ? "checked" : ""}> <span data-i18n="wall.${wall}"></span></label>
        `).join("")}
      </div>
      <label class="wall-margin"><span data-i18n="wallMargin"></span>
        <input type="number" id="wall-margin" min="0" max="3" step="0.05" value="${room.shared_wall_margin ?? DEFAULT_SHARED_WALL_MARGIN}" required>
      </label>
      <button type="button" id="new-private-zone" class="small ghost" aria-pressed="${roomEd.drawing === "exclude_zones"}" data-i18n="addPrivateZone"></button>
      ${exclusions.length ? `<label class="zone-picker"><span data-i18n="privateZone"></span> <select id="private-zone-picker">
        <option value="" data-i18n="selectPrivateZone"></option>
        ${exclusions.map((z, i) => `<option value="${i}" ${privateZone && roomEd.zone.index === i ? "selected" : ""}>${esc(z.name)}</option>`).join("")}
      </select></label>` : ""}
      ${privateZone ? `<label class="private-zone-name"><span data-i18n="privateZoneName"></span>
        <input type="text" id="private-zone-name" value="${esc(privateZone.name)}" required>
      </label>
      <button type="button" class="link" id="delete-private-zone" data-i18n="deletePrivateZone"></button>` : ""}
    </fieldset>`);
  for (const field of el.querySelectorAll("fieldset, #room-picker, #zone-picker")) field.disabled = disabled;
}

const boxFields = ["x", "y", "width", "depth"];
const localBoxes = (room) => room.areas?.length ? room.areas : [{ x: 0, y: 0, width: room.width, depth: room.depth }];
const sameBox = (a, b) => boxFields.every((k) => Math.abs(a[k] - b[k]) < 1e-8);

function floorBoxes(room) {
  return localBoxes(room).map(({ x, y, width, depth }) => ({
    x: Number((x + room.plan_x).toFixed(9)),
    y: Number((y + room.plan_y).toFixed(9)),
    width, depth,
  }));
}

function stopRoomDrawing() {
  roomEd.drawingRoom = false;
  roomEd.draft = null;
}

function selectBox(room, index) {
  selectEditRoom(room.id);
  roomEd.box = index == null ? null : { room: room.id, index };
}

function renderBoxEditor(disabled) {
  const room = selectedRoom();
  const draft = $("#draw-room-form");
  const rooms = visibleRooms();
  const draw = $("#draw-room");
  draw.textContent = t("drawRoom");
  draw.hidden = !roomEd.active || !selectedFloor();
  draw.disabled = disabled;
  draw.setAttribute("aria-pressed", roomEd.drawingRoom);
  draft.hidden = !roomEd.active || !roomEd.draft;
  renderMarkup(draft, draft.hidden ? "" : `
    <fieldset class="row">
      <label><span data-i18n="addBoxTo"></span> <select name="destination">
        <option value="" data-i18n="newRoom"></option>
        ${rooms.map((r) => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join("")}
      </select></label>
      <label><span data-i18n="roomName"></span> <input type="text" name="name" required></label>
      <button type="submit" data-i18n="saveBox"></button>
      <button type="button" class="ghost" id="cancel-room-draft" data-i18n="cancel"></button>
    </fieldset>`);
  if (!draft.hidden) draft.querySelector("fieldset").disabled = disabled;

  const editor = $("#box-editor");
  const boxes = room ? floorBoxes(room) : [];
  const index = roomEd.box?.room === room?.id ? roomEd.box?.index : null;
  const box = boxes[index];
  const labels = { x: "x", y: "y", width: '<span data-i18n="width"></span>', depth: '<span data-i18n="depth"></span>' };
  renderMarkup(editor, roomEd.active && room ? `
    <label class="zone-picker"><span data-i18n="roomBoxes"></span> <select id="box-picker">
      <option value="" data-i18n="selectBox"></option>
      ${boxes.map((_, i) => `<option value="${i}" ${i === index ? "selected" : ""} data-i18n="numberedBox" data-i18n-number="${i + 1}"></option>`).join("")}
    </select></label>
    ${box ? `<form id="box-details" class="room-form">
      <fieldset>
        <div class="box-fields">
          ${boxFields.map((k) => `<label>${labels[k]} (m)
            <input type="number" name="${k}" step="any" value="${box[k]}" required ${k === "width" || k === "depth" ? 'min="0"' : ""}>
          </label>`).join("")}
        </div>
        <div class="row">
          <button type="submit" data-i18n="saveBox"></button>
          <button type="button" id="delete-box" class="link" ${boxes.length < 2 ? "disabled" : ""} data-i18n="removeBox"></button>
        </div>
        ${boxes.length < 2 ? `<p class="hint" data-i18n="minimumBoxes"></p>` : ""}
      </fieldset></form>` : ""}` : "");
  for (const field of editor.querySelectorAll("fieldset, select")) field.disabled = disabled;
}

function saveShape(room, boxes, index, afterSave) {
  return saveRoom("PUT", room.id, { boxes }, (saved) => {
    selectBox(saved, index);
    afterSave?.();
  }, "shape");
}

function initBoxEditor() {
  $("#draw-room").addEventListener("click", () => {
    const drawing = !roomEd.drawingRoom;
    stopRoomDrawing();
    roomEd.drawingRoom = drawing;
    roomEd.addingRoom = false;
    roomEd.drawing = false;
    selectEditRoom(ui.room);
    editStatus(drawing ? "dragBox" : "");
    render();
  });
  const form = $("#draw-room-form");
  form.addEventListener("change", (e) => {
    if (e.target.name !== "destination") return;
    const name = form.elements.name;
    name.disabled = !!e.target.value;
    name.required = !name.disabled;
    name.closest("label").hidden = name.disabled;
    if (!name.disabled) name.focus();
  });
  form.addEventListener("click", (e) => {
    if (e.target.id !== "cancel-room-draft") return;
    stopRoomDrawing();
    editStatus();
    render();
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const floor = selectedFloor();
    const box = roomEd.draft;
    if (!floor || !box) return;
    const { destination, name } = form.elements;
    if (destination.value) {
      const room = visibleRooms().find((r) => r.id === destination.value);
      if (!room) {
        editStatus("selectRoomOnFloor", true);
        return;
      }
      const boxes = floorBoxes(room);
      void saveShape(room, [...boxes, box], boxes.length, stopRoomDrawing);
    } else if (name.value.trim()) {
      void saveRoom("POST", null, { name: name.value.trim(), floor: floor.name, boxes: [box] }, (saved) => {
        stopRoomDrawing();
        selectBox(saved, 0);
      }, "from-boxes");
    } else {
      editStatus("roomNameRequired", true);
    }
  });

  const editor = $("#box-editor");
  editor.addEventListener("change", (e) => {
    if (e.target.id !== "box-picker") return;
    stopRoomDrawing();
    roomEd.drawing = false;
    selectBox(selectedRoom(), e.target.value === "" ? null : Number(e.target.value));
    editStatus();
    render();
  });
  editor.addEventListener("submit", (e) => {
    e.preventDefault();
    const room = selectedRoom();
    const boxes = floorBoxes(room);
    const { index } = roomEd.box;
    boxes[index] = Object.fromEntries(boxFields.map((k) => [k, e.target.elements[k].valueAsNumber]));
    void saveShape(room, boxes, index);
  });
  editor.addEventListener("click", (e) => {
    if (e.target.id !== "delete-box") return;
    const room = selectedRoom();
    const boxes = floorBoxes(room);
    if (boxes.length <= 1) return;
    boxes.splice(roomEd.box.index, 1);
    void saveShape(room, boxes, Math.min(roomEd.box.index, boxes.length - 1));
  });
}

function startBoxDrag(e, roomEl) {
  if (!roomEd.active || ui.editing || roomEd.drawing) return false;
  const inverse = plan.getScreenCTM().inverse();
  const start = svgPoint(e, plan, inverse);
  if (roomEd.drawingRoom) {
    if (roomEd.draft) return true;
    roomEd.drag = { kind: "room-draw", start, inverse, pointerId: e.pointerId };
  } else {
    const hit = e.target.closest("[data-box]");
    if (!hit || !roomEl) return false;
    const room = selectedRoom();
    const index = Number(hit.dataset.box);
    const box = floorBoxes(room)[index];
    selectBox(room, index);
    editStatus();
    roomEd.drag = {
      kind: e.target.dataset.resize === "box" ? "box-size" : "box-move",
      id: room.id, index, box, start, inverse, pointerId: e.pointerId,
    };
  }
  e.preventDefault();
  plan.setPointerCapture(e.pointerId);
  render();
  return true;
}

function moveBoxDrag(d, point, dx, dy) {
  if (d.kind === "room-draw") {
    const x0 = snap(d.start.x), x1 = snap(point.x);
    const y0 = snap(d.start.y), y1 = snap(point.y);
    d.preview = { x: Math.min(x0, x1), y: Math.min(y0, y1), width: snap(Math.abs(x1 - x0)), depth: snap(Math.abs(y1 - y0)) };
  } else if (d.kind === "box-move") {
    d.preview = { ...d.box, x: snap(d.box.x + dx), y: snap(d.box.y + dy) };
  } else {
    d.preview = { ...d.box, width: Math.max(0.1, snap(d.box.width + dx)), depth: Math.max(0.1, snap(d.box.depth + dy)) };
  }
}

function finishBoxDrag(d, commit) {
  const box = d.preview;
  if (!commit || !box) return false;
  if (d.kind === "room-draw") {
    if (!box.width || !box.depth) return false;
    roomEd.draft = box;
    editStatus();
    render();
    $("#draw-room-form input").focus();
    return true;
  }
  const room = selectedRoom();
  if (room?.id !== d.id) return false;
  const boxes = floorBoxes(room);
  if (!boxes[d.index] || !sameBox(d.box, boxes[d.index])) {
    editStatus("roomShapeChanged", true);
    return false;
  }
  if (sameBox(box, d.box)) return false;
  boxes[d.index] = box;
  void saveShape(room, boxes, d.index);
  return true;
}

const isBoxDrag = (drag) => drag && ["room-draw", "box-move", "box-size"].includes(drag.kind);

function rectAttrs({ x = 0, y = 0, width, depth }) {
  return `x="${x * S}" y="${y * S}" width="${width * S}" height="${depth * S}"`;
}

function resizeHandle(x, y, kind) {
  return `<rect class="resize-handle" data-resize="${kind}" x="${x * S - 9}" y="${y * S - 9}" width="18" height="18" rx="3"/>`;
}

function previewRoom(room) {
  const d = roomEd.drag;
  if (d?.id !== room.id || !d.preview) return room;
  if (["draw", "room-draw", "activity-zone"].includes(d.kind)) return room;
  if (isBoxDrag(d)) {
    const { x, y, width, depth } = d.preview;
    const areas = localBoxes(room).map((box, i) => i === d.index
      ? { x: x - room.plan_x, y: y - room.plan_y, width, depth } : box);
    return { ...room, areas };
  }
  if (d.kind === "zone" || d.kind === "zone-size") {
    const zones = roomZones(room, d.field).map((z, i) => i === d.index ? { ...z, ...d.preview } : z);
    return { ...room, [d.field]: zones, exclusions: d.field === "exclude_zones" ? null : room.exclusions };
  }
  return { ...room, ...d.preview };
}

function startRoomDrag(e, roomEl) {
  const id = roomEl.dataset.room;
  if (!roomEd.active || ui.editing || roomEd.busy) return false;
  if (roomEd.drawing && id !== ui.room) return true;

  const room = ui.state.rooms.find((r) => r.id === id);
  const inverse = plan.getScreenCTM().inverse();
  const start = svgPoint(e, plan, inverse);
  const local = svgPoint(e, roomEl);
  if (roomEd.drawing && (local.x < 0 || local.y < 0 || local.x > room.width || local.y > room.depth)) return true;
  const hit = e.target.matches(".excluded-link")
    ? document.elementsFromPoint(e.clientX, e.clientY).find((el) => !el.matches(".excluded-link") && roomEl.contains(el))
    : e.target;
  const elZone = hit?.closest("[data-zone]");
  const index = elZone ? Number(elZone.dataset.zone) : null;
  const field = roomEd.drawing || elZone?.dataset.zoneField || "zones";
  const resize = e.target.dataset.resize;
  const kind = roomEd.drawing ? "draw"
    : index != null ? (resize === "zone" ? "zone-size" : "zone") : "room";
  selectEditRoom(id, kind === "draw" ? null : index, field);
  if (kind !== "room") roomEd.box = null;
  roomEd.drag = {
    id, kind, field, index, room, zone: roomZones(room, field)[index], start, inverse, local,
    pointerId: e.pointerId,
  };
  e.preventDefault();
  plan.setPointerCapture(e.pointerId);
  render();
  return true;
}

function moveRoomDrag(e) {
  const d = roomEd.drag;
  if (d?.pointerId !== e.pointerId) return;
  const point = svgPoint(e, plan, d.inverse);
  const dx = point.x - d.start.x, dy = point.y - d.start.y;
  if (!d.preview && Math.hypot(dx, dy) < 0.04) return;
  const { room, zone } = d;
  if (isBoxDrag(d)) {
    moveBoxDrag(d, point, dx, dy);
  } else if (d.kind === "activity-zone") {
    const current = selectedRoom();
    if (current?.id !== d.id) return;
    const candidate = {
      ...zone, x: clamp(snap(zone.x + dx), 0, Math.max(0, current.width - zone.width)),
      y: clamp(snap(zone.y + dy), 0, Math.max(0, current.depth - zone.depth)),
    };
    if (canPlaceActivityZone(current, candidate)) d.preview = candidate;
  } else if (d.kind === "room") {
    d.preview = { ox: snap(room.plan_x + dx), oy: snap(room.plan_y + dy) };
  } else if (d.kind === "zone") {
    d.preview = {
      x: clamp(snap(zone.x + dx), 0, Math.max(0, room.width - zone.width)),
      y: clamp(snap(zone.y + dy), 0, Math.max(0, room.depth - zone.depth)),
    };
  } else if (d.kind === "zone-size") {
    d.preview = {
      width: clamp(snap(zone.width + dx), 0.1, Math.max(0.1, room.width - zone.x)),
      depth: clamp(snap(zone.depth + dy), 0.1, Math.max(0.1, room.depth - zone.y)),
    };
  } else {
    const x0 = clamp(snap(d.local.x), 0, room.width);
    const y0 = clamp(snap(d.local.y), 0, room.depth);
    const x1 = clamp(snap(d.local.x + dx), 0, room.width);
    const y1 = clamp(snap(d.local.y + dy), 0, room.depth);
    d.preview = {
      x: Math.min(x0, x1), y: Math.min(y0, y1),
      width: Math.abs(x1 - x0), depth: Math.abs(y1 - y0),
    };
  }
  renderPlan(ui.state);
}

function finishRoomDrag(e) {
  const d = roomEd.drag;
  if (!d || (e && e.pointerId !== d.pointerId)) return;
  if (e?.type === "pointerup") moveRoomDrag(e);
  roomEd.drag = null;
  if (plan.hasPointerCapture(d.pointerId)) plan.releasePointerCapture(d.pointerId);

  if (isBoxDrag(d)) {
    if (!finishBoxDrag(d, e?.type === "pointerup")) render();
    return;
  }
  const room = selectedRoom();
  const p = d.preview;
  if (d.kind === "activity-zone") {
    if (e?.type === "pointerup" && room?.id === d.id && p && !sameZone(p, d.zone) &&
        roomEd.activity.get(room.id) === d.entry && canPlaceActivityZone(room, p)) {
      d.entry.drafts.set(d.key, p);
    }
    render();
    return;
  }
  const { field } = d;
  const privateZone = field === "exclude_zones";
  if (e?.type !== "pointerup" || !p || room?.id !== d.id) {
    render();
    return;
  }
  if (d.kind === "room") {
    if (p.ox === room.plan_x && p.oy === room.plan_y) render();
    else void saveRoom("PUT", room.id, { plan_x: p.ox, plan_y: p.oy });
  } else if (d.kind === "draw") {
    if (p.width < 0.0999 || p.depth < 0.0999) {
      render();
      return;
    }
    const zones = roomZones(room, field).map(zoneData);
    const label = t(privateZone ? "privateZone" : "zone");
    let number = 1;
    while (zones.some((z) => z.name === `${label} ${number}`)) number++;
    zones.push({ name: `${label} ${number}`, ...p });
    void saveRoom("PUT", room.id, { [field]: zones }, () => {
      roomEd.drawing = false;
      if (privateZone) editStatus();
      selectEditRoom(room.id, zones.length - 1, field);
    }).then((saved) => {
      if (saved) $(privateZone ? "#private-zone-name" : "#zone-details input")?.focus();
    });
  } else {
    // Zones have no IDs. Check the zone before replacing it by index.
    const z = roomZones(room, field)[d.index];
    if (!z || !sameZone(z, d.zone)) {
      editStatus("zoneChanged", true,
        privateZone ? "#privacy-status" : "#room-edit-status");
      render();
      return;
    }
    const next = { ...zoneData(z), ...p };
    if (!sameZone(z, next)) {
      const zones = roomZones(room, field).map((item, i) => i === d.index ? next : zoneData(item));
      void saveRoom("PUT", room.id, { [field]: zones });
    } else {
      render();
    }
  }
}

function addRoomAtRight(room) {
  const rooms = visibleRooms();
  const right = rooms.length ? Math.max(...rooms.map((r) => r.plan_x + r.width)) + GAP : 0;
  return { ...room, plan_x: Math.ceil((right - 1e-9) * 10) / 10, plan_y: 0 };
}

function activityEnabled() { return $("#opt-activity").checked; }

function roomSuggestions(room) {
  const entry = roomEd.activity.get(room.id);
  if (!entry?.data || entry.width !== room.width || entry.depth !== room.depth) return [];
  const zones = new Map(entry.data.suggestions.map((zone) => {
    const key = JSON.stringify([zone.posture, zone.x, zone.y, zone.width, zone.depth]);
    return [key, zone];
  }));
  for (const [key, zone] of entry.drafts) zones.set(key, zone);
  return [...zones].map(([key, zone]) => ({ key, zone: localizeSuggestion(zone) }));
}

function canPlaceActivityZone(room, zone) {
  const right = zone.x + zone.width, bottom = zone.y + zone.depth;
  const epsilon = 1e-7;
  if (zone.width <= 0 || zone.depth <= 0 || zone.x < 0 || zone.y < 0 ||
      right > room.width + epsilon || bottom > room.depth + epsilon) return false;
  if (effectiveExclusions(room).some((b) =>
    Math.min(right, b.x + b.width) - Math.max(zone.x, b.x) > epsilon &&
    Math.min(bottom, b.y + b.depth) - Math.max(zone.y, b.y) > epsilon)) return false;

  // A rectangle can span adjacent room boxes. Check each cell between their edges.
  const boxes = localBoxes(room);
  const intervals = (axis, size, start, end) => [
    start, ...boxes.flatMap((b) => [b[axis], b[axis] + b[size]]).filter((edge) => edge > start && edge < end), end,
  ].sort((a, b) => a - b);
  const xs = intervals("x", "width", zone.x, right);
  const ys = intervals("y", "depth", zone.y, bottom);
  return xs.slice(1).every((x, i) => ys.slice(1).every((y, j) => {
    if (x - xs[i] <= epsilon || y - ys[j] <= epsilon) return true;
    const cx = (xs[i] + x) / 2, cy = (ys[j] + y) / 2;
    return boxes.some((b) => cx >= b.x && cx <= b.x + b.width && cy >= b.y && cy <= b.y + b.depth);
  }));
}

function activityZoneMarkup(room) {
  const drag = roomEd.drag?.kind === "activity-zone" && roomEd.drag.id === room.id ? roomEd.drag : null;
  const movable = !ui.editing && !ui.layoutBusy && !roomEd.drawing && !roomEd.drawingRoom && !roomEd.busy && !roomEd.resetting;
  return (drag?.zones ?? roomSuggestions(room)).filter(({ zone }) => !hasSuggestion(room, zone)).map(({ key, zone }) => {
    const moving = drag?.key === key;
    const position = moving && drag.preview ? drag.preview : zone;
    return `<rect class="zone-suggestion${movable ? " activity-zone-movable" : ""}${moving ? " activity-zone-dragging" : ""}"
      data-activity-zone="${esc(key)}" ${rectAttrs(position)} rx="6"><title>${esc(zone.name)}</title></rect>`;
  }).join("");
}

function startActivityZoneDrag(e, roomEl) {
  const target = e.target.closest(".activity-zone-movable");
  if (!target || !activityEnabled() || ui.editing || roomEd.drawing || roomEd.drawingRoom || roomEd.resetting) return false;
  const id = roomEl.dataset.room;
  const room = ui.state.rooms.find((r) => r.id === id);
  if (!room) return false;
  const zones = roomSuggestions(room);
  const candidate = zones.find(({ key }) => key === target.dataset.activityZone);
  if (!candidate) return false;
  const inverse = plan.getScreenCTM().inverse();
  selectEditRoom(id);
  roomEd.drag = {
    id, kind: "activity-zone", ...candidate, zones, entry: roomEd.activity.get(id),
    inverse, start: svgPoint(e, plan, inverse), pointerId: e.pointerId,
  };
  e.preventDefault();
  plan.setPointerCapture(e.pointerId);
  render();
  return true;
}

function localizeSuggestion(suggestion) {
  return { ...suggestion, name: I18n.suggestionLabel(suggestion.name, suggestion.posture) };
}

function hasSuggestion(room, suggestion) {
  return room.zones.some((zone) => sameZone(suggestion, {
    ...zone,
    name: I18n.suggestionLabel(zone.name, suggestion.posture),
  }));
}

function activityImage(room) {
  const entry = roomEd.activity.get(room.id);
  if (!entry?.data || entry.width !== room.width || entry.depth !== room.depth) return "";
  const key = $("#activity-posture").value;
  if (!entry.images.has(key)) {
    const { nx, ny } = entry.data;
    const canvas = document.createElement("canvas");
    canvas.width = nx;
    canvas.height = ny;
    const data = entry.data[key];
    if (!data) return "";
    entry.images.set(key, paintHeat(canvas, data, true));
  }
  return entry.images.get(key);
}

function renderActivityPanel() {
  const room = selectedRoom();
  $("#activity-card").hidden = !room;
  if (!room) return;
  const entry = roomEd.activity.get(room.id);
  const disabled = roomEd.busy || !!roomEd.drag || ui.layoutBusy || !!ui.editing || !!roomEd.resetting;
  const suggestions = roomSuggestions(room);
  const error = entry?.error && t("loadActivityFailed", { detail: entry.error.message });
  const message = error || t(entry?.data ? "noZoneSuggestions" : "loadingActivity");
  renderMarkup($("#activity-suggestions"), `
    ${entry?.error && suggestions.length ? `<p class="hint error">${esc(error)}</p>` : ""}
    ${suggestions.length && activityEnabled() ? `<p class="hint">${th("activityZoneMoveHint")}</p>` : ""}
    ${suggestions.length ? suggestions.map(({ key, zone: s }) => {
      const added = hasSuggestion(room, s);
      const valid = canPlaceActivityZone(room, s);
      return `<div class="suggestion">
        <div><b>${esc(s.name)}</b><div class="empty">${esc(postureLabel(s.posture))} · ${esc(s.minutes)} min</div>
          ${valid || added ? "" : `<p class="hint">${th("activityZoneFit")}</p>`}</div>
        <button type="button" class="small ghost" data-suggestion="${esc(key)}" ${disabled || added || !valid ? "disabled" : ""}>${th(added ? "added" : "add")}</button>
      </div>`;
    }).join("") : `<p class="hint ${entry?.error ? "error" : ""}">${esc(message)}</p>`}`);
  $("#activity-reset").disabled = disabled;
  const errors = activityEnabled() ? visibleRooms().filter((r) => roomEd.activity.get(r.id)?.error) : [];
  const status = $("#activity-status");
  status.textContent = errors.length ? t("loadRoomActivityFailed", { rooms: errors.map((r) => r.name).join(", ") }) : "";
  status.hidden = !errors.length;
}

function refreshActivity() {
  if (!ui.state) return;
  const rooms = activityEnabled() ? visibleRooms() : [selectedRoom()].filter(Boolean);
  for (const room of rooms) {
    if (roomEd.resetting === room.id) continue;
    let entry = roomEd.activity.get(room.id);
    if (entry?.width !== room.width || entry?.depth !== room.depth) {
      entry = { width: room.width, depth: room.depth, requested: 0, drafts: new Map() };
      roomEd.activity.set(room.id, entry);
    }
    if (entry.loading || Date.now() - entry.requested < 10000) continue;
    entry.loading = true;
    entry.requested = Date.now();
    api("GET", `${roomUrl(room.id)}/activity`).then((data) => {
      entry.data = data;
      entry.images = new Map();
      entry.error = "";
    }).catch((err) => {
      entry.error = err;
    }).finally(() => {
      entry.loading = false;
      if (roomEd.activity.get(room.id) !== entry) return;
      renderActivityPanel();
      if (activityEnabled()) renderPlan(ui.state);
    });
  }
}

function toggleZoneDrawing(field) {
  stopRoomDrawing();
  roomEd.box = null;
  roomEd.drawing = roomEd.drawing === field ? false : field;
  roomEd.addingRoom = false;
  selectEditRoom(ui.room);
  editStatus("", false, "#privacy-status");
  const hint = field === "exclude_zones" ? "drawPrivateZone" : "drawZone";
  editStatus(roomEd.drawing ? hint : "");
  render();
}

async function savePrivacySetting(room, update) {
  if (!await saveRoom("PUT", room.id, update)) {
    lastMarkup.delete($("#privacy-controls"));
    renderRoomEditor();
  }
}

function initRoomEditor() {
  initFloorEditor();
  void loadZoneConfig();
  initBoxEditor();
  $("#edit-rooms").addEventListener("click", () => {
    if (roomEd.busy || ui.editing || ui.layoutBusy) return;
    roomEd.active = !roomEd.active;
    if (roomEd.active) void loadZoneConfig();
    stopRoomDrawing();
    roomEd.box = null;
    roomEd.drawing = false;
    roomEd.addingRoom = false;
    selectEditRoom(ui.room);
    editStatus();
    if (roomEd.active && ui.floor === "__all") {
      const floor = ui.state.floors.find((f) => f.name === selectedRoom()?.floor) ?? ui.state.floors[0];
      ui.floor = floor?.id;
      if (floor) setPref("floor", ui.floor);
    }
    finishRoomDrag();
    render();
  });

  $("#new-room").addEventListener("click", () => {
    roomEd.addingRoom = !roomEd.addingRoom;
    stopRoomDrawing();
    roomEd.drawing = false;
    editStatus();
    render();
    if (roomEd.addingRoom) $("#create-room input").focus();
  });

  $("#new-zone").addEventListener("click", () => toggleZoneDrawing("zones"));

  $("#create-room").addEventListener("submit", (e) => {
    e.preventDefault();
    const form = e.target;
    const name = form.elements.name.value.trim();
    const floor = ui.state.floors.find((f) => f.id === ui.floor);
    if (!name || !floor) {
      editStatus("nameAndFloorRequired", true);
      return;
    }
    const { width, depth } = form.elements;
    void saveRoom("POST", null, addRoomAtRight({
      name, floor: floor.name, width: width.valueAsNumber, depth: depth.valueAsNumber,
    }), (room) => {
      roomEd.addingRoom = false;
      form.reset();
      selectEditRoom(room.id);
    });
  });

  const editor = $("#room-editor");
  editor.addEventListener("change", (e) => {
    const room = selectedRoom();
    const input = e.target;
    if (e.target.name === "floor") {
      const input = e.target.form.elements.newFloor;
      input.closest("label").hidden = !!e.target.value;
      input.required = !e.target.value;
      input.disabled = !!e.target.value;
      if (!input.disabled) input.focus();
    } else if (input.form?.id === "zone-details" && (input.name === "allow_lying" || input.name === "bed")) {
      const zone = selectedZone(room, "zones");
      if (!zone) return;
      const form = input.form.elements;
      // A bed is always a place where lying down is normal.
      const bed = form.bed.checked;
      const flags = { allow_lying: bed || form.allow_lying.checked, ...(roomEd.bedSupported && { bed }) };
      const zones = roomZones(room, "zones").map((z, i) => i === roomEd.zone.index ? { ...zoneData(z), ...flags } : zoneData(z));
      void saveRoom("PUT", room.id, { zones });
    } else if (e.target.id === "room-icon") {
      // Stored in this browser only; the server has no icon field.
      setRoomIcon(room, e.target.value);
      render();
    } else if (e.target.id === "room-picker") {
      selectEditRoom(e.target.value);
      editStatus();
      render();
    } else if (input.id === "zone-picker" || input.id === "private-zone-picker") {
      roomEd.drawing = false;
      const field = input.id === "zone-picker" ? "zones" : "exclude_zones";
      selectEditRoom(ui.room, input.value === "" ? null : Number(input.value), field);
      editStatus();
      editStatus("", false, "#privacy-status");
      render();
    } else if (input.dataset.wall) {
      const walls = Array.from(editor.querySelectorAll("[data-wall]:checked"), (box) => box.dataset.wall);
      void savePrivacySetting(room, { shared_walls: walls });
    } else if (input.id === "wall-margin") {
      const margin = input.valueAsNumber;
      if (!Number.isFinite(margin) || margin < 0 || margin > 3) {
        editStatus("invalidWallMargin", true, "#privacy-status");
      } else if (margin !== (room.shared_wall_margin ?? DEFAULT_SHARED_WALL_MARGIN)) {
        void savePrivacySetting(room, { shared_wall_margin: margin });
      } else {
        editStatus("", false, "#privacy-status");
      }
    } else if (input.id === "private-zone-name") {
      const zone = selectedZone(room, "exclude_zones");
      if (!zone) return;
      const name = input.value.trim();
      if (!name) {
        editStatus("privateZoneNameRequired", true, "#privacy-status");
      } else if (name !== zone.name) {
        const zones = roomZones(room, "exclude_zones").map((z, i) => ({
          ...zoneData(z), name: i === roomEd.zone.index ? name : z.name,
        }));
        void savePrivacySetting(room, { exclude_zones: zones });
      } else {
        input.value = name;
        editStatus("", false, "#privacy-status");
      }
    }
  });

  editor.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("#wall-margin, #private-zone-name")) {
      e.preventDefault();
      e.target.blur();
    }
  });

  editor.addEventListener("submit", (e) => {
    if (e.target.id !== "room-details" && e.target.id !== "zone-details") return;
    e.preventDefault();
    const room = selectedRoom();
    const { name, floor, newFloor } = e.target.elements;
    const value = name.value.trim();
    if (!value) {
      editStatus("nameRequired", true);
      return;
    }
    if (e.target.id === "room-details") {
      const destination = floor.value || newFloor.value.trim();
      if (!destination) {
        editStatus("newFloorNameRequired", true);
        return;
      }
      const update = {};
      if (value !== room.name) update.name = value;
      if (destination !== room.floor) update.floor = destination;
      if (Object.keys(update).length) void saveRoom("PUT", room.id, update, (saved) => {
        if (update.floor) roomEd.follow = { name: saved.floor, id: saved.id };
      });
    } else if (selectedZone(room, "zones")) {
      const zones = roomZones(room, "zones").map((z, i) => ({
        ...zoneData(z), name: i === roomEd.zone.index ? value : z.name,
      }));
      void saveRoom("PUT", room.id, { zones });
    }
  });

  editor.addEventListener("click", (e) => {
    const room = selectedRoom();
    if (e.target.id === "new-private-zone") {
      toggleZoneDrawing("exclude_zones");
    } else if (e.target.id === "delete-room" && confirm(t("confirmDeleteRoom", { name: room.name }))) {
      void saveRoom("DELETE", room.id, null, () => selectEditRoom(null));
    } else if (e.target.id === "delete-zone" && selectedZone(room, "zones")) {
      const zones = roomZones(room, "zones").filter((_, i) => i !== roomEd.zone.index).map(zoneData);
      void saveRoom("PUT", room.id, { zones }, () => selectEditRoom(room.id));
    } else if (e.target.id === "delete-private-zone" && selectedZone(room, "exclude_zones")) {
      const zones = roomZones(room, "exclude_zones").filter((_, i) => i !== roomEd.zone.index).map(zoneData);
      void saveRoom("PUT", room.id, { exclude_zones: zones }, () => selectEditRoom(room.id));
    }
  });

  const activity = $("#opt-activity");
  activity.checked = pref("#opt-activity", "false") === "true";
  $("#activity-posture").hidden = !activity.checked;
  activity.addEventListener("change", () => {
    setPref("#opt-activity", String(activity.checked));
    $("#activity-posture").hidden = !activity.checked;
    render();
  });
  $("#activity-posture").addEventListener("change", () => {
    if (ui.state) renderPlan(ui.state);
  });
  $("#activity-suggestions").addEventListener("click", (e) => {
    const button = e.target.closest("[data-suggestion]");
    const room = selectedRoom();
    if (!button || !room) return;
    const suggestion = roomSuggestions(room).find(({ key }) => key === button.dataset.suggestion)?.zone;
    if (!suggestion || hasSuggestion(room, suggestion) || !canPlaceActivityZone(room, suggestion)) return;
    const zones = [...roomZones(room, "zones").map(zoneData), zoneData(suggestion)];
    void saveRoom("PUT", room.id, { zones }, () => {
      roomEd.drawing = false;
      if (roomEd.active) selectEditRoom(room.id, zones.length - 1);
    });
  });
  $("#activity-reset").addEventListener("click", async () => {
    const room = selectedRoom();
    if (!room || roomEd.resetting || !confirm(t("confirmClearActivity", { room: room.name }))) return;
    roomEd.resetting = room.id;
    editStatus("clearingActivity");
    render();
    try {
      await api("DELETE", `${roomUrl(room.id)}/activity`);
      roomEd.activity.delete(room.id);
      editStatus();
    } catch (err) {
      editStatus("clearActivityFailed", true, "#room-edit-status", { detail: err.message });
    } finally {
      roomEd.resetting = null;
      render();
    }
  });
  setInterval(refreshActivity, 1000);
}
