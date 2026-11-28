"use strict";

const S = 100;          // svg-eenheden per meter
const GAP = 0.6;        // meter tussen automatisch geplaatste ruimtes
const PAD = 0.5;
const HEADROOM = 1.8;  // meter boven de bovenste ruimte voor de staande skeletten
const PERSON_COLORS = ["#e0702b", "#2b7de0", "#2f9e6a", "#c2453a", "#9a5bd1", "#c9821a", "#1d9aa8", "#d14f8f"];

const ui = {
  liveState: null,
  state: null,
  floor: null,          // id van geselecteerde verdieping of "__all"
  room: null,           // id van geselecteerde ruimte
  editing: null,        // room id in bewerkmodus
  editNodes: [],
  layoutBusy: false,
  drag: null,
  heatCache: new Map(),
};

const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v, d = 1) => (v == null ? "–" : Number(v).toFixed(d));
const color = (id) => PERSON_COLORS[((Number(id) - 1) % PERSON_COLORS.length + PERSON_COLORS.length) % PERSON_COLORS.length] ?? PERSON_COLORS[0];
const postureLabel = (p) => {
  const key = canonicalPosture(p);
  return tr(key, legacyPosture(key));
};
const pref = (k, d) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } };
const setPref = (k, v) => { try { localStorage.setItem(k, v); } catch { /* geen opslag */ } };
const language = pref("language", navigator.language).toLowerCase().split("-")[0];
const tr = (en, nl) => language === "nl" ? nl : en;
$("#flash-link").textContent = tr("Install ESP32 firmware", "ESP32-firmware installeren");
const plan = $("#plan");
const excludedLinkTooltip = $("#excluded-link-tooltip");
const skeletons = new PlanSkeletons($("#plan-skeletons"), S, color, postureLabel);
const lastMarkup = new WeakMap();

function renderMarkup(el, html) {
  if (lastMarkup.get(el) === html) return;
  el.innerHTML = html;
  lastMarkup.set(el, html);
}

// ------------------------------------------------------------------ websocket
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { $("#conn").classList.add("ok"); $("#conn .txt").textContent = "live"; };
  ws.onclose = () => {
    $("#conn").classList.remove("ok"); $("#conn .txt").textContent = "verbinding verbroken";
    setTimeout(connect, 2000);
  };
  ws.onmessage = (ev) => { ui.liveState = JSON.parse(ev.data); render(); };
}

async function api(method, url, body) {
  const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) {
    const { detail } = await r.json().catch(() => ({}));
    const message = Array.isArray(detail) ? detail.map(({ loc, msg }) => `${loc.slice(1).join(".")}: ${msg}`).join("; ") : detail;
    throw new Error(message || r.statusText);
  }
  return r.json();
}

// ------------------------------------------------------------------- render
function render() {
  if (!ui.liveState) return;
  const st = ui.state = applyFloorChanges(applyRoomChanges(ui.liveState));
  if (roomEd.follow) {
    const floor = st.floors.find((f) => f.name === roomEd.follow.name);
    if (floor) {
      ui.floor = floor.id;
      setPref("floor", floor.id);
      selectEditRoom(roomEd.follow.id);
      roomEd.follow = null;
    }
  }
  if (!ui.floor || (ui.floor !== "__all" && !st.floors.some((f) => f.id === ui.floor))) {
    ui.floor = pref("floor", st.floors[0]?.id);
    if (ui.floor !== "__all" && !st.floors.some((f) => f.id === ui.floor)) ui.floor = st.floors[0]?.id;
  }
  if (ui.floor === "__all" && !st.floors.length) ui.floor = null;
  const rooms = visibleRooms();
  if (!rooms.some((r) => r.id === ui.room)) {
    selectEditRoom(rooms.find((r) => r.id === pref("room", null))?.id ?? rooms[0]?.id ?? null);
  }
  if (ui.editing && ui.editing !== ui.room) {
    finishDrag();
    ui.editing = null;
    ui.editNodes = [];
  }
  renderHouse(st);
  renderFloors(st);
  renderFloorEditor();
  refreshActivity();
  renderPlan(st);
  skeletons.sync(st.rooms);
  renderRoomCard();
  renderStatus(st);
  if (!ui.editing) renderNodes(st);
  renderNodeWarnings();
  renderUnknown(st);
  updateLayoutControls();
  renderLinks(st);
  renderRoomEditor();
  renderActivityPanel();
}

function renderHouse(st) {
  const pc = st.posture_counts;
  const parts = [`<span class="pill ${st.presence ? "on" : ""}">${st.presence ? "Iemand thuis" : "Niemand thuis"}</span>`,
    `<span class="pill">${esc(st.count)} ${st.count === 1 ? "persoon" : "personen"}</span>`];
  for (const p of Object.keys(pc)) {
    if (pc[p]) parts.push(`<span class="pill">${esc(pc[p])}× ${esc(postureLabel(p))}</span>`);
  }
  $("#house").innerHTML = parts.join("");
}

function renderFloors(st) {
  const btn = (id, name, count, presence) =>
    `<button data-floor="${esc(id)}" class="${ui.floor === id ? "active" : ""}" aria-pressed="${ui.floor === id}"
      ${id !== ui.floor && (ui.editing || ui.layoutBusy || roomEd.busy || roomEd.drag || (roomEd.active && id === "__all")) ? "disabled" : ""}>${esc(name)}
      <span class="badge">${presence ? "● " : ""}${esc(count)}</span></button>`;
  let html = st.floors.map((f) => btn(f.id, f.name, f.count, f.presence)).join("");
  if (st.floors.length > 1) html += btn("__all", "Alle verdiepingen", st.count, st.presence);
  html += `<button type="button" id="new-floor" aria-expanded="${floorEd.creating}"
    aria-controls="floor-form" ${floorControlsLocked() ? "disabled" : ""}>${tr("+ Floor", "+ Verdieping")}</button>`;
  renderMarkup($("#floors"), html);
}

function visibleRooms() {
  const st = ui.state;
  const floor = selectedFloor();
  return ui.floor === "__all" ? st.rooms : st.rooms.filter((r) => floor?.name === r.floor);
}

function placeRooms(rooms) {
  return rooms.map((r) => ({ ...r, ox: r.plan_x, oy: r.plan_y }));
}

function layoutAll() {
  const st = ui.state;
  if (ui.floor !== "__all") return { blocks: [{ floor: null, rooms: placeRooms(visibleRooms()), oy: 0 }] };
  // alle verdiepingen onder elkaar, hoogste verdieping bovenaan
  const blocks = [];
  let oy = 0;
  for (const f of [...st.floors].sort((a, b) => b.level - a.level)) {
    const rooms = placeRooms(st.rooms.filter((r) => r.floor === f.name));
    if (!rooms.length) continue;
    const top = Math.min(...rooms.map((r) => r.oy));
    const h = Math.max(...rooms.map((r) => r.oy + r.depth));
    blocks.push({ floor: f, rooms, oy: oy - top, titleY: oy - 0.2 });
    oy += h - top + 2.5;
  }
  return { blocks };
}

function heatImage(room) {
  const { nx, ny, data } = room.image;
  let c = ui.heatCache.get(room.id);
  if (!c || c.width !== nx || c.height !== ny) {
    c = document.createElement("canvas"); c.width = nx; c.height = ny; ui.heatCache.set(room.id, c);
  }
  return paintHeat(c, data);
}

function paintHeat(canvas, data, activity = false) {
  const ctx = canvas.getContext("2d");
  const img = ctx.createImageData(canvas.width, canvas.height);
  for (let i = 0; i < data.length; i++) {
    const v = data[i] / 255;
    img.data[i * 4] = activity ? 35 : 224;
    img.data[i * 4 + 1] = activity ? 155 - 75 * v : 112 - 50 * v;
    img.data[i * 4 + 2] = activity ? 222 : 43;
    img.data[i * 4 + 3] = Math.round(200 * Math.pow(v, 1.3));
  }
  ctx.putImageData(img, 0, 0);
  return canvas.toDataURL();
}

function nodeClass(z) { return z <= 0.8 ? "low" : z >= 1.2 ? "high" : "mid"; }

function privacyAreas(room) {
  return effectiveExclusions(room).map((z) => {
    const x = Math.max(0, z.x), y = Math.max(0, z.y);
    const width = Math.min(room.width, z.x + z.width) - x;
    const depth = Math.min(room.depth, z.y + z.depth) - y;
    if (width <= 0 || depth <= 0) return "";
    return `<g class="privacy-area">
      <rect ${rectAttrs({ x, y, width, depth })}/>
      <text x="${clamp(x + width / 2, 0.2, room.width - 0.2) * S}"
        y="${clamp(y + depth / 2, 0.09, room.depth - 0.09) * S}">privé</text>
    </g>`;
  }).join("");
}

function sharedWallLines(room) {
  const w = room.width * S, d = room.depth * S;
  const edges = { top: `M0 0H${w}`, bottom: `M0 ${d}H${w}`, left: `M0 0V${d}`, right: `M${w} 0V${d}` };
  return (room.shared_walls ?? []).map((wall) =>
    `<path class="shared-wall" d="${edges[wall]}"/>`).join("");
}

function planZones(room, editable) {
  const zones = room.zones.map((z, i) => ({
    z, i, field: "zones", label: `<text class="zone-name" x="${z.x * S + 8}" y="${z.y * S + 18}">${esc(z.name)}${z.count ? ` · ${esc(z.count)}` : ""}</text>`,
  }));
  if (editable) {
    for (const [i, z] of roomZones(room, "exclude_zones").entries()) {
      zones.push({ z, i, field: "exclude_zones", label: "" });
    }
  }
  let markup = "", selectedMarkup = "";
  for (const { z, i, field, label } of zones) {
    const selected = editable && roomEd.zone?.room === room.id && roomEd.zone.field === field && roomEd.zone.index === i;
    const rect = `<rect class="zone-rect ${z.occupied ? "on" : ""} ${field === "exclude_zones" ? "private-zone-rect" : ""} ${selected ? "zone-selected" : ""}"
      data-zone="${i}" data-zone-field="${field}" ${rectAttrs(z)} rx="6"/>${label}`;
    if (selected) selectedMarkup = rect;
    else markup += rect;
  }
  return markup + selectedMarkup;
}

function planLinks(room, nodes, linkScore) {
  const pos = new Map(nodes.map((n) => [n.mac, n]));
  const excluded = new Set(room.excluded_links ?? []);
  const keys = [...room.links.filter((key) => !excluded.has(key)), ...excluded];
  return keys.map((key) => {
    const [tx, rx] = key.split(">");
    const a = pos.get(tx), b = pos.get(rx);
    if (!a || !b) return "";
    const points = `x1="${a.x * S}" y1="${a.y * S}" x2="${b.x * S}" y2="${b.y * S}"`;
    if (excluded.has(key)) {
      return `<line class="link-line excluded-link" ${points} role="img" aria-label="${esc(excludedLinkTooltip.textContent)}"/>`;
    }
    const l = linkScore.get(key);
    if (!l) return "";
    const s = Math.min((l.score ?? 0) / 6, 1);
    return `<line class="link-line" ${points} stroke="${s > 0.15 ? "var(--accent)" : "var(--muted)"}"
      stroke-width="${1 + 4 * s}" opacity="${0.15 + 0.7 * s}"/>`;
  }).join("");
}

function shapePaths(boxes) {
  // Use the rectangle edges as grid lines. A segment is on the perimeter
  // exactly when it has floor area on one side.
  const px = (m) => Number((m * S).toFixed(7));
  const edges = boxes.map(({ x, y, width, depth }) => [px(x), px(y), px(x + width), px(y + depth)]);
  const coords = (axis) => [...new Set(edges.flatMap((b) => [b[axis], b[axis + 2]]))].sort((a, b) => a - b);
  const xs = coords(0), ys = coords(1);
  const cells = ys.slice(1).map(() => new Uint8Array(xs.length - 1));
  let fill = "", outline = "";
  for (const [x0, y0, x1, y1] of edges) {
    fill += `M${x0} ${y0}H${x1}V${y1}H${x0}Z`;
    const left = xs.indexOf(x0), right = xs.indexOf(x1);
    for (let row = ys.indexOf(y0); row < ys.indexOf(y1); row++) cells[row].fill(1, left, right);
  }
  for (const [row, cols] of cells.entries()) {
    const y = ys[row], bottom = ys[row + 1];
    for (let col = 0; col < cols.length; col++) {
      if (!cols[col]) continue;
      const x = xs[col], right = xs[col + 1];
      if (!cells[row - 1]?.[col]) outline += `M${x} ${y}H${right}`;
      if (!cells[row + 1]?.[col]) outline += `M${x} ${bottom}H${right}`;
      if (!cols[col - 1]) outline += `M${x} ${y}V${bottom}`;
      if (!cols[col + 1]) outline += `M${right} ${y}V${bottom}`;
    }
  }
  return { fill, outline };
}

function renderMeterGrid(visible) {
  const { x, y, width, height } = plan.viewBox.baseVal;
  let grid = "";
  if (visible) {
    grid = `<rect x="${x}" y="${y}" width="${width}" height="${height}" fill="url(#meter-grid)"/>`;
    const step = Math.max(1, Math.ceil(Math.max(width, height) / (20 * S))) * S;
    for (let tick = Math.ceil((x + 10) / step) * step; tick < x + width - 25; tick += step) {
      grid += `<text x="${tick + 3}" y="${y + 17}">${tick / S} m</text>`;
    }
    for (let tick = Math.ceil((y + 25) / step) * step; tick < y + height - 5; tick += step) {
      grid += `<text x="${x + 6}" y="${tick - 4}">${tick / S} m</text>`;
    }
  }
  renderMarkup($("#plan-grid"), grid);
}

function planBoxes(room) {
  const index = roomEd.box?.room === room.id ? roomEd.box.index : null;
  return localBoxes(room).map((b, i) =>
    `<rect class="room-box ${index === i ? "box-selected" : ""}" data-box="${i}" ${rectAttrs(b)}/>`).join("");
}

function renderBoxPreview() {
  const drag = roomEd.drag;
  const box = isBoxDrag(drag) ? drag.preview : roomEd.draft;
  const drawing = drag?.kind === "room-draw" || !!roomEd.draft;
  renderMarkup($("#room-draft"), box ? `
    ${drawing ? `<rect class="room-draft-box" ${rectAttrs(box)}/>` : ""}
    <text class="box-dimensions" x="${box.x * S + 6}" y="${box.y * S - 8}">
      ${fmt(box.width, 2)} × ${fmt(box.depth, 2)} m
    </text>` : "");
}

function renderPlan(st) {
  const { blocks } = layoutAll();
  const showHeat = $("#opt-heat").checked, showLinks = $("#opt-links").checked, showTruth = $("#opt-truth").checked;
  const showActivity = activityEnabled();
  if (!showLinks) excludedLinkTooltip.hidden = true;
  plan.classList.toggle("layout-editing", roomEd.active && !ui.editing);
  plan.classList.toggle("zone-drawing", !!roomEd.drawing);
  plan.classList.toggle("room-drawing", roomEd.drawingRoom && !ui.editing);
  const linkScore = new Map(st.links.map((l) => [`${l.tx}>${l.rx}`, l]));
  const rooms = blocks.flatMap((b) => b.rooms);
  const minX = rooms.length ? Math.min(...rooms.map((r) => r.ox)) : 0;
  const origins = new Map();
  let minY = Infinity, maxX = -Infinity, maxY = -Infinity, out = "", foreground = "";

  for (const b of blocks) {
    if (b.floor) out += `<text class="room-name" x="${(minX - PAD) * S + 10}" y="${b.titleY * S}">${esc(b.floor.name)}</text>`;
    for (const base of b.rooms) {
      const clip = `room-shape-${origins.size}`;
      const r = previewRoom(base);
      const y = r.oy + b.oy;
      origins.set(r.id, { x: r.ox, y });
      const ox = r.ox * S, oy = y * S;
      minY = Math.min(minY, y);
      maxX = Math.max(maxX, r.ox + r.width);
      maxY = Math.max(maxY, y + r.depth);
      const editing = ui.editing === r.id;
      const nodes = editing ? ui.editNodes : r.nodes;
      const online = st.online || {};
      const selected = ui.room === r.id;
      const editable = roomEd.active && !ui.editing;
      const boxes = localBoxes(r);
      const { fill, outline } = shapePaths(boxes);
      let g = `<g class="room ${r.presence ? "on" : ""} ${selected ? "selected" : ""} ${editing ? "editing" : ""}"
                 data-room="${esc(r.id)}" transform="translate(${ox},${oy})">
        <clipPath id="${clip}"><path d="${fill}"/></clipPath>
        <path class="room-rect" d="${fill}"/>
        <g clip-path="url(#${clip})">`;
      const heatLayer = (url) => `<image class="plan-heat" href="${url}" ${rectAttrs(r)} preserveAspectRatio="none"/>`;
      if (showHeat && r.image) g += heatLayer(heatImage(r));
      if (showActivity) {
        const image = activityImage(base);
        if (image) g += heatLayer(image);
        for (const z of roomSuggestions(r.id)) g += `<rect class="zone-suggestion" ${rectAttrs(z)} rx="6"/>`;
      }
      g += privacyAreas(r);
      g += `</g><path class="room-outline" d="${outline}"/>`;
      if (editable && selected && !roomEd.drawing && !roomEd.drawingRoom) g += planBoxes(r);
      g += planZones(r, editable);
      if (showLinks) g += planLinks(r, nodes, linkScore);
      g += sharedWallLines(r);
      for (const n of nodes) {
        const off = !editing && online[n.mac] === false;
        g += `<circle class="n-dot ${nodeClass(n.z)} ${off ? "offline" : ""}" data-mac="${esc(n.mac)}" cx="${n.x * S}" cy="${n.y * S}" r="${editing ? 11 : 8}"/>
              <text class="n-label" x="${n.x * S + 12}" y="${n.y * S - 10}">${esc(n.id)} · ${fmt(n.z)}m</text>`;
      }
      if (showTruth && r.simulation) {
        for (const t of r.simulation) {
          g += `<circle class="truth" cx="${t.x * S}" cy="${t.y * S}" r="24"/>
                <text class="truth-label" x="${t.x * S + 26}" y="${t.y * S + 4}">sim: ${esc(postureLabel(t.posture))}</text>`;
        }
      }
      const labelBox = boxes.reduce((a, b) => b.y < a.y || (a.y === b.y && b.x < a.x) ? b : a);
      const labelX = labelBox.x * S + 14, labelY = labelBox.y * S;
      g += `<text class="room-name" x="${labelX}" y="${labelY + 28}">${esc(r.name)}</text>
            <text class="room-sub" x="${labelX}" y="${labelY + 48}">${r.presence ? `${esc(r.count)} ${r.count === 1 ? "persoon" : "personen"}` : "leeg"}</text>`;
      if (editable && selected && !roomEd.drawing && !roomEd.drawingRoom) {
        const index = roomEd.box?.room === r.id ? roomEd.box.index : null;
        const box = boxes[index];
        if (box) g += `<g data-box="${index}">${resizeHandle(box.x + box.width, box.y + box.depth, "box")}</g>`;
        const z = selectedZone(r);
        if (z) {
          const { index, field } = roomEd.zone;
          g += `<g data-zone="${index}" data-zone-field="${field}">${resizeHandle(z.x + z.width, z.y + z.depth, "zone")}</g>`;
        }
      }
      const drag = roomEd.drag;
      if (drag?.id === r.id && drag.kind === "draw" && drag.preview) {
        g += `<rect class="zone-preview ${drag.field === "exclude_zones" ? "private-zone-preview" : ""}" ${rectAttrs(drag.preview)} rx="6"/>`;
      }
      if (editable && selected) foreground = g + "</g>";
      else out += g + "</g>";
    }
  }
  const sidePad = roomEd.drawingRoom ? 4.5 : 1;
  const topPad = roomEd.drawingRoom ? 4.5 : HEADROOM;
  const bottomPad = roomEd.drawingRoom ? 4.5 : 0.95;
  if (!roomEd.drag) plan.setAttribute("viewBox", rooms.length
    ? `${(minX - sidePad) * S} ${(minY - topPad) * S} ${(maxX - minX + 2 * sidePad) * S} ${(maxY - minY + topPad + bottomPad) * S}`
    : selectedFloor() ? "-50 -50 700 500" : "0 0 100 100");
  renderMarkup($("#plan-rooms"), out + foreground);
  renderMeterGrid(roomEd.active && !ui.editing && !!selectedFloor());
  renderBoxPreview();
  skeletons.setLayout(origins);
}

function selectedRoom() { return ui.state?.rooms.find((r) => r.id === ui.room); }

function renderRoomCard() {
  const r = selectedRoom();
  const el = $("#room-card");
  if (!r) { renderMarkup(el, `<p class="empty">Geen ruimte geselecteerd</p>`); return; }
  const persons = r.persons.length ? r.persons.map((p) => `
    <div class="p-row" style="color:${color(p.id)}">
      <svg viewBox="-100 -180 200 235" aria-hidden="true"><use href="#${skeletons.symbolId(r.id, p.id)}"/></svg>
      <div><b>${esc(p.label)}</b> – ${esc(postureLabel(p.posture))}
        <div class="meta">(${fmt(p.x)}, ${fmt(p.y)}) m · ${fmt(p.speed)} m/s · ${esc(p.method)}</div></div>
      <div class="conf" title="zekerheid ${Math.round(p.confidence * 100)}%"><i style="width:${clamp(p.confidence * 100, 0, 100)}%"></i></div>
    </div>`).join("") : `<p class="empty">${r.presence ? "Aanwezigheid gedetecteerd, positie onzeker" : "Niemand gedetecteerd"}</p>`;
  renderMarkup(el, `
    <div class="room-head"><h2>${esc(r.name)}</h2><span class="pill ${r.presence ? "on" : ""}">${r.presence ? "bezet" : "leeg"}</span></div>
    <div class="meta empty">${esc(r.floor)} · ${fmt(r.width)} × ${fmt(r.depth)} m · ${r.nodes.length} nodes · ${r.links.length} actieve links</div>
    ${(r.warnings ?? []).map((warning) => `<p class="node-warning">${esc(warning)}</p>`).join("")}
    <div class="stats">
      <div class="stat"><b>${esc(r.count)}</b><span>personen</span></div>
      <div class="stat"><b>${fmt(r.motion_level)}</b><span>beweging</span></div>
      <div class="stat"><b>${r.zones.filter((z) => z.occupied).length}/${r.zones.length}</b><span>zones bezet</span></div>
    </div>
    <div class="persons">${persons}</div>`);
}

function renderStatus(st) {
  const c = st.calibration, t = st.training;
  const cs = $("#cal-status");
  cs.className = "status" + (c.active ? " active" : "");
  cs.textContent = c.active
    ? `Kalibreren${c.room ? "" : " (alle ruimtes)"}… nog ${Math.ceil(c.remaining)} s – blijf uit de ruimte`
    : `${c.calibrated_links}/${c.total_links} links gekalibreerd`;
  const ts = $("#train-status");
  ts.className = "status" + (t.recording ? " active" : "");
  const counts = Object.entries(t.counts).map(([k, v]) => `${postureLabel(k)}: ${v}`).join(", ") || "nog geen voorbeelden";
  ts.textContent = t.recording ? `Opname '${postureLabel(t.recording)}'… nog ${Math.ceil(t.remaining)} s`
    : `${t.trained ? "Model getraind" : "Heuristiek actief"} – ${counts}`;
  $("#cal-all").disabled = c.active;
  $("#cal-room").disabled = c.active || !selectedRoom();
  $("#train-rec").disabled = !!t.recording || !selectedRoom();
}

function nodeEditorRow(n, i) {
  return `<div class="n-edit" data-i="${i}">
    <input type="text" data-k="id" value="${esc(n.id)}" title="${esc(n.mac)}" aria-label="Naam">
    <input type="number" step="any" data-k="x" value="${Number(n.x)}" aria-label="x" required>
    <input type="number" step="any" data-k="y" value="${Number(n.y)}" aria-label="y" required>
    <input type="number" step="any" data-k="z" value="${Number(n.z)}" aria-label="z" required>
    <button class="small ghost" data-del="${i}" aria-label="Verwijder ${esc(n.id)}">×</button>
  </div>`;
}

function renderNodes(st) {
  const r = selectedRoom();
  const el = $("#nodes");
  if (!r) { renderMarkup(el, ""); return; }
  const online = st.online || {};
  if (ui.editing === r.id) {
    lastMarkup.delete(el);
    el.innerHTML = `<fieldset id="layout-fields"><p class="hint">Sleep nodes op de plattegrond of pas de waarden aan (meter). Hoogte z: laag ≈ 0.5, hoog ≈ 1.7.</p>
      <div class="n-edit mono"><span>naam</span><span>x</span><span>y</span><span>z</span><span></span></div>
      <div id="layout-rows">${ui.editNodes.map(nodeEditorRow).join("")}</div>
      <div class="row" style="margin-top:8px"><button id="layout-save">Opslaan</button><button id="layout-cancel" class="ghost">Annuleren</button></div></fieldset>`;
  } else {
    renderMarkup(el, r.nodes.length ? r.nodes.map((n) => `
      <div class="n-row"><i class="node ${nodeClass(n.z)}" style="width:10px;height:10px;border-radius:50%;display:block"></i>
        <div>${esc(n.id)} <code>${esc(n.mac)}</code></div>
        <span style="color:${online[n.mac] ? "var(--ok)" : "var(--bad)"}">${online[n.mac] ? "online" : "offline"}</span></div>`).join("")
      : `<p class="empty">Nog geen nodes in deze ruimte.</p>`);
  }
}

function renderNodeWarnings() {
  const room = selectedRoom();
  const el = $("#node-warnings");
  if (!room) { renderMarkup(el, ""); return; }
  const rects = effectiveExclusions(room);
  const walls = room.shared_walls ?? [];
  const margin = room.shared_wall_margin ?? DEFAULT_SHARED_WALL_MARGIN;
  const nodes = ui.editing === room.id ? ui.editNodes : room.nodes;
  const warnings = nodes.filter(({ x, y }) => {
    if (rects.some((z) => x >= z.x && x <= z.x + z.width && y >= z.y && y <= z.y + z.depth)) return true;
    const dx = x - clamp(x, 0, room.width), dy = y - clamp(y, 0, room.depth);
    const distances = {
      top: Math.hypot(dx, y), bottom: Math.hypot(dx, room.depth - y),
      left: Math.hypot(x, dy), right: Math.hypot(room.width - x, dy),
    };
    return walls.some((wall) => distances[wall] <= margin);
  });
  renderMarkup(el, warnings.map((n) =>
    `<p class="node-warning">Node ${esc(n.id)} staat op/naast een gedeelde muur – verplaats hem naar een binnenmuur.</p>`).join(""));
}

function renderUnknown(st) {
  const r = selectedRoom();
  const unknown = st.unknown_nodes.filter((m) => !(ui.editing && ui.editNodes.some((n) => n.mac === m)));
  renderMarkup($("#unknown"), r && unknown.length ? `<p class="hint" style="margin-top:10px">Onbekende nodes (nog niet geplaatst):</p>` +
    unknown.map((m) => `<div class="n-row"><i></i><code>${esc(m)}</code>
      <button class="small ghost" data-add="${esc(m)}" ${ui.layoutBusy || roomEd.busy || roomEd.drag ? "disabled" : ""}>plaats in ${esc(r.name)}</button></div>`).join("") : "");
}

function updateLayoutControls() {
  $("#edit-layout").disabled = !selectedRoom() || !!ui.editing || ui.layoutBusy || roomEd.busy || !!roomEd.drag;
  const fields = $("#layout-fields");
  if (fields) fields.disabled = ui.layoutBusy;
}

function renderLinks(st) {
  if (!st || !$("#links").closest("details").open) return;
  const rows = [...st.links].sort((a, b) => (b.score ?? -1) - (a.score ?? -1)).map((l) => `
    <tr><td>${esc(l.tx_name)} → ${esc(l.rx_name)}</td><td>${esc(l.rooms.join(", ") || "–")}</td>
      <td>${fmt(l.rate, 0)} Hz</td><td>${l.calibrated ? "✓" : l.baseline ? "auto" : "…"}</td>
      <td><span class="bar" style="width:${clamp((l.score ?? 0) * 8, 0, 60)}px"></span> ${fmt(l.score)}</td></tr>`).join("");
  renderMarkup($("#links"), `<table><tr><th>link</th><th>ruimte</th><th>rate</th><th>basis</th><th>score</th></tr>${rows}</table>`);
}

// ------------------------------------------------------------------- events
$("#floors").addEventListener("click", (e) => {
  if (e.target.closest("#new-floor") && !floorControlsLocked()) {
    floorEd.creating = !floorEd.creating;
    editStatus("", false, "#floor-status");
    render();
    if (floorEd.creating) $("#floor-form input").focus();
    return;
  }
  const b = e.target.closest("button[data-floor]");
  if (!b || b.disabled || ui.editing || ui.layoutBusy || roomEd.busy || roomEd.drag || b.dataset.floor === ui.floor) return;
  ui.floor = b.dataset.floor; setPref("floor", ui.floor);
  floorEd.creating = false;
  editStatus("", false, "#floor-status");
  roomEd.follow = null;
  stopRoomDrawing();
  roomEd.drawing = false;
  roomEd.addingRoom = false;
  editStatus();
  const vr = visibleRooms();
  if (!vr.some((r) => r.id === ui.room)) {
    selectEditRoom(vr[0]?.id ?? null);
  }
  render();
});

function svgPoint(evt, el, inverse = el.getScreenCTM().inverse()) {
  const pt = new DOMPoint(evt.clientX, evt.clientY).matrixTransform(inverse);
  return { x: pt.x / S, y: pt.y / S };
}

plan.addEventListener("pointerdown", (e) => {
  excludedLinkTooltip.hidden = true;
  if (e.button !== 0 || ui.layoutBusy || ui.drag || roomEd.busy || roomEd.drag || (roomEd.active && roomEd.resetting && !ui.editing)) return;
  const roomEl = e.target.closest("[data-room]");
  if (startBoxDrag(e, roomEl) || !roomEl) return;
  const rid = roomEl.dataset.room;
  if (ui.editing === rid && e.target.dataset.mac) {
    e.preventDefault();
    ui.drag = { mac: e.target.dataset.mac, room: rid, pointerId: e.pointerId };
    plan.setPointerCapture(e.pointerId);
    return;
  }
  if (ui.editing && ui.editing !== rid) return;
  if (startRoomDrag(e, roomEl)) return;
  if (ui.room !== rid) { selectEditRoom(rid); render(); }
});
plan.addEventListener("pointermove", (e) => {
  if (roomEd.drag) { moveRoomDrag(e); return; }
  if (ui.drag?.pointerId !== e.pointerId) return;
  const roomEl = $(`#plan [data-room="${CSS.escape(ui.drag.room)}"]`); if (!roomEl) return;
  const r = selectedRoom(), p = svgPoint(e, roomEl);
  const i = ui.editNodes.findIndex((x) => x.mac === ui.drag.mac);
  if (i < 0 || r?.id !== ui.drag.room) return;
  const n = ui.editNodes[i];
  n.x = clamp(Math.round(p.x * 20) / 20, 0, r.width);
  n.y = clamp(Math.round(p.y * 20) / 20, 0, r.depth);
  const row = $(`#nodes [data-i="${i}"]`);
  row.querySelector('[data-k="x"]').value = n.x;
  row.querySelector('[data-k="y"]').value = n.y;
  renderNodeWarnings();
  renderPlan(ui.state);
});

function showExcludedLinkTooltip(e) {
  const show = !ui.drag && !roomEd.drag && e.target.matches(".excluded-link");
  excludedLinkTooltip.hidden = !show;
  if (!show) return;
  const { offsetWidth, offsetHeight } = excludedLinkTooltip;
  excludedLinkTooltip.style.left = `${Math.max(4, Math.min(e.clientX + 12, document.documentElement.clientWidth - offsetWidth - 4))}px`;
  excludedLinkTooltip.style.top = `${e.clientY >= offsetHeight + 8 ? e.clientY - offsetHeight - 8 : e.clientY + 14}px`;
}

plan.addEventListener("pointerover", showExcludedLinkTooltip);
plan.addEventListener("pointermove", showExcludedLinkTooltip);
plan.addEventListener("pointerleave", () => { excludedLinkTooltip.hidden = true; });

function finishDrag(e) {
  if (!ui.drag || (e && ui.drag.pointerId !== e.pointerId)) return;
  const { pointerId } = ui.drag;
  ui.drag = null;
  if (plan.hasPointerCapture(pointerId)) plan.releasePointerCapture(pointerId);
}

for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  plan.addEventListener(type, finishDrag);
  plan.addEventListener(type, finishRoomDrag);
}

for (const id of ["#opt-heat", "#opt-links", "#opt-truth"]) {
  const el = $(id); el.checked = pref(id, String(el.checked)) === "true";
  el.addEventListener("change", () => { setPref(id, String(el.checked)); render(); });
}

$("#cal-room").addEventListener("click", () => api("POST", "/api/calibrate", { duration: 30, room: ui.room }).catch(alertErr));
$("#cal-all").addEventListener("click", () => api("POST", "/api/calibrate", { duration: 30 }).catch(alertErr));
$("#train-rec").addEventListener("click", () => {
  const key = $("#train-label").value;
  const label = Object.hasOwn(ui.state.posture_counts, key) ? key : legacyPosture(key);
  api("POST", "/api/training/record", { label, duration: 15, room: ui.room }).catch(alertErr);
});
$("#train-clear").addEventListener("click", () => {
  if (confirm("Alle houding-trainingsdata wissen?")) api("POST", "/api/training/clear").catch(alertErr);
});

function setLayoutBusy(busy) {
  ui.layoutBusy = busy;
  renderFloors(ui.state);
  renderFloorEditor();
  renderUnknown(ui.state);
  updateLayoutControls();
  renderRoomEditor();
  renderActivityPanel();
}

async function startLayout(room) {
  if (ui.editing === room.id) return true;
  if (roomEd.busy || roomEd.drag) return false;
  setLayoutBusy(true);
  try {
    const data = await api("GET", `/api/rooms/${encodeURIComponent(room.id)}/layout`);
    if (ui.room !== room.id) return false;
    ui.editing = room.id;
    roomEd.drawing = false;
    stopRoomDrawing();
    ui.editNodes = data.nodes;
    renderNodes(ui.state);
    renderNodeWarnings();
    renderPlan(ui.state);
    return true;
  } catch (err) {
    alertErr(err);
    return false;
  } finally {
    setLayoutBusy(false);
  }
}

function closeLayout() {
  finishDrag();
  ui.editing = null;
  ui.editNodes = [];
  render();
}

$("#edit-layout").addEventListener("click", () => {
  const r = selectedRoom();
  if (r && !ui.editing && !ui.layoutBusy && !roomEd.busy && !roomEd.drag) startLayout(r);
});

$(".side").addEventListener("click", async (e) => {
  const t = e.target.closest("button");
  if (!t || ui.layoutBusy || roomEd.busy || roomEd.drag) return;
  if (t.id === "layout-cancel") closeLayout();
  else if (t.id === "layout-save") {
    const invalid = $("#layout-fields input:invalid");
    if (invalid) { invalid.reportValidity(); return; }
    finishDrag();
    setLayoutBusy(true);
    try {
      await api("PUT", `/api/rooms/${encodeURIComponent(ui.editing)}/layout`, { nodes: ui.editNodes });
      closeLayout();
    } catch (err) {
      alertErr(err);
    } finally {
      setLayoutBusy(false);
    }
  } else if (t.dataset.del != null && ui.editing) {
    finishDrag();
    ui.editNodes.splice(+t.dataset.del, 1);
    // Keep the remaining inputs and any in-progress values.
    const row = t.closest("[data-i]");
    for (let next = row.nextElementSibling; next?.dataset.i != null; next = next.nextElementSibling) {
      next.dataset.i = Number(next.dataset.i) - 1;
      next.querySelector("[data-del]").dataset.del = next.dataset.i;
    }
    row.remove();
    renderUnknown(ui.state);
    renderNodeWarnings();
    renderPlan(ui.state);
  } else if (t.dataset.add) {
    const r = selectedRoom();
    const mac = t.dataset.add;
    if (!r || (!ui.editing && !(await startLayout(r))) || ui.editNodes.some((n) => n.mac === mac)) return;
    finishDrag();
    const node = { id: `node-${mac.slice(-5).replace(":", "")}`, mac, x: r.width / 2, y: r.depth / 2, z: 1.0 };
    const i = ui.editNodes.push(node) - 1;
    $("#layout-rows").insertAdjacentHTML("beforeend", nodeEditorRow(node, i));
    renderUnknown(ui.state);
    renderNodeWarnings();
    renderPlan(ui.state);
  }
});
$(".side").addEventListener("input", (e) => {
  const row = e.target.closest(".n-edit[data-i]"); if (!row) return;
  const n = ui.editNodes[+row.dataset.i], { k } = e.target.dataset;
  if (k !== "id" && !Number.isFinite(e.target.valueAsNumber)) return;
  n[k] = k === "id" ? e.target.value : e.target.valueAsNumber;
  if (k === "id") row.querySelector("[data-del]").setAttribute("aria-label", `Verwijder ${n.id}`);
  renderNodeWarnings();
  renderPlan(ui.state);
});
$("#links").closest("details").addEventListener("toggle", () => renderLinks(ui.state));

function alertErr(err) { alert(`Mislukt: ${err.message}`); }

for (const option of document.querySelectorAll("#activity-posture option, #train-label option")) {
  if (option.value !== "total") option.textContent = postureLabel(option.value);
}
initRoomEditor();
connect();
