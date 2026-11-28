"use strict";

const roomEd = {
  active: false,
  addingRoom: false,
  drawing: false,
  zone: null,
  drag: null,
  busy: false,
  changes: new Map(),
  follow: null,
  activity: new Map(),
  resetting: null,
};

const snap = (n) => Math.round(n * 10) / 10;
const roomUrl = (id) => `/api/rooms/${encodeURIComponent(id)}`;
const zoneData = ({ name, x, y, width, depth }) => ({ name, x, y, width, depth });
const sameZone = (a, b) => a.name === b.name && ["x", "y", "width", "depth"].every((k) => a[k] === b[k]);
const WALL_LABELS = { top: "boven", bottom: "onder", left: "links", right: "rechts" };
const PRIVACY_FIELDS = ["exclude_zones", "shared_walls", "shared_wall_margin"];
const DEFAULT_SHARED_WALL_MARGIN = 0.75;
const roomZones = (room, field) => room[field] ?? [];

function sameRoomField(live, saved, field) {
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

// De PUT geeft de instellingen terug. De volgende live-update levert de stroken.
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

// Geef geslaagde wijzigingen meteen weer, tot de live-state ze bevestigt.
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
      if (keys.includes("zones")) {
        room.zones = saved.zones.map((z, i) => live?.zones[i] && sameZone(live.zones[i], z) ? live.zones[i] : z);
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

function editStatus(message = "", error = false, target = "#room-edit-status") {
  const el = $(target);
  el.textContent = message;
  el.hidden = !message;
  el.classList.toggle("error", error);
}

async function saveRoom(method, id, body, onSaved) {
  if (roomEd.busy || roomEd.drag || roomEd.resetting || ui.layoutBusy || ui.editing) return false;
  roomEd.busy = true;
  const privacy = PRIVACY_FIELDS.some((k) => Object.hasOwn(body ?? {}, k));
  const status = privacy ? "#privacy-status" : "#room-edit-status";
  editStatus("Opslaan…", false, status);
  render();
  try {
    const saved = await api(method, id ? roomUrl(id) : "/api/rooms", body);
    const key = saved.id ?? id;
    const previous = roomEd.changes.get(key);
    const keys = method === "POST" ? ["name", "floor", "width", "depth", "plan_x", "plan_y", "zones", ...PRIVACY_FIELDS]
      : [...new Set([...(previous?.keys ?? []), ...Object.keys(body ?? {})])];
    roomEd.changes.set(key, { saved: method === "DELETE" ? null : saved, keys, expires: Date.now() + 5000 });
    const old = ui.state.rooms.find((r) => r.id === key);
    if (method === "DELETE" || (old && (saved.width !== old.width || saved.depth !== old.depth))) {
      roomEd.activity.delete(key);
      ui.heatCache.delete(key);
    }
    onSaved?.(saved);
    editStatus("", false, status);
    return true;
  } catch (err) {
    editStatus(`Opslaan mislukt. ${err.message}`, true, status);
    return false;
  } finally {
    roomEd.busy = false;
    render();
  }
}

function selectEditRoom(id, zone = null, field = "zones") {
  if (ui.room !== id) {
    roomEd.drawing = false;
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
  const disabled = roomEd.busy || !!roomEd.drag || !!roomEd.resetting || ui.layoutBusy || !!ui.editing;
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
  el.hidden = !active || !room;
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
    <h3>Ruimte bewerken</h3>
    ${rooms.length > 1 ? `<label class="room-picker">Ruimte op deze verdieping <select id="room-picker">
      ${rooms.map((r) => `<option value="${esc(r.id)}" ${r.id === room.id ? "selected" : ""}>${esc(r.name)}</option>`).join("")}
    </select></label>` : ""}
    <form class="room-form" id="room-details" data-room-id="${esc(room.id)}">
      <fieldset>
        <label>Naam <input type="text" name="name" value="${esc(room.name)}" required></label>
        <label>Verdieping <select name="floor">
          ${options.map((name) => `<option value="${esc(name)}" ${room.floor === name ? "selected" : ""}>${esc(name)}</option>`).join("")}
          <option value="">nieuwe verdieping…</option>
        </select></label>
        <label hidden>Nieuwe verdieping <input type="text" name="newFloor" disabled></label>
        <div class="row">
          <button type="submit">Opslaan</button>
          <button type="button" class="link" id="delete-room">ruimte verwijderen</button>
        </div>
      </fieldset>
    </form>
    ${room.zones.length ? `<label class="zone-picker">Zone <select id="zone-picker">
      <option value="">kies een zone</option>
      ${room.zones.map((z, i) => `<option value="${i}" ${zone && roomEd.zone.index === i ? "selected" : ""}>${esc(z.name)}</option>`).join("")}
    </select></label>` : ""}
    ${zone ? `<form id="zone-details" class="room-form">
      <fieldset>
        <label>Zonenaam <input type="text" name="name" value="${esc(zone.name)}" required></label>
        <div class="row">
          <button type="submit">Opslaan</button>
          <button type="button" class="link" id="delete-zone">zone verwijderen</button>
        </div>
      </fieldset>
    </form>` : ""}`);
  const exclusions = roomZones(room, "exclude_zones");
  const privateZone = selectedZone(room, "exclude_zones");
  renderMarkup(privacy, `
    <fieldset class="privacy-fields" data-room-id="${esc(room.id)}" aria-labelledby="privacy-title" aria-describedby="privacy-hint">
      <div class="shared-walls">
        ${Object.entries(WALL_LABELS).map(([wall, label]) => `
          <label><input type="checkbox" data-wall="${wall}" ${room.shared_walls?.includes(wall) ? "checked" : ""}> ${label}</label>
        `).join("")}
      </div>
      <label class="wall-margin">Marge gedeelde muur (m)
        <input type="number" id="wall-margin" min="0" max="3" step="0.05" value="${room.shared_wall_margin ?? DEFAULT_SHARED_WALL_MARGIN}" required>
      </label>
      <button type="button" id="new-private-zone" class="small ghost" aria-pressed="${roomEd.drawing === "exclude_zones"}">+ Privézone</button>
      ${exclusions.length ? `<label class="zone-picker">Privézone <select id="private-zone-picker">
        <option value="">kies een privézone</option>
        ${exclusions.map((z, i) => `<option value="${i}" ${privateZone && roomEd.zone.index === i ? "selected" : ""}>${esc(z.name)}</option>`).join("")}
      </select></label>` : ""}
      ${privateZone ? `<label class="private-zone-name">Naam privézone
        <input type="text" id="private-zone-name" value="${esc(privateZone.name)}" required>
      </label>
      <button type="button" class="link" id="delete-private-zone">privézone verwijderen</button>` : ""}
    </fieldset>`);
  for (const field of el.querySelectorAll("fieldset, #room-picker, #zone-picker")) field.disabled = disabled;
}

function rectAttrs({ x = 0, y = 0, width, depth }) {
  return `x="${x * S}" y="${y * S}" width="${width * S}" height="${depth * S}"`;
}

function resizeHandle(x, y, kind) {
  return `<rect class="resize-handle" data-resize="${kind}" x="${x * S - 9}" y="${y * S - 9}" width="18" height="18" rx="3"/>`;
}

function previewRoom(room) {
  const d = roomEd.drag;
  if (d?.id !== room.id || !d.preview) return room;
  if (d.kind === "draw") return room;
  if (d.kind === "zone" || d.kind === "zone-size") {
    const zones = roomZones(room, d.field).map((z, i) => i === d.index ? { ...z, ...d.preview } : z);
    return { ...room, [d.field]: zones, exclusions: d.field === "exclude_zones" ? null : room.exclusions };
  }
  return { ...room, ...d.preview, exclusions: d.kind === "room-size" ? null : room.exclusions };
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
  const kind = roomEd.drawing ? "draw" : resize === "room" ? "room-size"
    : index != null ? (resize === "zone" ? "zone-size" : "zone") : "room";
  selectEditRoom(id, kind === "draw" ? null : index, field);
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
  if (d.kind === "room") {
    d.preview = { ox: snap(room.plan_x + dx), oy: snap(room.plan_y + dy) };
  } else if (d.kind === "room-size") {
    d.preview = { width: Math.max(1, snap(room.width + dx)), depth: Math.max(1, snap(room.depth + dy)) };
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

  const room = selectedRoom();
  const p = d.preview;
  const { field } = d;
  const privateZone = field === "exclude_zones";
  if (e?.type !== "pointerup" || !p || room?.id !== d.id) {
    render();
    return;
  }
  if (d.kind === "room") {
    if (p.ox === room.plan_x && p.oy === room.plan_y) render();
    else void saveRoom("PUT", room.id, { plan_x: p.ox, plan_y: p.oy });
  } else if (d.kind === "room-size") {
    if (p.width === room.width && p.depth === room.depth) render();
    else void saveRoom("PUT", room.id, p);
  } else if (d.kind === "draw") {
    if (p.width < 0.0999 || p.depth < 0.0999) {
      render();
      return;
    }
    const zones = roomZones(room, field).map(zoneData);
    const label = privateZone ? "Privézone" : "Zone";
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
    // Een zone heeft geen eigen id. Controleer de zone vóór het vervangen op index.
    const z = roomZones(room, field)[d.index];
    if (!z || !sameZone(z, d.zone)) {
      editStatus("De zone is gewijzigd. Selecteer de zone opnieuw.", true,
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

function roomSuggestions(id) {
  return roomEd.activity.get(id)?.data?.suggestions ?? [];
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
    entry.images.set(key, paintHeat(canvas, entry.data[key], true));
  }
  return entry.images.get(key);
}

function renderActivityPanel() {
  const room = selectedRoom();
  $("#activity-card").hidden = !room;
  if (!room) return;
  const entry = roomEd.activity.get(room.id);
  const disabled = roomEd.busy || !!roomEd.drag || ui.layoutBusy || !!ui.editing || !!roomEd.resetting;
  const suggestions = roomSuggestions(room.id);
  const message = entry?.error ?? (entry?.data ? "Nog geen zones voorgesteld." : "Activiteit laden…");
  renderMarkup($("#activity-suggestions"), `
    ${entry?.error && suggestions.length ? `<p class="hint error">${esc(entry.error)}</p>` : ""}
    ${suggestions.length ? suggestions.map((s, i) => {
      const added = room.zones.some((z) => sameZone(z, s));
      return `<div class="suggestion">
        <div><b>${esc(s.name)}</b><div class="empty">${esc(postureLabel(s.posture))} · ${esc(s.minutes)} min</div></div>
        <button type="button" class="small ghost" data-suggestion="${i}" ${disabled || added ? "disabled" : ""}>${added ? "Toegevoegd" : "toevoegen"}</button>
      </div>`;
    }).join("") : `<p class="hint ${entry?.error ? "error" : ""}">${esc(message)}</p>`}`);
  $("#activity-reset").disabled = disabled;
  const errors = activityEnabled() ? visibleRooms().filter((r) => roomEd.activity.get(r.id)?.error) : [];
  const status = $("#activity-status");
  status.textContent = errors.length ? `Activiteit laden mislukt voor ${errors.map((r) => r.name).join(", ")}.` : "";
  status.hidden = !errors.length;
}

function refreshActivity() {
  if (!ui.state) return;
  const rooms = activityEnabled() ? visibleRooms() : [selectedRoom()].filter(Boolean);
  for (const room of rooms) {
    if (roomEd.resetting === room.id) continue;
    let entry = roomEd.activity.get(room.id);
    if (entry?.width !== room.width || entry?.depth !== room.depth) {
      entry = { width: room.width, depth: room.depth, requested: 0 };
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
      entry.error = `Activiteit laden mislukt. ${err.message}`;
    }).finally(() => {
      entry.loading = false;
      if (roomEd.activity.get(room.id) !== entry) return;
      renderActivityPanel();
      if (activityEnabled()) renderPlan(ui.state);
    });
  }
}

function toggleZoneDrawing(field) {
  roomEd.drawing = roomEd.drawing === field ? false : field;
  roomEd.addingRoom = false;
  selectEditRoom(ui.room);
  editStatus("", false, "#privacy-status");
  const label = field === "exclude_zones" ? "privézone" : "zone";
  editStatus(roomEd.drawing ? `Sleep binnen de geselecteerde ruimte om een ${label} te tekenen.` : "");
  render();
}

async function savePrivacySetting(room, update) {
  if (!await saveRoom("PUT", room.id, update)) {
    lastMarkup.delete($("#privacy-controls"));
    renderRoomEditor();
  }
}

function initRoomEditor() {
  $("#edit-rooms").addEventListener("click", () => {
    if (roomEd.busy || ui.editing || ui.layoutBusy) return;
    roomEd.active = !roomEd.active;
    roomEd.drawing = false;
    roomEd.addingRoom = false;
    selectEditRoom(ui.room);
    editStatus();
    if (roomEd.active && ui.floor === "__all") {
      const floor = ui.state.floors.find((f) => f.name === selectedRoom()?.floor) ?? ui.state.floors[0];
      ui.floor = floor.id;
      setPref("floor", ui.floor);
    }
    finishRoomDrag();
    render();
  });

  $("#new-room").addEventListener("click", () => {
    roomEd.addingRoom = !roomEd.addingRoom;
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
      editStatus("Vul een naam in en kies een verdieping.", true);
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
        editStatus("Vul een marge tussen 0 en 3 m in.", true, "#privacy-status");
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
        editStatus("Vul een naam voor de privézone in.", true, "#privacy-status");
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
    e.preventDefault();
    const room = selectedRoom();
    const { name, floor, newFloor } = e.target.elements;
    const value = name.value.trim();
    if (!value) {
      editStatus("Vul een naam in.", true);
      return;
    }
    if (e.target.id === "room-details") {
      const destination = floor.value || newFloor.value.trim();
      if (!destination) {
        editStatus("Vul de naam van de nieuwe verdieping in.", true);
        return;
      }
      const update = {};
      if (value !== room.name) update.name = value;
      if (destination !== room.floor) update.floor = destination;
      if (Object.keys(update).length) void saveRoom("PUT", room.id, update, (saved) => {
        if (update.floor) roomEd.follow = { name: saved.floor, id: saved.id };
      });
    } else if (selectedZone(room, "zones")) {
      const zones = room.zones.map((z, i) => ({
        ...zoneData(z), name: i === roomEd.zone.index ? value : z.name,
      }));
      void saveRoom("PUT", room.id, { zones });
    }
  });

  editor.addEventListener("click", (e) => {
    const room = selectedRoom();
    if (e.target.id === "new-private-zone") {
      toggleZoneDrawing("exclude_zones");
    } else if (e.target.id === "delete-room" && confirm(`Ruimte ‘${room.name}’ verwijderen?`)) {
      void saveRoom("DELETE", room.id, null, () => selectEditRoom(null));
    } else if (e.target.id === "delete-zone" && selectedZone(room, "zones")) {
      const zones = room.zones.filter((_, i) => i !== roomEd.zone.index).map(zoneData);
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
    const suggestion = roomSuggestions(room.id)[Number(button.dataset.suggestion)];
    if (!suggestion || room.zones.some((z) => sameZone(z, suggestion))) return;
    const zones = [...room.zones.map(zoneData), zoneData(suggestion)];
    void saveRoom("PUT", room.id, { zones }, () => {
      roomEd.drawing = false;
      if (roomEd.active) selectEditRoom(room.id, zones.length - 1);
    });
  });
  $("#activity-reset").addEventListener("click", async () => {
    const room = selectedRoom();
    if (!room || roomEd.resetting || !confirm(`Activiteit in ‘${room.name}’ wissen?`)) return;
    roomEd.resetting = room.id;
    editStatus("Activiteit wissen…");
    render();
    try {
      await api("DELETE", `${roomUrl(room.id)}/activity`);
      roomEd.activity.delete(room.id);
      editStatus();
    } catch (err) {
      editStatus(`Activiteit wissen mislukt. ${err.message}`, true);
    } finally {
      roomEd.resetting = null;
      render();
    }
  });
  setInterval(refreshActivity, 1000);
}
