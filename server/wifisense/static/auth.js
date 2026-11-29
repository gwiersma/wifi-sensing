"use strict";

// Optional OIDC login (auth.mode: oidc). With auth.mode: none, /auth/me is 404 and this
// script does nothing. Otherwise it adds the CSRF header to same-origin writes, sends
// the browser to the login page when the session ends, shows a user menu, and hides
// admin-only controls for viewers. The server enforces every role check regardless.
(() => {
  const nativeFetch = window.fetch.bind(window);
  const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);
  const t = (key, fallback) => {
    const text = globalThis.I18n?.t(key);
    return text && text !== key ? text : fallback;
  };
  const me = nativeFetch("auth/me", { cache: "no-store", credentials: "same-origin" })
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null);

  const login = () => {
    const base = new URL(".", document.baseURI);
    const path = location.pathname.slice(base.pathname.length - 1);
    location.assign(`auth/login?next=${encodeURIComponent(path + location.search)}`);
  };

  window.fetch = async (input, init = {}) => {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : String(input), document.baseURI);
    const method = String(init.method || request?.method || "GET").toUpperCase();
    const sameOrigin = url.origin === location.origin;
    if (sameOrigin && !SAFE.has(method)) {
      const info = await me;
      if (info?.csrf_token) {
        const headers = new Headers(init.headers || request?.headers);
        headers.set("X-CSRF-Token", info.csrf_token);
        init = { ...init, headers };
      }
    }
    const response = await nativeFetch(input, init);
    if (sameOrigin && response.status === 401 && response.headers.get("X-Wifisense-Auth") === "login-required") login();
    return response;
  };

  const ADMIN_ONLY = [
    "[data-admin-only]", "#new-floor", "#floor-form", "#floorplan-form", "#edit-rooms", "#new-room", "#draw-room",
    "#new-zone", "#create-room", "#draw-room-form", "#room-editor", "#activity-reset", "[data-suggestion]",
    "#edit-layout", "[data-add]", "#floor-nodes", "#floor-node-editor", "[data-add-floor]", "#flash-link", 'a[href="ota"]', ".card:has(#cal-room)", ".card:has(#train-rec)",
  ];

  function render(info) {
    const { user } = info;
    const root = document.documentElement;
    root.dataset.role = user.role;
    if (user.role !== "admin") {
      const style = document.createElement("style");
      style.textContent = `${ADMIN_ONLY.map((s) => `html[data-role="viewer"] ${s}`).join(",\n")} { display: none !important; }`;
      document.head.append(style);
    }
    const header = document.querySelector("header.top");
    if (!header || user.via !== "session") return;
    const menu = document.createElement("div");
    menu.className = "auth-user";
    menu.style.cssText = "display:flex;align-items:center;gap:8px;margin-left:auto;font-size:13px";
    const name = document.createElement("span");
    name.textContent = user.name;
    name.title = user.email || "";
    const role = document.createElement("span");
    role.className = "hint";
    const roleKey = user.role === "admin" ? "auth.admin" : "auth.viewer";
    role.dataset.i18n = roleKey;
    role.textContent = t(roleKey, user.role === "admin" ? "Admin" : "Viewer");
    const out = document.createElement("button");
    out.type = "button";
    out.className = "small ghost";
    out.dataset.i18n = "auth.logout";
    out.textContent = t("auth.logout", "Sign out");
    out.addEventListener("click", async () => {
      out.disabled = true;
      try {
        const r = await window.fetch("auth/logout", { method: "POST" });
        const { logout_url: target } = await r.json();
        location.assign(target || "auth/logged-out");
      } catch {
        out.disabled = false;
      }
    });
    menu.append(name, role, out);
    header.append(menu);
  }

  me.then((info) => {
    if (!info?.user) return;
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => render(info));
    else render(info);
    // Notice an expired or revoked session even when the page only uses the WebSocket.
    setInterval(async () => {
      const r = await nativeFetch("auth/me", { cache: "no-store" }).catch(() => null);
      const now = r?.ok ? await r.json().catch(() => null) : null;
      if (now && !now.user) login();
    }, 60000);
  });
})();
