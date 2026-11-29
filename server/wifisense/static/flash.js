import { ESPLoader, Transport } from "./vendor-esptool.mjs";

const $ = (id) => document.getElementById(id);
const form = $("installer-form");
const settings = $("installer-settings");
const progress = $("flash-progress");
const status = $("flash-status");
const supportedChips = new Map([
  ["esp32", 0], ["esp32s3", 9], ["esp32c3", 5], ["esp32c6", 13],
]);
const maxBundleSize = 8 * 1024 * 1024;
const sectorSize = 4096;

const { t, init } = globalThis.I18n;
let currentStatus;

function translateStatus() {
  if (currentStatus) status.textContent = t(currentStatus.key, currentStatus.values);
}

function showStatus(key, error = false, values) {
  currentStatus = { key, values };
  translateStatus();
  status.toggleAttribute("data-error", error);
}

class InstallerError extends Error {
  constructor(key, values) {
    super(t(key, values));
    this.key = key;
    this.values = values;
  }
}

function showError(error, fallback) {
  if (error instanceof InstallerError) showStatus(error.key, true, error.values);
  else showStatus(fallback, true);
}

function configuration() {
  const encoder = new TextEncoder();
  const ssid = encoder.encode($("ssid").value);
  const password = encoder.encode($("password").value);
  const host = $("host").value.trim();
  const bssid = $("bssid").value.trim();
  const port = $("port").valueAsNumber;
  const otaUrl = $("ota-url").value.trim();
  const otaToken = $("ota-token").value;
  const pingText = $("ping-rate").value.trim();
  const pingRate = pingText === "" ? null : Number(pingText);
  if (ssid.length > 32) {
    throw new InstallerError("flash.invalidSsid");
  }
  if (password.length && (password.length < 8 || password.length > 63)) {
    throw new InstallerError("flash.invalidPassword");
  }
  if (!/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9.])?$/i.test(host)) {
    throw new InstallerError("flash.invalidHost");
  }
  if (bssid && !/^(?:[a-f0-9]{2}:){5}[a-f0-9]{2}$/i.test(bssid)) {
    throw new InstallerError("flash.invalidBssid");
  }

  if (pingRate !== null && !(Number.isInteger(pingRate) && pingRate >= 0 && pingRate <= 50)) {
    throw new InstallerError("flash.invalidPing");
  }

  // USB installer record shared with ws_settings_t in firmware/main/main.c.
  // Optional records follow it: WOTA at 375 (261 bytes), WPNG at 636 (5 bytes).
  const data = new Uint8Array(pingRate !== null ? 641 : otaUrl || otaToken ? 636 : 375);
  data.set(encoder.encode("WSCF"));
  data.set(ssid, 4);
  data.set(password, 37);
  data.set(encoder.encode(host), 101);
  data.set(encoder.encode(bssid), 355);
  new DataView(data.buffer).setUint16(373, port, true);
  if (pingRate !== null) {
    // Optional record shared with ping_config_t in firmware/main/main.c: magic, rate in Hz (0 = off).
    data.set(encoder.encode("WPNG"), 636);
    data[640] = pingRate;
  }
  if (otaUrl || otaToken) {
    let url;
    try { url = new URL(otaUrl); } catch { throw new InstallerError("flash.invalidOta"); }
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
        url.pathname !== "/" || url.search || url.hash || url.origin.length > 191 ||
        !/^[A-Za-z0-9_-]{32,64}$/.test(otaToken)) {
      throw new InstallerError("flash.invalidOta");
    }
    // Optional record shared with ota_config_t in firmware/main/ws_ota.c.
    data.set(encoder.encode("WOTA"), 375);
    data.set(encoder.encode(url.origin), 379);
    data.set(encoder.encode(otaToken), 571);
  }
  return data;
}

function parseBundle(bundle, target, config) {
  if (bundle?.version !== 1 || !supportedChips.has(bundle.target) || !bundle.images) {
    throw new InstallerError("flash.invalidBundle");
  }
  if (bundle.target !== target) {
    throw new InstallerError("flash.wrongTarget");
  }

  const invalid = () => new InstallerError("flash.invalidFlashData");
  const parts = ["bootloader", "partition-table", "app"];
  if (bundle.images.otadata) parts.push("otadata");
  const images = parts.map((name) => {
    const entry = bundle.images[name];
    if (typeof entry?.data !== "string" || !entry.data) throw invalid();
    try {
      return { address: entry.address, data: Uint8Array.from(atob(entry.data), (byte) => byte.charCodeAt(0)) };
    } catch {
      throw invalid();
    }
  });
  const [bootloader, partitionTable, app] = images;
  for (const { data } of [bootloader, app]) {
    if (data.length < 24 || data[0] !== 0xe9 || new DataView(data.buffer).getUint16(12, true) !== supportedChips.get(target)) {
      throw invalid();
    }
  }
  const table = new DataView(partitionTable.data.buffer);
  let configAddress;
  let otaData;
  let minimumFlash = 0;
  for (let offset = 0; offset + 32 <= table.byteLength && table.getUint16(offset, true) === 0x50aa; offset += 32) {
    const address = table.getUint32(offset + 4, true);
    const size = table.getUint32(offset + 8, true);
    minimumFlash = Math.max(minimumFlash, address + size);
    const label = new TextDecoder().decode(partitionTable.data.subarray(offset + 12, offset + 28)).split("\0")[0];
    if (table.getUint8(offset + 2) === 1 && table.getUint32(offset + 28, true) === 0) {
      const subtype = table.getUint8(offset + 3);
      if (label === "ws_config" && subtype === 0x40 && size === sectorSize) configAddress = address;
      if (subtype === 0) otaData = { address, size };
    }
  }
  if (!configAddress || configAddress !== bundle.settingsAddress) throw invalid();
  const otaImage = images[3];
  if (Boolean(otaData) !== Boolean(otaImage) ||
      (otaImage && (otaImage.address !== otaData.address || otaImage.data.length !== otaData.size))) throw invalid();
  if (!otaData && config[375] === 0x57 && config[376] === 0x4f) throw new InstallerError("flash.noOtaBundle");
  images.push({ address: configAddress, data: config });
  const sorted = [...images].sort((a, b) => a.address - b.address);
  let end = 0;
  for (const { address, data } of sorted) {
    if (!Number.isSafeInteger(address) || address < end || address % sectorSize !== 0) throw invalid();
    end = address + Math.ceil(data.length / sectorSize) * sectorSize;
  }
  return { images, minimumFlash };
}

async function readBundle(target, file) {
  let json;
  if (file) {
    if (file.size > maxBundleSize) {
      throw new InstallerError("flash.bundleTooLarge");
    }
    json = await file.text();
  } else {
    const response = await fetch(`static/firmware-${target}.json`).catch(() => null);
    if (!response?.ok) {
      throw new InstallerError("flash.bundleUnavailable");
    }
    json = await response.text();
  }
  try {
    return JSON.parse(json);
  } catch {
    throw new InstallerError("flash.invalidBundle");
  }
}

async function install(event) {
  event.preventDefault();
  progress.hidden = true;
  let config;
  try {
    config = configuration();
  } catch (error) {
    showError(error, "flash.settingsFailed");
    return;
  }
  const file = $("bundle").files[0];
  settings.disabled = true;
  let transport;
  let loader;
  let phase = "port";
  try {
    showStatus("flash.choosePort");
    const port = await navigator.serial.requestPort();
    transport = new Transport(port);
    phase = "connect";
    showStatus("flash.connecting");
    loader = new ESPLoader({ transport, baudrate: 115200 });
    await loader.main();
    const chip = loader.chip.CHIP_NAME;
    const target = chip.toLowerCase().replaceAll("-", "");
    phase = "bundle";
    if (!supportedChips.has(target)) {
      throw new InstallerError("flash.unsupportedChip", { chip });
    }
    showStatus("flash.loading", false, { chip });
    const { images, minimumFlash } = parseBundle(await readBundle(target, file), target, config);
    const flashSize = await loader.detectFlashSize();
    const sizeMatch = /^(\d+)(KB|MB)(?:-c1)?$/.exec(flashSize ?? "");
    if (!sizeMatch) throw new InstallerError("flash.unknownSize");
    const bytes = Number(sizeMatch[1]) * (sizeMatch[2] === "MB" ? 1024 * 1024 : 1024);
    if (bytes < minimumFlash) {
      throw new InstallerError("flash.smallFlash", { size: Math.ceil(minimumFlash / (1024 * 1024)) });
    }

    phase = "write";
    progress.value = 0;
    progress.hidden = false;
    showStatus("flash.writing", false, { chip });
    await loader.writeFlash({
      fileArray: images,
      flashSize,
      flashMode: "keep",
      flashFreq: "keep",
      eraseAll: false,
      compress: true,
      calculateMD5Hash: (image) => globalThis.SparkMD5.ArrayBuffer.hash(
        image.buffer.slice(image.byteOffset, image.byteOffset + image.byteLength),
      ),
      reportProgress: (index, written, total) => { progress.value = (index + written / total) / images.length; },
    });
    progress.value = 1;
    $("password").value = "";
    $("ota-token").value = "";
    try {
      await loader.after();
      showStatus("flash.verified");
    } catch {
      showStatus("flash.reset");
    }
  } catch (error) {
    if (phase === "port" && error.name === "NotFoundError") {
      showStatus("flash.noPort");
    } else if (phase === "bundle") {
      showError(error, "flash.bundleReadFailed");
      await loader.after().catch(() => { /* Some boards require a manual reset. */ });
    } else if (phase === "write") {
      showStatus("flash.writeFailed", true);
    } else {
      showStatus("flash.connectFailed", true);
    }
    progress.hidden = true;
  } finally {
    await transport?.disconnect().catch(() => { /* Reset or cable removal can close the port. */ });
    config.fill(0);
    settings.disabled = false;
  }
}

init(translateStatus);

// Offer the access points the server has heard, so mesh users can pin nodes to one BSSID.
async function loadAccessPoints() {
  try {
    const response = await fetch("api/state");
    if (!response.ok) return;
    const aps = new Map();
    for (const meta of Object.values((await response.json()).nodes_meta ?? {})) {
      if (!meta.ap) continue;
      const ap = aps.get(meta.ap) ?? { channels: new Set() };
      if (meta.channel) ap.channels.add(meta.channel);
      aps.set(meta.ap, ap);
    }
    if (!aps.size) return;
    $("ap-buttons").replaceChildren(...[...aps].map(([bssid, ap]) => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      const channels = [...ap.channels].sort((a, b) => a - b).join("/");
      button.textContent = `${bssid}${channels ? ` (ch ${channels})` : ""}`;
      button.addEventListener("click", () => { $("bssid").value = bssid; });
      item.append(button);
      return item;
    }));
    $("ap-list").hidden = false;
  } catch { /* The installer also works without a reachable state API. */ }
}
loadAccessPoints();

if (!window.isSecureContext) {
  showStatus("flash.insecure", true);
} else if (!navigator.serial) {
  showStatus("flash.noSerial", true);
} else {
  form.addEventListener("submit", install);
  settings.disabled = false;
}
