/**
 * Telemetry and Interface Module (T.I.M.) — garage shell.
 *
 * Four workspaces (Bay, Diagnose, Lab & Manual, Vehicle & Logs), one persistent
 * status strip, and the wiring between the page and the three workspace
 * modules. Everything is vanilla: no framework, no CDN, no build step.
 */

import { createBay } from "/static/js/bay.js";
import { createDiagnose } from "/static/js/diagnose.js";
import { createVehicle } from "/static/js/vehicle.js";
import { createFuelMap } from "/static/js/fuelmap.js";
import { createModuleScan } from "/static/js/module_scan.js";
import { createObservedMap } from "/static/js/observed_map.js";
import { createCaptures } from "/static/js/captures.js";

const body = document.body;
const deviceId = body.dataset.deviceId || "";
const byId = (id) => document.getElementById(id);

const WORKSPACES = ["bay", "diagnose", "lab", "vehicle"];

function readHash() {
  const name = (location.hash || "").replace("#", "").trim();
  return WORKSPACES.includes(name) ? name : "bay";
}

async function fetchJson(path, options = {}) {
  const response = await fetch(path, options);
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (error) {
      data = null;
    }
  }
  if (!response.ok) {
    const detail = data && data.detail ? data.detail : `Request failed (${response.status})`;
    throw new Error(detail);
  }
  return data;
}

function postJson(path, payload) {
  return fetchJson(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
}

function note(text) {
  const transcript = byId("transcript");
  if (transcript) transcript.textContent = text;
}

// ------------------------------------------------------------- garage card ----

// The summary sits above the switcher and answers two questions: what is in
// the garage, and how much room does it take. It reads only; every action
// still lives in the vehicle or captures panel.
let fleetToken = 0;
let fleetCard = null;

function ensureFleetStyles() {
  if (document.getElementById("tim-fleet-css")) return;
  const link = document.createElement("link");
  link.id = "tim-fleet-css";
  link.rel = "stylesheet";
  link.href = "/static/css/garage.css";
  document.head.append(link);
}

/** Bytes as the owner reads them: one decimal, kB or MB. */
function bytesLabel(value) {
  const bytes = Number(value);
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 kB";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} kB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function dayLabel(value) {
  const text = String(value || "").trim();
  if (!text) return "never";
  const parsed = new Date(text);
  if (Number.isNaN(parsed.getTime())) return text.slice(0, 10);
  return parsed.toLocaleDateString();
}

function plural(count, word) {
  const number = Number(count);
  return `${Number.isFinite(number) ? number : 0} ${word}${number === 1 ? "" : "s"}`;
}

function ensureFleetCard() {
  if (fleetCard && fleetCard.isConnected) return fleetCard;
  const root = byId("vehicle-root");
  if (!root || !root.parentElement) return null;
  const card = document.createElement("section");
  card.id = "tim-fleet";
  card.className = "tim-fleet";
  card.setAttribute("aria-label", "Garage");

  const head = document.createElement("header");
  head.className = "tim-fleet-head";
  const title = document.createElement("h2");
  title.className = "tim-fleet-title";
  title.textContent = "Garage";
  const lede = document.createElement("p");
  lede.className = "tim-fleet-lede";
  lede.textContent = "Each profile keeps its own captures, recordings and codes. Pick a car to switch to it.";
  head.append(title, lede);

  const list = document.createElement("ul");
  list.className = "tim-fleet-list";
  list.id = "tim-fleet-list";
  const storage = document.createElement("p");
  storage.className = "tim-fleet-storage";
  storage.id = "tim-fleet-storage";
  storage.textContent = "Reading storage…";
  const noteLine = document.createElement("p");
  noteLine.className = "tim-fleet-note";
  noteLine.textContent =
    "Deleting a capture or a recording is what frees this space. T.I.M. never prunes your data on its own.";

  card.append(head, list, storage, noteLine);
  root.parentElement.insertBefore(card, root);
  fleetCard = card;
  return card;
}

function carFacts(car) {
  const facts = [];
  facts.push([`last drive ${dayLabel(car.last_recording)}`, car.last_recording ? "muted" : "muted"]);
  facts.push([plural(car.captures, "capture"), "muted"]);
  if (!car.last_scan) {
    facts.push(["no scan yet", "muted"]);
  } else if (Number(car.codes_reported) > 0) {
    facts.push([`${plural(car.codes_reported, "code")} reported`, "warn"]);
  } else if (Number(car.codes_not_read) > 0) {
    // A scan that read nothing must never read as a clean engine.
    facts.push([`codes not read (${plural(car.codes_not_read, "module")})`, "warn"]);
  } else {
    facts.push(["no codes reported", "muted"]);
  }
  return facts;
}

function paintFleet(card, fleet, storage) {
  const list = card.querySelector("#tim-fleet-list");
  if (!list) return;
  list.replaceChildren();
  const cars = (fleet && fleet.cars) || [];
  if (!cars.length) {
    const empty = document.createElement("li");
    empty.className = "tim-fleet-label";
    empty.textContent = "No vehicle profiles yet.";
    list.append(empty);
    return;
  }
  cars.forEach((car) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tim-fleet-car";
    button.dataset.deviceId = String(car.device_id);
    if (String(car.device_id) === String(deviceId)) button.setAttribute("aria-current", "true");
    button.title = "Switch to this vehicle";

    const identity = document.createElement("span");
    const name = document.createElement("span");
    name.className = "tim-fleet-name";
    name.textContent = car.name || `Vehicle ${car.device_id}`;
    identity.append(name);
    if (car.label) {
      const model = document.createElement("span");
      model.className = "tim-fleet-label";
      model.textContent = ` ${car.label}`;
      identity.append(model);
    }

    const facts = document.createElement("span");
    facts.className = "tim-fleet-facts";
    carFacts(car).forEach(([text, tone]) => {
      const fact = document.createElement("span");
      fact.className = "tim-fleet-fact";
      fact.dataset.tone = tone;
      fact.textContent = text;
      facts.append(fact);
    });

    button.append(identity, facts);
    button.addEventListener("click", () => switchToDevice(car.device_id));
    item.append(button);
    list.append(item);
  });

  const line = card.querySelector("#tim-fleet-storage");
  if (!line) return;
  const sizes = new Map(((storage && storage.devices) || []).map((row) => [Number(row.device_id), row]));
  const parts = [`All data: ${bytesLabel(storage && storage.db_bytes)}`];
  cars.forEach((car) => {
    const row = sizes.get(Number(car.device_id)) || {};
    parts.push(
      `${car.name || `Vehicle ${car.device_id}`}: ${plural(row.captures || 0, "capture")} ` +
        `(${bytesLabel(row.capture_bytes)}), ${plural(row.samples || 0, "sample")}`,
    );
  });
  line.textContent = parts.join(" · ");
}

async function refreshFleet() {
  const card = ensureFleetCard();
  if (!card) return;
  const token = ++fleetToken;
  try {
    const [fleet, storage] = await Promise.all([fetchJson("/api/fleet"), fetchJson("/api/storage")]);
    if (token !== fleetToken) return;
    paintFleet(card, fleet, storage);
  } catch (error) {
    const line = card.querySelector("#tim-fleet-storage");
    if (line) line.textContent = `Garage summary unavailable: ${error.message || String(error)}`;
  }
}

/** The one switch path: end the old recording, then move the page. */
async function switchToDevice(id) {
  if (!id || String(id) === String(deviceId)) return;
  // End the old vehicle's recording before the page moves, so a log cannot
  // attach to the profile the user is leaving.
  try {
    // Stop unconditionally: the recorder is safe to stop when idle, and a
    // recording started by another path must not outlive the switch.
    await fetch(`/api/devices/${deviceId}/telemetry/record/stop`, { method: "POST", keepalive: true });
    await fetch(`/api/devices/${deviceId}/provider/switch`, { method: "POST", keepalive: true });
  } catch (error) {
    // The page still moves; the server releases the adapter on its own stop.
  }
  location.href = `/devices/${id}`;
}

// --------------------------------------------------------------- workspaces ----

let current = readHash();

function showWorkspace(name, { focus = false } = {}) {
  if (!WORKSPACES.includes(name)) name = "bay";
  current = name;
  document.querySelectorAll("[data-workspace-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.workspacePanel !== name;
  });
  document.querySelectorAll("#workspace-nav [data-workspace]").forEach((button) => {
    const on = button.dataset.workspace === name;
    button.setAttribute("aria-selected", on ? "true" : "false");
    button.classList.toggle("active", on);
    if (on && focus) button.focus();
  });
  if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  if (name === "diagnose") {
    diagnose.refresh();
    moduleScan.refresh();
  }
  if (name === "vehicle") {
    vehicle.refresh();
    captures.refresh();
    refreshFleet();
  }
  window.dispatchEvent(new Event("resize"));
}

// ------------------------------------------------------------ status strip ----

let lastBay = null;

function setChip(id, text, tone) {
  const node = byId(id);
  if (!node) return;
  if (text !== undefined) node.textContent = text;
  if (tone) node.dataset.tone = tone;
}

function adapterLabel(adapter) {
  const state = (adapter && adapter.state) || "disconnected";
  // "ELM327 (simulated)" reads as "ELM327" in the strip: the state word
  // already says whether the numbers are live or demo.
  const name = ((adapter && adapter.name) || "Adapter").replace(/\s*\(.*?\)\s*/g, " ").trim();
  const voltage = adapter && adapter.voltage;
  if (state === "live") return voltage == null ? `${name} · live` : `${name} · ${Number(voltage).toFixed(1)} V`;
  if (state === "reconnecting") return "Reconnecting";
  if (state === "connecting") return "Connecting";
  return "Disconnected";
}

function updateStrip(payload) {
  if (!payload) return;
  lastBay = payload;
  const adapter = payload.adapter || {};
  const state = adapter.state || "disconnected";
  setChip("adapter-text", adapterLabel(adapter), state);
  const chip = byId("adapter-chip");
  if (chip) chip.dataset.state = state;

  const source = payload.source || "none";
  const sourceText = { live: "Live", replay: "Replay", none: "No source" }[source] || "No source";
  setChip("source-chip", sourceText, source === "live" ? "ok" : "muted");

  const voltage = adapter.voltage;
  if (adapter.voltage_unavailable || voltage == null) {
    setChip("voltage-chip", "Voltage unavailable", "warn");
    byId("voltage-chip").title = adapter.voltage_note || "The adapter did not report a supply voltage.";
  } else {
    setChip("voltage-chip", `${Number(voltage).toFixed(1)} V`, "muted");
    byId("voltage-chip").title = adapter.voltage_note || "";
  }

  const power = payload.power || {};
  const powerChip = byId("power-chip");
  if (powerChip) {
    const paused = Boolean(power.paused_by_voltage);
    powerChip.hidden = !paused;
    if (paused) powerChip.textContent = power.reason || "Polling paused to slow battery drain";
  }

  // The profile this page belongs to. A known mismatch blocks recordings on the
  // server as well: a log must not land in the wrong vehicle's history.
  const vehicle = payload.vehicle || {};
  if (vehicle.label) setChip("vehicle-chip", vehicle.label, "muted");
  const match = payload.vehicle_match || {};
  const banner = byId("vehicle-mismatch");
  if (banner) {
    const mismatch = match.state === "mismatch";
    banner.hidden = !mismatch;
    if (mismatch) {
      banner.textContent = `${match.reason} Recording is blocked until you switch to the matching profile.`;
    }
  }
}

// --------------------------------------------------------------- recording ----

let recordStarted = 0;
let recordTimer = null;

function paintRecordTimer() {
  const node = byId("record-timer");
  if (!node) return;
  if (!recordStarted) {
    node.textContent = "00:00";
    return;
  }
  const seconds = Math.max(0, Math.floor((Date.now() - recordStarted) / 1000));
  const mm = String(Math.floor(seconds / 60)).padStart(2, "0");
  const ss = String(seconds % 60).padStart(2, "0");
  node.textContent = `${mm}:${ss}`;
}

function setRecording(on) {
  const button = byId("record-btn");
  if (button) {
    button.setAttribute("aria-pressed", on ? "true" : "false");
    button.textContent = on ? "Stop recording" : "Record";
  }
  recordStarted = on ? Date.now() : 0;
  paintRecordTimer();
  if (recordTimer) {
    clearInterval(recordTimer);
    recordTimer = null;
  }
  if (on) recordTimer = setInterval(paintRecordTimer, 1000);
}

async function toggleRecording() {
  const button = byId("record-btn");
  const on = button && button.getAttribute("aria-pressed") === "true";
  try {
    if (on) {
      await postJson(`/api/devices/${deviceId}/telemetry/record/stop`, {});
      setRecording(false);
      note("Recording saved to the session log.");
    } else {
      await postJson(`/api/devices/${deviceId}/telemetry/record/start`, { notes: "Garage session" });
      setRecording(true);
      note("Recording. Disconnect gaps are marked, not filled in.");
    }
  } catch (error) {
    note(`Recording failed: ${error.message}`);
  }
}

// ------------------------------------------------------------------ adapter ----

function fillAdapterDialog(payload) {
  const form = byId("adapter-form");
  const state = byId("adapter-state");
  if (!form) return;
  const adapter = (payload && payload.adapter) || {};
  if (state) {
    state.textContent = `${adapterLabel(adapter)} · ${adapter.protocol || "protocol not reported"}`;
  }
}

async function connectAdapter() {
  const form = byId("adapter-form");
  if (!form) return;
  const data = new FormData(form);
  const mode = String(data.get("mode") || "auto");
  const payload = {
    mode,
    port: String(data.get("port") || "").trim() || null,
    host: String(data.get("host") || "").trim() || null,
    baud: Number(data.get("baud") || 38400),
    tcp_port: Number(data.get("tcp_port") || 35000),
  };
  try {
    await postJson(`/api/devices/${deviceId}/telemetry/start`, payload);
    note("Adapter connected.");
    const dialog = byId("adapter-dialog");
    if (dialog && dialog.open) dialog.close();
    await tick();
  } catch (error) {
    note(`Adapter did not open: ${error.message}`);
  }
}

async function disconnectAdapter() {
  try {
    await postJson(`/api/devices/${deviceId}/telemetry/stop`, {});
    note("Adapter disconnected. No retries will run.");
    await tick();
  } catch (error) {
    note(`Adapter did not close: ${error.message}`);
  }
}

// -------------------------------------------------------------------- boot ----

const bay = createBay({
  root: byId("bay-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
});

const diagnose = createDiagnose({
  root: byId("diagnose-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
  onStartTree: async (code) => {
    if (!code) return;
    document.dispatchEvent(new CustomEvent("tim-start-tree", { detail: { code } }));
    const panel = document.querySelector('.tab-panel[data-panel="diagnostic"]');
    if (panel) panel.hidden = false;
    note(`Guided tree started for ${code}.`);
  },
  onAsk: (payload) => {
    const question = payload && payload.question ? payload.question : "";
    if (!question) return;
    document.dispatchEvent(new CustomEvent("tim-ask", { detail: { question } }));
    note("Asking T.I.M. with the stored codes and the live limitations.");
  },
});

const vehicle = createVehicle({
  root: byId("vehicle-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
  onSwitchDevice: (id) => switchToDevice(id),
});

const fuelmap = createFuelMap({
  root: byId("fuelmap-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
});

const moduleScan = createModuleScan({
  root: byId("module-scan-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
});

const observedMap = createObservedMap({
  root: byId("observed-map-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
});

const captures = createCaptures({
  root: byId("capture-root"),
  deviceId,
  fetchJson,
  onError: (error) => note(error.message || String(error)),
});

function showLabMode(mode) {
  const panels = {
    "3d": byId("lab-shell-3d"),
    fuelmap: byId("fuelmap-root"),
    observed: byId("observed-map-root"),
  };
  Object.entries(panels).forEach(([key, node]) => {
    if (node) node.hidden = key !== mode;
  });
  document.querySelectorAll("[data-lab-mode]").forEach((button) => {
    const on = button.dataset.labMode === mode;
    button.setAttribute("aria-selected", on ? "true" : "false");
    button.classList.toggle("active", on);
  });
  if (mode === "fuelmap") {
    fuelmap.refresh();
  } else if (mode === "observed") {
    observedMap.refresh();
  } else {
    window.dispatchEvent(new Event("resize"));
  }
}

let ticking = false;

async function tick() {
  if (!deviceId || ticking) return;
  ticking = true;
  try {
    const payload = await fetchJson(`/api/devices/${deviceId}/bay`);
    updateStrip(payload);
    bay.update(payload);
  } catch (error) {
    const chip = byId("adapter-chip");
    if (chip) chip.dataset.state = "disconnected";
    setChip("adapter-text", "Disconnected", "disconnected");
  } finally {
    ticking = false;
  }
}

function bindShell() {
  document.querySelectorAll("#workspace-nav [data-workspace]").forEach((button) => {
    button.addEventListener("click", () => showWorkspace(button.dataset.workspace, { focus: true }));
  });
  window.addEventListener("hashchange", () => showWorkspace(readHash()));
  document.querySelectorAll("[data-lab-mode]").forEach((button) => {
    button.addEventListener("click", () => showLabMode(button.dataset.labMode));
  });

  const adapterChip = byId("adapter-chip");
  const dialog = byId("adapter-dialog");
  if (adapterChip && dialog) {
    adapterChip.addEventListener("click", () => {
      fillAdapterDialog(lastBay);
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
    });
  }
  const connect = byId("adapter-connect");
  if (connect) connect.addEventListener("click", connectAdapter);
  const disconnect = byId("adapter-disconnect");
  if (disconnect) disconnect.addEventListener("click", disconnectAdapter);

  const record = byId("record-btn");
  if (record) record.addEventListener("click", toggleRecording);

  // Mirror the voice state into the strip: the mic ring only shows while the
  // microphone is actually open.
  const voiceState = byId("voice-state");
  const ptt = byId("ptt");
  if (voiceState && ptt) {
    const paint = () => {
      const state = voiceState.dataset.state || "idle";
      ptt.dataset.voice = state;
      ptt.setAttribute("aria-pressed", state === "listening" ? "true" : "false");
      ptt.textContent = state === "listening" ? "Listening…" : state === "speaking" ? "Speaking…" : "Hold to talk";
    };
    new MutationObserver(paint).observe(voiceState, { attributes: true, attributeFilter: ["data-state"] });
    paint();
  }
}

function startPolling() {
  if (!deviceId) return;
  tick();
  setInterval(() => {
    if (!document.hidden) tick();
  }, 1000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) tick();
  });
}

function boot() {
  ensureFleetStyles();
  bindShell();
  showWorkspace(current);
  startPolling();
  diagnose.refresh();
  vehicle.refresh();
  refreshFleet();
  // Codes and sizes change from other panels; refresh when the owner looks
  // again, and once a minute while the page stays open.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshFleet();
  });
  setInterval(() => {
    if (!document.hidden) refreshFleet();
  }, 60000);
  // The shop tools live in tabs; open the ledger so the workspace is never a
  // blank panel on first visit.
  window.addEventListener("load", () => {
    const tab = document.querySelector('#build-tabs [data-tab="maintenance"]');
    if (tab) tab.click();
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
