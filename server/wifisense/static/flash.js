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

let language = navigator.language;
try {
  language = localStorage.getItem("language") ?? language;
} catch { /* Storage can be disabled. */ }
const dutch = language.toLowerCase().split("-")[0] === "nl";
const tr = (en, nl) => dutch ? nl : en;

if (dutch) {
  const texts = {
    dashboard: "Dashboard",
    title: "ESP32-firmware installeren",
    intro: "Sluit een ESP32, ESP32-S3, ESP32-C3 of ESP32-C6 aan met een USB-datakabel.",
    browser: "Gebruik Chrome of Edge op een computer en open deze pagina via HTTPS of op localhost.",
    settings: "Node-instellingen",
    ssid: "Wifi-netwerknaam",
    password: "Wifi-wachtwoord",
    server: "WiFi Sensing-server",
    port: "UDP-poort",
    serverHint: "Voer het IPv4-adres of de hostnaam van de server in. Gebruik 255.255.255.255 voor een lokale broadcast.",
    advanced: "Geavanceerde opties",
    bssid: "BSSID van het toegangspunt (optioneel)",
    bundle: "Lokaal WiFi Sensing-firmwarepakket (optioneel)",
    bundleHint: "Zonder bestand gebruikt het installatieprogramma de firmware van deze serverrelease.",
    replace: "De installatie vervangt de firmware en WiFi Sensing-instellingen op de ESP32. Het wachtwoord gaat rechtstreeks via USB naar de ESP32.",
    install: "Selecteer USB-apparaat en installeer",
  };
  document.documentElement.lang = "nl";
  document.title = "ESP32-firmware installeren · WiFi Sensing";
  progress.setAttribute("aria-label", "Voortgang firmware schrijven");
  document.querySelectorAll("[data-text]").forEach((el) => { el.textContent = texts[el.dataset.text]; });
}

function showStatus(message, error = false) {
  status.textContent = message;
  status.toggleAttribute("data-error", error);
}

function configuration() {
  const encoder = new TextEncoder();
  const ssid = encoder.encode($("ssid").value);
  const password = encoder.encode($("password").value);
  const host = $("host").value.trim();
  const bssid = $("bssid").value.trim();
  const port = $("port").valueAsNumber;
  if (ssid.length > 32) {
    throw new Error(tr("The Wi-Fi network name must fit in 32 UTF‑8 bytes.", "De wifi-netwerknaam mag maximaal 32 UTF‑8-bytes bevatten."));
  }
  if (password.length && (password.length < 8 || password.length > 63)) {
    throw new Error(tr("Use a Wi-Fi password of 8–63 UTF‑8 bytes, or leave it empty for an open network.",
      "Gebruik een wifi-wachtwoord van 8–63 UTF‑8-bytes of laat het leeg voor een open netwerk."));
  }
  if (!/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9.])?$/i.test(host)) {
    throw new Error(tr("Enter an IPv4 address or hostname without a URL or port.", "Voer een IPv4-adres of hostnaam in zonder URL of poort."));
  }
  if (bssid && !/^(?:[a-f0-9]{2}:){5}[a-f0-9]{2}$/i.test(bssid)) {
    throw new Error(tr("Use the BSSID format aa:bb:cc:dd:ee:ff.", "Gebruik de BSSID-notatie aa:bb:cc:dd:ee:ff."));
  }

  // USB installer record shared with ws_settings_t in firmware/main/main.c.
  const data = new Uint8Array(375);
  data.set(encoder.encode("WSCF"));
  data.set(ssid, 4);
  data.set(password, 37);
  data.set(encoder.encode(host), 101);
  data.set(encoder.encode(bssid), 355);
  new DataView(data.buffer).setUint16(373, port, true);
  return data;
}

function parseBundle(bundle, target, config) {
  if (bundle?.version !== 1 || !supportedChips.has(bundle.target) || !bundle.images) {
    throw new Error(tr("Choose a valid WiFi Sensing firmware bundle.", "Kies een geldig WiFi Sensing-firmwarepakket."));
  }
  if (bundle.target !== target) {
    throw new Error(tr("The firmware bundle does not match the connected chip.", "Het firmwarepakket past niet bij de aangesloten chip."));
  }

  const invalid = () => new Error(tr("The firmware bundle contains invalid flash data.", "Het firmwarepakket bevat ongeldige flashgegevens."));
  const images = ["bootloader", "partition-table", "app"].map((name) => {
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
  for (let offset = 0; offset + 32 <= table.byteLength && table.getUint16(offset, true) === 0x50aa; offset += 32) {
    const label = new TextDecoder().decode(partitionTable.data.subarray(offset + 12, offset + 28)).split("\0")[0];
    if (label === "ws_config" && table.getUint8(offset + 2) === 1 && table.getUint8(offset + 3) === 0x40 &&
        table.getUint32(offset + 8, true) === sectorSize && table.getUint32(offset + 28, true) === 0) {
      configAddress = table.getUint32(offset + 4, true);
      break;
    }
  }
  if (!configAddress || configAddress !== bundle.settingsAddress) throw invalid();
  images.push({ address: configAddress, data: config });
  const sorted = [...images].sort((a, b) => a.address - b.address);
  let end = 0;
  for (const { address, data } of sorted) {
    if (!Number.isSafeInteger(address) || address < end || address % sectorSize !== 0) throw invalid();
    end = address + Math.ceil(data.length / sectorSize) * sectorSize;
  }
  return images;
}

async function readBundle(target, file) {
  let json;
  if (file) {
    if (file.size > maxBundleSize) {
      throw new Error(tr("The firmware bundle is too large.", "Het firmwarepakket is te groot."));
    }
    json = await file.text();
  } else {
    const response = await fetch(`/static/firmware-${target}.json`).catch(() => null);
    if (!response?.ok) {
      throw new Error(tr("This server could not provide firmware for the chip. Choose a local bundle under Advanced options.",
        "Deze server kon geen firmware voor de chip leveren. Kies onder Geavanceerde opties een lokaal pakket."));
    }
    json = await response.text();
  }
  try {
    return JSON.parse(json);
  } catch {
    throw new Error(tr("Choose a valid WiFi Sensing firmware bundle.", "Kies een geldig WiFi Sensing-firmwarepakket."));
  }
}

async function install(event) {
  event.preventDefault();
  progress.hidden = true;
  let config;
  try {
    config = configuration();
  } catch (error) {
    showStatus(error.message, true);
    return;
  }
  const file = $("bundle").files[0];
  settings.disabled = true;
  let transport;
  let loader;
  let phase = "port";
  try {
    showStatus(tr("Select the USB serial port for your ESP32.", "Selecteer de USB-seriële poort van je ESP32."));
    const port = await navigator.serial.requestPort();
    transport = new Transport(port);
    phase = "connect";
    showStatus(tr("Connecting to the ESP32…", "Verbinding maken met de ESP32…"));
    loader = new ESPLoader({ transport, baudrate: 115200 });
    await loader.main();
    const chip = loader.chip.CHIP_NAME;
    const target = chip.toLowerCase().replaceAll("-", "");
    phase = "bundle";
    if (!supportedChips.has(target)) {
      throw new Error(tr(`Chip ${chip} is unsupported.`, `Chip ${chip} wordt niet ondersteund.`));
    }
    showStatus(tr(`Loading firmware for ${chip}…`, `Firmware voor ${chip} laden…`));
    const images = parseBundle(await readBundle(target, file), target, config);

    phase = "write";
    progress.value = 0;
    progress.hidden = false;
    showStatus(tr(`Writing and verifying firmware for ${chip}. Keep USB connected.`,
      `Firmware voor ${chip} schrijven en controleren. Laat de USB-kabel aangesloten.`));
    await loader.writeFlash({
      fileArray: images,
      flashSize: "detect",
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
    try {
      await loader.after();
      showStatus(tr("Firmware verified. Check the dashboard for the node once it joins Wi-Fi.",
        "Firmware gecontroleerd. Kijk op het dashboard zodra de node met wifi is verbonden."));
    } catch {
      showStatus(tr("Firmware verified. Reset or power-cycle the ESP32 to start it.",
        "Firmware gecontroleerd. Reset de ESP32 of onderbreek kort de voeding om hem te starten."));
    }
  } catch (error) {
    if (phase === "port" && error.name === "NotFoundError") {
      showStatus(tr("No USB serial port selected.", "Geen USB-seriële poort geselecteerd."));
    } else if (phase === "bundle") {
      showStatus(error.message, true);
      await loader.after().catch(() => { /* Some boards require a manual reset. */ });
    } else if (phase === "write") {
      showStatus(tr("Flashing failed. Reconnect the USB cable and retry.", "Flashen mislukt. Sluit de USB-kabel opnieuw aan en probeer het opnieuw."), true);
    } else {
      showStatus(tr("Could not connect. Close other serial apps. If needed, hold BOOT, tap EN/RESET, release BOOT and retry.",
        "Kan geen verbinding maken. Sluit andere seriële apps. Houd zo nodig BOOT ingedrukt, druk kort op EN/RESET, laat BOOT los en probeer opnieuw."), true);
    }
    progress.hidden = true;
  } finally {
    await transport?.disconnect().catch(() => { /* Reset or cable removal can close the port. */ });
    config.fill(0);
    settings.disabled = false;
  }
}

if (!window.isSecureContext) {
  showStatus(tr("USB flashing requires HTTPS or localhost. Open the dashboard on one of those addresses.",
    "Voor flashen via USB is HTTPS of localhost vereist. Open het dashboard op een van die adressen."), true);
} else if (!navigator.serial) {
  showStatus(tr("Web Serial is unavailable. Use desktop Chrome or Edge.", "Web Serial is niet beschikbaar. Gebruik Chrome of Edge op een computer."), true);
} else {
  form.addEventListener("submit", install);
  settings.disabled = false;
}
