"use strict";

(() => {
  const { t, init } = globalThis.I18n;
  const $ = (id) => document.getElementById(id);
  const status = $("ota-status");
  const controls = $("ota-controls");
  const upload = $("ota-upload");
  const login = $("ota-login");
  const nodesPanel = $("ota-nodes-panel");
  const chip = $("ota-chip");
  const all = $("ota-all");
  let token = "";
  let current;
  let busy = false;

  function render() {
    const version = current.images[chip.value];
    $("ota-firmware-summary").textContent = version ? `${t("ota.firmware")} ${version}` : "";
    all.disabled = !current.nodes.some((node) => node.can_update);
    const nodes = current.nodes.map((node) => {
      const row = document.createElement("li");
      const health = node.status || (node.online ? "ready" : node.version ? "offline" : "waiting");
      const state = t(health === "offline" ? "offline" : `ota.${health}`, { progress: node.progress });
      const label = [node.name, node.chip, node.version, state].filter(Boolean).join(" · ");
      row.append(document.createTextNode(label));
      if (node.can_update) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "small ghost";
        button.textContent = t("ota.update");
        button.addEventListener("click", () => run(() => trigger(node.mac)));
        row.append(" ", button);
      }
      return row;
    });
    $("ota-nodes").replaceChildren(...nodes);
  }

  async function request(path, options = {}) {
    const response = await fetch(`/api/ota/${path}`, {
      ...options, headers: { ...options.headers, Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (!response.ok) {
      const key = { 401: "unauthorized", 404: "disabled", 409: "unavailable", 413: "invalid", 422: "invalid" }[response.status];
      if (response.status === 401 || response.status === 404) {
        token = "";
        current = undefined;
        login.hidden = false;
        controls.hidden = nodesPanel.hidden = true;
      }
      throw new Error(t(`ota.${key || "error"}`));
    }
    return response.json();
  }

  async function refresh() {
    const data = await request("status");
    if (JSON.stringify(data) !== JSON.stringify(current)) {
      current = data;
      render();
    }
    login.hidden = true;
    controls.hidden = nodesPanel.hidden = false;
  }

  async function run(action) {
    if (busy) return;
    busy = true;
    try {
      await action();
    } catch (error) {
      status.textContent = error instanceof TypeError ? t("ota.error") : error.message;
    } finally {
      busy = false;
    }
  }

  async function trigger(mac = null) {
    const data = await request("update", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mac }),
    });
    await refresh();
    status.textContent = t("ota.queuedCount", { count: data.started.length });
  }

  init(() => { if (current) render(); });
  login.addEventListener("submit", (event) => {
    event.preventDefault();
    run(async () => {
      token = $("ota-admin-token").value.trim();
      await refresh();
      $("ota-admin-token").value = "";
      status.textContent = "";
    });
  });
  upload.addEventListener("submit", (event) => {
    event.preventDefault();
    run(async () => {
      const image = $("ota-file").files[0];
      const data = await request(`firmware/${chip.value}`, { method: "PUT", body: image });
      $("ota-file").value = "";
      await refresh();
      status.textContent = t("ota.uploaded", { version: data.version });
    });
  });
  chip.addEventListener("change", () => { if (current) render(); });
  all.addEventListener("click", () => run(() => trigger()));
  setInterval(() => { if (token) run(refresh); }, 3000);
})();
