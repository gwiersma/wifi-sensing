"use strict";

// Floor mode (#31, #60): nodes placed in floor coordinates, the same frame as the
// rooms' plan_x/plan_y. With two or more floor nodes the server senses the whole
// floor as one area. This file draws them on the live map and edits them in
// layout mode: add from the unknown nodes, drag (0.05 m snap), set the height,
// delete, and save via PUT /api/floors/{id}/layout.

const floorNodeEd = {
  floor: null,          // ID of the floor whose nodes are being edited
  nodes: [],
  drag: null,
  busy: false,
  saved: new Map(),     // floor ID → { nodes, expires }: shown until the WebSocket state catches up
};
const FLOOR_NODE_SNAP = 20;   // 1 / 0.05 m
const MIN_FLOOR_NODES = 3;

const floorNodeEditing = () => floorNodeEd.floor != null;
const nodeKey = (nodes) => JSON.stringify(nodes.map(({ id, mac, x, y, z }) => [id, mac.toLowerCase(), x, y, z]));

// The nodes to show for a floor: the editor's copy, a just-saved copy, or the live state.
function floorNodesOf(floor) {
  if (!floor) return [];
  if (floorNodeEd.floor === floor.id) return floorNodeEd.nodes;
  const live = floor.nodes ?? [];
  const saved = floorNodeEd.saved.get(floor.id);
  if (saved) {
    if (Date.now() < saved.expires && nodeKey(saved.nodes) !== nodeKey(live)) return saved.nodes;
    floorNodeEd.saved.delete(floor.id);
  }
  return live;
}

// MACs already placed on any floor; a floor with one node is not sensed yet, so the
// server still lists that node as unknown.
function floorNodeMacs(st) {
  return new Set(st.floors.flatMap((f) => floorNodesOf(f).map((n) => n.mac.toLowerCase())));
}

// ------------------------------------------------------------------ live map
function floorLinkMarks(nodes, st) {
  const pos = new Map(nodes.map((n) => [n.mac.toLowerCase(), n]));
  return st.links.map((l) => {
    const a = pos.get(l.tx.toLowerCase()), b = pos.get(l.rx.toLowerCase());
    if (!a || !b) return "";
    const s = Math.min((l.score ?? 0) / 6, 1);
    return `<line class="link-line floor-link" x1="${a.x * S}" y1="${a.y * S}" x2="${b.x * S}" y2="${b.y * S}"
      stroke="${s > 0.15 ? "var(--accent)" : "var(--muted)"}" stroke-width="${1 + 4 * s}" opacity="${0.15 + 0.7 * s}"/>`;
  }).join("");
}

// Floor nodes are diamonds (room nodes are dots) in the same low/high colours.
function floorNodeLayer(floor, oy, st, { nodes: showNodes, links: showLinks, labels }) {
  const nodes = floorNodesOf(floor);
  const editing = floorNodeEd.floor === floor.id;
  if (!nodes.length || (!showNodes && !showLinks && !editing)) return "";
  const online = st.online || {};
  let markup = showLinks ? floorLinkMarks(nodes, st) : "";
  if (showNodes || editing) {
    markup += nodes.map((n) => {
      const off = !editing && online[n.mac] === false;
      const r = editing ? 9 : 7;
      return `<g class="node-mark floor-node-mark" transform="translate(${n.x * S} ${n.y * S})"><g class="label-scale">
        <rect class="fn-dot ${nodeClass(n.z)} ${off ? "offline" : ""}" data-floor-node="${esc(n.mac)}"
          x="${-r}" y="${-r}" width="${2 * r}" height="${2 * r}" rx="2" transform="rotate(45)"/>
        ${labels || editing ? `<text class="n-label" x="12" y="-10">${esc(n.id)} · ${fmt(n.z)}m</text>` : ""}
        <title>${th("floorNodeTitle", { name: n.id, floor: floor.name })}</title></g></g>`;
    }).join("");
  }
  return `<g class="floor-nodes ${editing ? "editing" : ""}" data-floor-layer="${esc(floor.id)}"
    transform="translate(0 ${oy * S})">${markup}</g>`;
}

// ----------------------------------------------------------------------- hints
function floorNodeHints(st) {
  const floors = ui.floor === "__all" ? st.floors : [selectedFloor()].filter(Boolean);
  const hints = [];
  for (const floor of floors) {
    const rooms = st.rooms.filter((r) => r.floor === floor.name);
    if (!rooms.length) continue;
    const count = floorNodesOf(floor).length;
    if (count > 0 && count < MIN_FLOOR_NODES) {
      hints.push(t(count === 1 ? "floorNodesFew.one" : "floorNodesFew.other", { floor: floor.name, count, min: MIN_FLOOR_NODES }));
    }
    // Floor mode needs two floor nodes; otherwise a room needs its own.
    const uncovered = count >= 2 ? [] : rooms.filter((r) => !r.nodes.length);
    if (uncovered.length) {
      hints.push(t("roomsWithoutNodes", { floor: floor.name, rooms: uncovered.map((r) => r.name).join(", ") }));
    }
  }
  return hints;
}

function renderFloorNodeHints(st) {
  const hints = floorNodeHints(st);
  const el = $("#floor-node-hint");
  el.hidden = !hints.length;
  renderMarkup(el, hints.map((h) => `<span>${esc(h)}</span>`).join(""));
}

// ---------------------------------------------------------------------- editor
function floorNodeLocked() {
  return floorNodeEd.busy || ui.layoutBusy || !!ui.editing || roomEd.busy || !!roomEd.drag || !!roomEd.resetting;
}

function floorNodeRow(n, i) {
  return `<div class="n-edit" data-fi="${i}">
    <input type="text" data-fk="id" value="${esc(n.id)}" title="${esc(n.mac)}" aria-label="${th("name")}" required>
    <input type="number" step="0.05" data-fk="x" value="${Number(n.x)}" aria-label="x" required>
    <input type="number" step="0.05" data-fk="y" value="${Number(n.y)}" aria-label="y" required>
    <input type="number" step="0.05" min="0" max="5" data-fk="z" value="${Number(n.z)}" aria-label="${th("nodeHeight")}" required>
    <button type="button" class="small ghost" data-fdel="${i}" aria-label="${th("removeNode", { name: n.id })}">×</button>
  </div>`;
}

function floorUnknownNodes(st) {
  const placed = floorNodeMacs(st);
  return st.unknown_nodes.filter((m) => !placed.has(m.toLowerCase()));
}

function renderFloorNodeEditor() {
  const st = ui.state;
  const card = $("#floor-node-editor");
  const button = $("#floor-nodes");
  const floor = selectedFloor();
  button.hidden = !roomEd.active || !floor;
  button.disabled = !floor || (!floorNodeEditing() && floorNodeLocked());
  button.setAttribute("aria-pressed", floorNodeEditing());
  button.textContent = t("floorNodesButton", { count: floor ? floorNodesOf(floor).length : 0 });
  if (floorNodeEditing() && floor?.id !== floorNodeEd.floor) stopFloorNodes();
  card.hidden = !floorNodeEditing();
  if (card.hidden) { renderMarkup(card, ""); return; }
  const unknown = floorUnknownNodes(st);
  const html = `<h3>${th("floorNodesTitle", { floor: floor.name })}</h3>
    <p class="hint">${th("floorNodesHint")}</p>
    <fieldset id="floor-node-fields" ${floorNodeEd.busy ? "disabled" : ""}>
      <div class="n-edit mono"><span>${th("name")}</span><span>x</span><span>y</span><span>z</span><span></span></div>
      <div id="floor-node-rows">${floorNodeEd.nodes.map(floorNodeRow).join("")}</div>
      ${floorNodeEd.nodes.length ? "" : `<p class="empty">${th("noFloorNodes")}</p>`}
      ${unknown.length ? `<p class="hint">${th("unknownNodes")}</p>` + unknown.map((m) => `<div class="n-row"><i></i><code>${esc(m)}</code>
        <button type="button" class="small ghost" data-fadd="${esc(m)}">${th("placeOnFloor", { floor: floor.name })}</button></div>`).join("") : ""}
      <div class="row" style="margin-top:8px">
        <button type="button" id="floor-nodes-save">${th("save")}</button>
        <button type="button" id="floor-nodes-cancel" class="ghost">${th("cancel")}</button>
      </div>
    </fieldset>
    <p id="floor-node-status" class="hint" role="status" hidden></p>`;
  // Rows hold in-progress input values: only rebuild when the structure changes.
  const key = JSON.stringify([floor.id, floorNodeEd.nodes.map((n) => n.mac), unknown, floorNodeEd.busy, I18n.locale()]);
  if (card.dataset.key === key) return;
  card.dataset.key = key;
  const status = $("#floor-node-status");
  const keep = status && !status.hidden ? { text: status.textContent, error: status.classList.contains("error") } : null;
  lastMarkup.delete(card);
  card.innerHTML = html;
  if (keep) floorNodeStatus(keep.text, keep.error);
}

function floorNodeStatus(text, error = false) {
  const el = $("#floor-node-status");
  if (!el) return;
  el.textContent = text;
  el.hidden = !text;
  el.classList.toggle("error", error);
}

function startFloorNodes(floor) {
  if (!floor || floorNodeLocked()) return false;
  if (floorNodeEd.floor === floor.id) return true;
  floorNodeEd.nodes = floorNodesOf(floor).map((n) => ({ ...n }));
  floorNodeEd.floor = floor.id;
  stopRoomDrawing();
  roomEd.drawing = false;
  roomEd.addingRoom = false;
  ui.sheet = null;
  return true;
}

function stopFloorNodes() {
  endFloorNodeDrag();
  floorNodeEd.floor = null;
  floorNodeEd.nodes = [];
}

function addFloorNode(floor, mac) {
  if (floorNodeEd.nodes.some((n) => n.mac.toLowerCase() === mac.toLowerCase())) return;
  // Start in the middle of the floor's rooms, a little apart from earlier additions.
  const rooms = ui.state.rooms.filter((r) => r.floor === floor.name);
  const x0 = Math.min(...rooms.map((r) => r.plan_x)), x1 = Math.max(...rooms.map((r) => r.plan_x + r.width));
  const y0 = Math.min(...rooms.map((r) => r.plan_y)), y1 = Math.max(...rooms.map((r) => r.plan_y + r.depth));
  const shift = (floorNodeEd.nodes.length % 4) * 0.25;
  const snapTo = (v) => Math.round(v * FLOOR_NODE_SNAP) / FLOOR_NODE_SNAP;
  floorNodeEd.nodes.push({
    id: `node-${mac.slice(-5).replace(":", "")}`, mac,
    x: rooms.length ? snapTo((x0 + x1) / 2 + shift) : 0, y: rooms.length ? snapTo((y0 + y1) / 2 + shift) : 0, z: 1.0,
  });
}

async function saveFloorNodes() {
  const invalid = $("#floor-node-fields input:invalid");
  if (invalid) { invalid.reportValidity(); return; }
  const id = floorNodeEd.floor;
  const nodes = floorNodeEd.nodes.map(({ id: name, mac, x, y, z }) => ({ id: name, mac, x, y, z }));
  endFloorNodeDrag();
  floorNodeEd.busy = true;
  render();
  floorNodeStatus(t("saving"));
  try {
    await api("PUT", `/api/floors/${encodeURIComponent(id)}/layout`, { nodes });
    floorNodeEd.saved.set(id, { nodes, expires: Date.now() + 5000 });
    stopFloorNodes();
  } catch (err) {
    floorNodeEd.busy = false;
    render();
    floorNodeStatus(t("saveFailed", { detail: err.message }), true);
    return;
  }
  floorNodeEd.busy = false;
  render();
}

// --------------------------------------------------------------------- dragging
function endFloorNodeDrag(e) {
  const d = floorNodeEd.drag;
  if (!d || (e && e.pointerId !== d.pointerId)) return;
  floorNodeEd.drag = null;
  if (plan.hasPointerCapture(d.pointerId)) plan.releasePointerCapture(d.pointerId);
}

function moveFloorNode(e) {
  const d = floorNodeEd.drag;
  if (d?.pointerId !== e.pointerId) return;
  const layer = $(`#plan [data-floor-layer="${CSS.escape(floorNodeEd.floor)}"]`);
  const i = floorNodeEd.nodes.findIndex((n) => n.mac === d.mac);
  if (!layer || i < 0) return;
  const p = svgPoint(e, layer);
  const n = floorNodeEd.nodes[i];
  n.x = Math.round(p.x * FLOOR_NODE_SNAP) / FLOOR_NODE_SNAP;
  n.y = Math.round(p.y * FLOOR_NODE_SNAP) / FLOOR_NODE_SNAP;
  const row = $(`#floor-node-rows [data-fi="${i}"]`);
  if (row) {
    row.querySelector('[data-fk="x"]').value = n.x;
    row.querySelector('[data-fk="y"]').value = n.y;
  }
  renderPlan(ui.state);
}

function initFloorNodes() {
  // Capture phase: while floor nodes are edited, the room editor below stays inert.
  plan.addEventListener("pointerdown", (e) => {
    if (!floorNodeEditing()) return;
    e.stopPropagation();
    if (floorNodeEd.drag) return;
    const mac = e.button === 0 && !floorNodeEd.busy ? e.target.closest("[data-floor-node]")?.dataset.floorNode : null;
    if (!mac) {
      if (!mapPointerDown(e)) startPan(e, null);
      return;
    }
    e.preventDefault();
    floorNodeEd.drag = { mac, pointerId: e.pointerId };
    capture(e.pointerId);
  }, true);
  plan.addEventListener("pointermove", moveFloorNode);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) plan.addEventListener(type, endFloorNodeDrag);

  $("#floor-nodes").addEventListener("click", () => {
    if (floorNodeEditing()) stopFloorNodes();
    else startFloorNodes(selectedFloor());
    render();
  });

  const card = $("#floor-node-editor");
  card.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || floorNodeEd.busy || !floorNodeEditing()) return;
    if (b.id === "floor-nodes-cancel") {
      stopFloorNodes();
    } else if (b.id === "floor-nodes-save") {
      void saveFloorNodes();
      return;
    } else if (b.dataset.fdel != null) {
      endFloorNodeDrag();
      floorNodeEd.nodes.splice(Number(b.dataset.fdel), 1);
    } else if (b.dataset.fadd) {
      addFloorNode(selectedFloor(), b.dataset.fadd);
    } else {
      return;
    }
    render();
  });
  card.addEventListener("input", (e) => {
    const row = e.target.closest("[data-fi]");
    const k = e.target.dataset.fk;
    if (!row || !k) return;
    const n = floorNodeEd.nodes[Number(row.dataset.fi)];
    if (k === "id") {
      n.id = e.target.value;
      row.querySelector("[data-fdel]").setAttribute("aria-label", t("removeNode", { name: n.id }));
    } else if (Number.isFinite(e.target.valueAsNumber)) {
      n[k] = e.target.valueAsNumber;
    } else {
      return;
    }
    renderPlan(ui.state);
  });

  // "Place on <floor>" in the Nodes card starts the floor node editor in layout mode.
  $("#unknown").addEventListener("click", (e) => {
    const b = e.target.closest("[data-add-floor]");
    const floor = selectedFloor();
    if (!b || !floor || floorNodeLocked()) return;
    if (!roomEd.active) $("#edit-rooms").click();
    if (!roomEd.active || !startFloorNodes(floor)) return;
    addFloorNode(floor, b.dataset.addFloor);
    render();
    $("#floor-node-editor").scrollIntoView({ block: "nearest", behavior: "smooth" });
  });
}
