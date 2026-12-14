/**
 * Telemetry and Interface Module (T.I.M.) — shop-floor HUD controller.
 *
 * One module drives the 3D lab, the multi-PID oscilloscope, the garage HUD,
 * the manual dock, the ledger/spec/interval/diagnostic/recording panels and
 * the multi-client sync. Everything is vanilla: no framework, no CDN.
 */
import { createLab } from "/static/js/lab3d.js";
import { changePage, closeManual, currentPage, MANUAL_HIT_CLASS, openManual, setManualContext } from "/static/js/manual-pane.js";

const body = document.body;
const deviceId = body.dataset.deviceId || "";
const byId = (id) => document.getElementById(id);
const lab = createLab(byId("lab") || document.createElement("canvas"));
setManualContext({ deviceId });

// ------------------------------------------------------------------ helpers ----

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[char]));
}

function num(value, decimals = 0, suffix = "") {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
  return `${Number(value).toFixed(decimals)}${suffix}`;
}

async function api(path, options = {}) {
  try {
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
    return { ok: response.ok, status: response.status, data };
  } catch (error) {
    return { ok: false, status: 0, data: null, error };
  }
}

function postJson(path, payload) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
}

function note(text) {
  const transcript = byId("transcript");
  if (transcript) transcript.textContent = text;
}

const state = {
  pids: {},
  dtcs: [],
  connected: true,
  sourceMode: null,
  replay: null,
  recording: { recording: false, session_id: null, samples: 0 },
  voice: "idle",
  tree: null,
  tab: "scope",
  manuals: [],
  hotspots: [],
  ledgerEditing: null,
  pendingPhotoEntry: null,
  pins: [],
  assistant: "",
  hudOpen: false,
  socket: null,
  heartbeat: null,
  reconnectTimer: null,
  reconnectDelay: 800,
};

// ------------------------------------------------------------- oscilloscope ----

const SCOPE_CAPACITY = 400; // per channel: 6 x 400 = 2400 retained samples

const CHANNELS = [
  { key: "rpm", label: "RPM", color: "#d97742", decimals: 0, safe: null },
  { key: "stft_b1", label: "STFT", color: "#8bc34a", decimals: 1, suffix: "%", safe: [-10, 10] },
  { key: "ltft_b1", label: "LTFT", color: "#b388ff", decimals: 1, suffix: "%", safe: [-10, 10] },
  { key: "maf_gs", label: "MAF", color: "#3d7ea6", decimals: 2, suffix: " g/s", safe: null },
  { key: "o2_b1s1_v", label: "O2", color: "#ffb300", decimals: 2, suffix: " V", safe: [0.1, 0.9] },
  { key: "coolant_temp_c", label: "COOL", color: "#e53935", decimals: 1, suffix: " C", safe: [null, 105] },
].map((channel) => ({ ...channel, values: [], visible: true, manualRange: null }));

const scope = {
  paused: false,
  hover: null,
  scrub: null,
  canvas: byId("scope"),
  hudCanvas: byId("hud-scope"),
  lastDraw: 0,
};

function channelRange(channel) {
  if (channel.manualRange) return channel.manualRange;
  const values = channel.values.filter((value) => value !== null && Number.isFinite(value));
  if (!values.length) return channel.safe ? [Math.min(...channel.safe.filter((v) => v !== null), -1), Math.max(...channel.safe.filter((v) => v !== null), 1)] : [0, 1];
  let low = Math.min(...values);
  let high = Math.max(...values);
  if (channel.safe) {
    const [safeLow, safeHigh] = channel.safe;
    if (safeLow !== null) low = Math.min(low, safeLow);
    if (safeHigh !== null) high = Math.max(high, safeHigh);
  }
  if (high - low < 1e-6) {
    high += 1;
    low -= 1;
  }
  const pad = (high - low) * 0.12;
  return [low - pad, high + pad];
}

function pushSample(pids) {
  CHANNELS.forEach((channel) => {
    const raw = pids ? pids[channel.key] : null;
    const value = raw === null || raw === undefined || Number.isNaN(Number(raw)) ? null : Number(raw);
    channel.values.push(value);
    if (channel.values.length > SCOPE_CAPACITY) channel.values.splice(0, channel.values.length - SCOPE_CAPACITY);
  });
}

function buildScopeLegend() {
  const holder = byId("scope-controls");
  if (!holder) return;
  holder.innerHTML = "";
  CHANNELS.forEach((channel) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `channel${channel.visible ? "" : " off"}`;
    button.dataset.pid = channel.key;
    button.style.borderColor = channel.color;
    button.style.color = channel.color;
    button.textContent = channel.label;
    button.title = `Toggle ${channel.label} and click again while holding Shift to reset its Y range`;
    button.addEventListener("click", (event) => {
      if (event.shiftKey) {
        channel.manualRange = null;
        note(`${channel.label} Y range reset to auto.`);
        return;
      }
      channel.visible = !channel.visible;
      button.classList.toggle("off", !channel.visible);
    });
    holder.append(button);
  });
  const auto = byId("scope-auto");
  if (auto && !auto.dataset.bound) {
    auto.dataset.bound = "1";
    auto.addEventListener("click", () => {
      CHANNELS.forEach((channel) => {
        channel.manualRange = null;
      });
      note("Scope Y ranges are automatic again.");
    });
  }
  const pause = byId("scope-pause");
  if (pause && !pause.dataset.bound) {
    pause.dataset.bound = "1";
    pause.addEventListener("click", () => {
      scope.paused = !scope.paused;
      pause.textContent = scope.paused ? "Resume" : "Pause";
      if (!scope.paused) scope.scrub = null;
    });
  }
}

function valueAtIndex(channel, index) {
  const length = channel.values.length;
  if (!length) return null;
  const clamped = Math.max(0, Math.min(length - 1, index));
  const item = channel.values[clamped];
  return item === undefined ? null : item;
}

function scopeLength() {
  const first = CHANNELS.find((channel) => channel.values.length) || CHANNELS[0];
  return Math.max(1, first.values.length);
}

/**
 * Matches a canvas backing store to its CSS box, so the scope stays sharp on a
 * high-DPI shop tablet and never stretches when the panel or the HUD resizes.
 * Callers draw in CSS pixels; the returned context is pre-scaled by the DPR.
 */
function prepareCanvas(canvas) {
  if (!canvas) return null;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const width = Math.round(canvas.clientWidth || 0);
  const height = Math.round(canvas.clientHeight || 0);
  // A canvas in a hidden tab or an unopened HUD has no box: skip the frame
  // instead of resizing the backing store from its own pixel size.
  if (width < 1 || height < 1) return null;
  const backingWidth = Math.round(width * dpr);
  const backingHeight = Math.round(height * dpr);
  if (canvas.width !== backingWidth || canvas.height !== backingHeight) {
    canvas.width = backingWidth;
    canvas.height = backingHeight;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, width, height };
}

function drawSingleScope(canvas, channels, options = {}) {
  const prepared = prepareCanvas(canvas);
  if (!prepared) return;
  const { ctx, width, height } = prepared;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = options.background || "#090b0f";
  ctx.fillRect(0, 0, width, height);

  const visible = channels.filter((channel) => channel.visible);
  if (!visible.length) {
    ctx.fillStyle = "#6b7684";
    ctx.font = "14px DejaVu Sans, sans-serif";
    ctx.fillText("Every channel is hidden. Toggle one to plot it.", 16, height / 2);
    return;
  }
  const laneHeight = height / visible.length;
  const total = Math.max(2, options.windowed ? visible[0].values.length : scopeLength());
  const endIndex = scope.paused && scope.scrub !== null ? Math.min(scope.scrub, total - 1) : total - 1;

  visible.forEach((channel, lane) => {
    const top = lane * laneHeight + 8;
    const laneBottom = (lane + 1) * laneHeight - 8;
    const plotHeight = Math.max(6, laneBottom - top);
    const [low, high] = channelRange(channel);
    const span = Math.max(1e-6, high - low);
    const toY = (value) => laneBottom - ((value - low) / span) * plotHeight;

    ctx.strokeStyle = "rgba(255,255,255,0.06)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, top);
    ctx.lineTo(width, top);
    ctx.stroke();

    if (channel.safe) {
      const [safeLow, safeHigh] = channel.safe;
      ctx.fillStyle = "rgba(229,57,53,0.16)";
      if (safeLow !== null) {
        const y = toY(safeLow);
        if (y < laneBottom) ctx.fillRect(0, Math.max(top, y), width, laneBottom - Math.max(top, y));
      }
      if (safeHigh !== null) {
        const y = toY(safeHigh);
        if (y > top) ctx.fillRect(0, top, width, Math.min(laneBottom, y) - top);
      }
    }

    ctx.strokeStyle = channel.color;
    ctx.lineWidth = options.thin ? 1.2 : 1.8;
    ctx.beginPath();
    let started = false;
    for (let index = 0; index <= endIndex; index += 1) {
      const value = valueAtIndex(channel, Math.min(index, channel.values.length - 1));
      if (value === null) {
        started = false;
        continue;
      }
      const x = (index / (total - 1)) * width;
      const y = toY(value);
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else {
        ctx.lineTo(x, y);
      }
    }
    ctx.stroke();

    ctx.fillStyle = channel.color;
    ctx.font = `600 ${options.thin ? 11 : 13}px DejaVu Sans, sans-serif`;
    const latest = valueAtIndex(channel, endIndex);
    const label = `${channel.label} ${latest === null ? "--" : num(latest, channel.decimals, channel.suffix || "")}`;
    ctx.fillText(label, 8, top + (options.thin ? 12 : 16));
  });

  // Crosshair and scrub cursor.
  const cursor = scope.scrub !== null && scope.paused ? scope.scrub : scope.hover;
  if (cursor !== null && cursor >= 0 && cursor < total) {
    const x = (cursor / (total - 1)) * width;
    ctx.strokeStyle = "rgba(255,255,255,0.4)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, height);
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

function scopeIndexFromEvent(event) {
  const canvas = scope.canvas;
  if (!canvas) return null;
  const rect = canvas.getBoundingClientRect();
  if (!rect.width) return null;
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  return Math.round(ratio * (Math.max(2, scopeLength()) - 1));
}

function updateScopeReadout(index) {
  const readout = byId("scope-readout");
  if (!readout) return;
  const target = index === null ? Math.max(2, scopeLength()) - 1 : index;
  const parts = CHANNELS.filter((channel) => channel.visible).map((channel) => {
    const value = valueAtIndex(channel, target);
    return `${channel.label} ${value === null ? "--" : num(value, channel.decimals, channel.suffix || "")}`;
  });
  readout.textContent = `${scope.paused ? "paused" : "live"} @ ${target}: ${parts.join("  ") || "no channel"}`;
}

function bindScopeEvents() {
  const canvas = scope.canvas;
  if (!canvas || canvas.dataset.bound) return;
  canvas.dataset.bound = "1";
  canvas.addEventListener("mousemove", (event) => {
    scope.hover = scopeIndexFromEvent(event);
    updateScopeReadout(scope.hover);
  });
  canvas.addEventListener("mouseleave", () => {
    scope.hover = null;
    updateScopeReadout(null);
  });
  canvas.addEventListener("pointerdown", (event) => {
    if (!scope.paused) return;
    scope.scrub = scopeIndexFromEvent(event);
    updateScopeReadout(scope.scrub);
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!scope.paused || scope.scrub === null) return;
    scope.scrub = scopeIndexFromEvent(event);
    updateScopeReadout(scope.scrub);
  });
}

// ---------------------------------------------------------------------- HUD ----

const HUD_FIELDS = [
  { key: "rpm", label: "RPM", decimals: 0, threshold: (pids) => pids.rpm > 6500 },
  { key: "coolant_temp_c", label: "COOLANT", decimals: 0, suffix: " C", threshold: (pids) => pids.coolant_temp_c > 105 },
  { key: "stft_b1", label: "STFT", decimals: 1, suffix: "%", threshold: (pids) => Math.abs(pids.stft_b1) > 10 },
  { key: "ltft_b1", label: "LTFT", decimals: 1, suffix: "%", threshold: (pids) => Math.abs(pids.ltft_b1) > 10 },
  { key: "battery_v", label: "BATTERY", decimals: 1, suffix: " V", threshold: (pids) => pids.battery_v < 12.2 && pids.rpm > 500 },
  { key: "load_pct", label: "LOAD", decimals: 0, suffix: "%", threshold: () => false },
  { key: "vehicle_speed_kph", label: "SPEED", decimals: 0, suffix: " km/h", threshold: () => false },
];

function buildHud() {
  const grid = byId("hud-grid");
  if (!grid || grid.dataset.built) return;
  grid.dataset.built = "1";
  grid.innerHTML = HUD_FIELDS.map((field) => `
    <article class="hud-card" data-hud-key="${field.key}">
      <span class="hud-label">${esc(field.label)}</span>
      <strong class="hud-value" id="hud-${field.key}">--</strong>
    </article>
  `).join("");
}

function updateHud(pids) {
  if (!state.hudOpen) return;
  HUD_FIELDS.forEach((field) => {
    const node = byId(`hud-${field.key}`);
    const card = node ? node.closest(".hud-card") : null;
    if (!node) return;
    const value = pids ? pids[field.key] : null;
    node.textContent = num(value, field.decimals, field.suffix || "");
    let level = "";
    if (card && value !== null && value !== undefined) {
      if (field.threshold(pids)) level = field.key === "battery_v" ? "critical" : "warn";
    }
    if (card) {
      card.classList.toggle("warn", level === "warn");
      card.classList.toggle("critical", level === "critical");
    }
  });
  const alertBox = byId("hud-alerts");
  if (alertBox) {
    const bits = [];
    if (state.dtcs.length) bits.push(`DTC ${state.dtcs.join(", ")}`);
    if (state.recording.recording) bits.push(`REC ${state.recording.samples} samples`);
    if (state.replay) bits.push(`REPLAY x${state.replay.speed}`);
    if (state.voice !== "idle") bits.push(`VOICE ${state.voice.toUpperCase()}`);
    if (state.connected === false) bits.push("ADAPTER DROPPED");
    alertBox.textContent = bits.join("   •   ") || "nominal";
    alertBox.dataset.state = state.dtcs.length || state.connected === false ? "alert" : "ok";
  }
}

let anomalyTimer = null;

async function pollAnomalies() {
  if (!deviceId || !state.hudOpen || document.hidden) return;
  const { ok, data } = await api(`/api/devices/${deviceId}/telemetry/anomalies`);
  if (!ok || !data) return;
  const flagged = new Map();
  (data.anomalies || []).forEach((anomaly) => {
    const key = anomaly.id || "";
    const level = anomaly.severity === "critical" ? "critical" : "warn";
    const target = key.startsWith("stft") ? "stft_b1"
      : key.startsWith("ltft") ? "ltft_b1"
        : key.startsWith("coolant") ? "coolant_temp_c"
          : key.startsWith("battery") ? "battery_v"
            : key.startsWith("misfire") ? "rpm" : null;
    if (target) flagged.set(target, level);
  });
  HUD_FIELDS.forEach((field) => {
    const card = document.querySelector(`.hud-card[data-hud-key="${field.key}"]`);
    if (!card) return;
    const level = flagged.get(field.key);
    if (level === "critical") {
      card.classList.add("critical");
      card.classList.remove("warn");
    } else if (level === "warn") {
      card.classList.add("warn");
      card.classList.remove("critical");
    }
  });
  const alertBox = byId("hud-alerts");
  if (alertBox && (data.anomalies || []).length) {
    alertBox.textContent = data.anomalies.map((anomaly) => `${anomaly.label}: ${anomaly.value}${anomaly.unit || ""}`).join("   •   ");
    alertBox.dataset.state = "alert";
    if (data.anomalies.some((anomaly) => anomaly.severity === "critical")) chime("error");
  }
}

function setHud(open) {
  const overlay = byId("hud-overlay");
  if (!overlay) return;
  state.hudOpen = Boolean(open);
  overlay.hidden = !state.hudOpen;
  body.classList.toggle("hud-mode", state.hudOpen);
  const toggle = byId("hud-toggle");
  if (toggle) toggle.textContent = state.hudOpen ? "Exit T.I.M. HUD" : "Launch T.I.M. HUD";
  if (state.hudOpen) {
    buildHud();
    updateHud(state.pids);
    pollAnomalies();
    if (!anomalyTimer) anomalyTimer = setInterval(pollAnomalies, 2000);
  } else if (anomalyTimer) {
    clearInterval(anomalyTimer);
    anomalyTimer = null;
  }
  window.dispatchEvent(new Event("resize"));
}

// ------------------------------------------------------------- status chimes ----

let audio = { ctx: null };
const CHIMES = {
  listening: { frequency: 660, duration: 0.09, type: "sine" },
  executing: { frequency: 880, duration: 0.07, type: "triangle" },
  error: { frequency: 180, duration: 0.18, type: "square" },
};

function ensureAudio() {
  if (audio.ctx) return audio.ctx;
  const Ctor = window.AudioContext || window.webkitAudioContext;
  if (!Ctor) return null;
  try {
    audio.ctx = new Ctor();
  } catch (error) {
    audio.ctx = null;
  }
  return audio.ctx;
}

function chime(kind) {
  const spec = CHIMES[kind];
  const ctx = ensureAudio();
  if (!spec || !ctx) return;
  try {
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    const oscillator = ctx.createOscillator();
    const gain = ctx.createGain();
    oscillator.type = spec.type;
    oscillator.frequency.value = spec.frequency;
    gain.gain.setValueAtTime(0.0001, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + spec.duration);
    oscillator.connect(gain).connect(ctx.destination);
    oscillator.start();
    oscillator.stop(ctx.currentTime + spec.duration + 0.02);
  } catch (error) {
    /* audio is a convenience, never a requirement */
  }
}

// ------------------------------------------------------------------- gauges ----

const o2History = [];

function gauge(id, text) {
  const node = byId(id);
  if (node) node.textContent = text;
}

function drawSpark() {
  const prepared = prepareCanvas(byId("o2-spark"));
  if (!prepared) return;
  const { ctx, width: w, height: h } = prepared;
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = "#8bc34a";
  ctx.lineWidth = 2;
  ctx.beginPath();
  o2History.forEach((value, index) => {
    const x = (index / Math.max(1, o2History.length - 1)) * (w - 4) + 2;
    const y = h - 4 - Math.max(0, Math.min(1, value)) * (h - 8);
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
}

function drawWave() {
  const prepared = prepareCanvas(byId("voice-wave"));
  if (!prepared) return;
  const { ctx, width: w, height: h } = prepared;
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = state.voice === "speaking" ? "#d97742" : "#b388ff";
  ctx.lineWidth = 2;
  ctx.beginPath();
  const now = performance.now() / 1000;
  // One sample buffer per frame: allocating inside the loop churned ~1 MB/s
  // of short-lived arrays while the mic was open.
  let samples = null;
  if (analyser) {
    if (!waveData || waveData.length !== analyser.fftSize) waveData = new Uint8Array(analyser.fftSize);
    analyser.getByteTimeDomainData(waveData);
    samples = waveData;
  }
  for (let i = 0; i < w; i += 4) {
    let amp = 0.15;
    if (samples) {
      amp = Math.abs(samples[i % samples.length] - 128) / 128;
    } else if (state.voice === "speaking") {
      amp = 0.35 + 0.25 * Math.sin(now * 14 + i * 0.08);
    }
    const y = h / 2 + Math.sin(i * 0.08 + now * 6) * amp * (h * 0.4);
    if (i === 0) ctx.moveTo(i, y);
    else ctx.lineTo(i, y);
  }
  ctx.stroke();
}

function applyTick(message) {
  const pids = message.pids || {};
  state.pids = pids;
  if (message.dtcs) state.dtcs = message.dtcs;
  if (message.source_mode !== undefined) state.sourceMode = message.source_mode;
  if (message.connected !== undefined) state.connected = message.connected;
  if (message.scenario) body.dataset.scenario = message.scenario;
  pushSample(pids);
  lab.setTelemetry(pids, state.dtcs);
  gauge("g-rpm", num(pids.rpm, 0));
  gauge("g-coolant", pids.coolant_temp_c == null ? "--" : `${Number(pids.coolant_temp_c).toFixed(0)} C`);
  gauge("g-stft", num(pids.stft_b1, 1, "%"));
  gauge("g-ltft", num(pids.ltft_b1, 1, "%"));
  gauge("g-timing", num(pids.timing_advance_deg, 1, "°"));
  gauge("g-battery", num(pids.battery_v, 1, " V"));
  gauge("g-speed", num(pids.vehicle_speed_kph, 0));
  gauge("g-load", num(pids.load_pct, 0, "%"));
  const trim = byId("trim-bar");
  if (trim && pids.stft_b1 != null) {
    const clamped = Math.max(-25, Math.min(25, Number(pids.stft_b1)));
    trim.style.width = `${Math.abs(clamped) * 2}%`;
    trim.style.marginLeft = clamped >= 0 ? "50%" : `${50 + clamped * 2}%`;
    trim.style.background = Math.abs(clamped) > 10 ? "#d97742" : "#8bc34a";
  }
  if (pids.o2_b1s1_v != null) {
    o2History.push(Number(pids.o2_b1s1_v));
    if (o2History.length > 80) o2History.shift();
    drawSpark();
  }
  renderPills(state.dtcs);
  const link = byId("obd-link");
  if (link) {
    link.textContent = message.connected === false
      ? (message.error || "Adapter reconnecting")
      : message.replay
        ? `replay ${Number(message.position || 0).toFixed(1)}s`
        : message.scenario || message.source_mode || "live";
  }
  updateHud(pids);
}

function renderPills(codes) {
  const pills = byId("dtc-pills");
  if (!pills) return;
  // Telemetry ticks arrive at 8 Hz: only rebuild the row when a code changes.
  const key = (codes || []).join(",");
  if (pills.dataset.codes === key) return;
  pills.dataset.codes = key;
  pills.innerHTML = "";
  (codes || []).forEach((code) => {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "pill";
    pill.textContent = code;
    pill.addEventListener("click", () => focusCode(code));
    pills.append(pill);
  });
}

function focusCode(code) {
  api(`/api/dtc/${code}`).then(({ ok, data }) => {
    if (!ok || !data) return;
    lab.applyScene(data.scene_command);
    const slider = byId("explode");
    if (slider) slider.value = String(Math.round((data.scene_command.explode || 0) * 100));
    setFaultsFromScene(data.scene_command);
  });
}

function setFaultsFromScene(command) {
  const list = (command && command.highlight) || [];
  lab.setFaultHighlight(list.map((item) => ({
    mesh: item.mesh,
    level: item.role === "primary" ? "critical" : "warning",
  })));
}

// ------------------------------------------------------------------ manual ----

let manualPage = 1;
let currentManualId = null;

async function syncManual(message) {
  const dock = byId("pdf-dock");
  if (!dock) return;
  if (message.action === "close") {
    closeManual(dock);
    return;
  }
  if (!state.manuals.length) {
    dock.hidden = false;
    dock.textContent = "Upload a service manual to open a page.";
    return;
  }
  const manual = message.manual_id
    ? state.manuals.find((item) => String(item.id) === String(message.manual_id)) || state.manuals[0]
    : state.manuals[0];
  currentManualId = manual.id;
  if (message.action === "next") manualPage = currentPage() + 1;
  else if (message.action === "prev") manualPage = Math.max(1, currentPage() - 1);
  else if (message.page) manualPage = Number(message.page);
  setManualContext({ deviceId, manualId: manual.id });
  try {
    await openManual(dock, `/api/manuals/${manual.id}/file`, manualPage, message.highlight || "", {
      deviceId,
      manualId: manual.id,
    });
  } catch (error) {
    dock.hidden = false;
    dock.textContent = "The manual could not be rendered. Check that the PDF is still stored.";
  }
}

// -------------------------------------------------------------- part card ----

let activeMesh = null;

async function showPart(mesh) {
  activeMesh = mesh;
  const assembly = byId("assembly");
  const model = assembly && assembly.value === "custom" ? body.dataset.model : (assembly ? assembly.value : "");
  const { ok, data } = await api(`/api/devices/${deviceId}/parts/${encodeURIComponent(mesh)}?model_id=${encodeURIComponent(model || "")}`);
  if (!ok || !data) {
    note("That part could not be loaded.");
    return;
  }
  const hotspot = data.hotspot;
  const card = byId("part-card");
  const partBody = byId("part-body");
  const partTitle = byId("part-title");
  if (!card || !partBody || !partTitle) return;
  card.hidden = false;
  partTitle.textContent = hotspot ? hotspot.display_name : mesh.replaceAll("_", " ");
  partBody.innerHTML = "";
  const specs = data.specs || [];
  if (!specs.length) {
    const empty = document.createElement("p");
    empty.textContent = "No verified spec is bound yet.";
    partBody.append(empty);
  }
  specs.forEach((spec) => {
    const row = document.createElement("p");
    const badge = spec.verified ? "verified" : "unverified";
    row.textContent = `${spec.name}: ${spec.value} ${spec.unit || ""} (${badge}${spec.source_page ? `, page ${spec.source_page}` : ""})`;
    partBody.append(row);
  });
  const interval = document.createElement("p");
  interval.textContent = hotspot && hotspot.service_interval ? `Interval: ${hotspot.service_interval}` : "No replacement interval logged.";
  partBody.append(interval);
  if (hotspot && hotspot.part_number) {
    const pn = document.createElement("p");
    pn.textContent = `Part ${hotspot.part_number}`;
    partBody.append(pn);
  }
  const noteEntry = (data.maintenance || [])[0];
  const maintenance = document.createElement("p");
  maintenance.textContent = noteEntry ? `Last note: ${noteEntry.work_performed || noteEntry.note}` : "No maintenance note logged.";
  partBody.append(maintenance);
  card.dataset.page = hotspot && hotspot.manual_page ? String(hotspot.manual_page) : "";
  card.dataset.highlight = hotspot && hotspot.spec_query ? hotspot.spec_query : mesh.replaceAll("_", " ");
  const form = byId("hotspot-form");
  if (form) {
    form.elements.display_name.value = hotspot ? hotspot.display_name : mesh.replaceAll("_", " ");
    form.elements.subsystem.value = hotspot ? hotspot.subsystem || "" : "";
    form.elements.spec_query.value = hotspot ? hotspot.spec_query || "" : "";
    form.elements.manual_page.value = hotspot && hotspot.manual_page ? hotspot.manual_page : "";
    form.elements.part_number.value = hotspot ? hotspot.part_number || "" : "";
    form.elements.service_interval.value = hotspot ? hotspot.service_interval || "" : "";
    form.elements.dtc_codes.value = hotspot ? (hotspot.dtc_codes || []).join(", ") : "";
  }
}

// ------------------------------------------------------------------ panels ----

function switchTab(name) {
  state.tab = name;
  document.querySelectorAll("#build-tabs [data-tab]").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === name);
    button.setAttribute("aria-selected", button.dataset.tab === name ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel[data-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.panel !== name;
  });
  if (name === "maintenance") refreshMaintenance();
  if (name === "specs") refreshSpecSheet();
  if (name === "intervals") refreshIntervals();
  if (name === "diagnostic") refreshTree();
  if (name === "recordings") refreshRecordings();
}

function panel(name) {
  return document.querySelector(`.tab-panel[data-panel="${name}"]`);
}

function badge(status) {
  const map = { ok: "OK", due_soon: "DUE SOON", overdue: "OVERDUE" };
  return `<span class="badge badge-${esc(status || "ok")}">${esc(map[status] || status)}</span>`;
}

async function refreshMaintenance() {
  const host = panel("maintenance");
  if (!host) return;
  const { ok, data } = await api(`/api/devices/${deviceId}/maintenance`);
  const payload = ok && data ? data : { entries: [], totals: { count: 0, cost: 0, by_category: {} }, last_mileage: null };
  const editing = state.ledgerEditing ? payload.entries.find((entry) => entry.id === state.ledgerEditing) : null;
  host.innerHTML = `
    <div class="panel-head">
      <h2>Maintenance log</h2>
      <p class="muted">${esc(payload.totals.count)} entries · ${esc(payload.totals.cost)} spent · last mileage ${esc(payload.last_mileage ?? "--")}</p>
    </div>
    <form id="ledger-form" class="stack">
      <input name="work_performed" placeholder="Work performed (oil + filter, brake pads...)" value="${esc(editing ? editing.work_performed || editing.note : "")}" required>
      <div class="row">
        <label>Date <input name="service_date" type="date" value="${esc(editing ? editing.service_date || "" : new Date().toISOString().slice(0, 10))}"></label>
        <label>Mileage <input name="mileage" inputmode="numeric" value="${esc(editing ? editing.mileage ?? "" : "")}"></label>
        <label>Cost <input name="cost" inputmode="decimal" value="${esc(editing ? editing.cost ?? "" : "")}"></label>
      </div>
      <input name="category" placeholder="Category (engine, brake, cooling...)" value="${esc(editing ? editing.category || "" : "")}">
      <input name="parts" placeholder="Parts, comma separated" value="${esc(editing ? (editing.parts || []).join(", ") : "")}">
      <input name="notes" placeholder="Notes" value="${esc(editing ? editing.notes || "" : "")}">
      <div class="row">
        <button class="tactile olive" type="submit">${editing ? "Save changes" : "Add entry"}</button>
        ${editing ? '<button class="tactile" type="button" id="ledger-cancel">Cancel</button>' : ""}
      </div>
    </form>
    <table class="ledger-table">
      <thead><tr><th>Date</th><th>Mileage</th><th>Category</th><th>Work</th><th>Cost</th><th>Photo</th><th></th></tr></thead>
      <tbody>
        ${payload.entries.map((entry) => `
          <tr data-entry="${entry.id}">
            <td>${esc(entry.service_date || "")}</td>
            <td>${esc(entry.mileage ?? "")}</td>
            <td>${esc(entry.category || "")}</td>
            <td>${esc(entry.work_performed || entry.note || "")}${(entry.parts || []).length ? `<br><small>${esc((entry.parts || []).join(", "))}</small>` : ""}</td>
            <td>${entry.cost == null ? "" : esc(entry.cost)}</td>
            <td>${entry.photo_path ? `<a href="/api/devices/${deviceId}/photos/${encodeURIComponent(String(entry.photo_path).split("/").pop())}" target="_blank" rel="noopener">view</a>` : ""}</td>
            <td class="row">
              <button class="tactile" type="button" data-action="edit" data-id="${entry.id}">Edit</button>
              <button class="tactile" type="button" data-action="photo" data-id="${entry.id}">Photo</button>
              <button class="tactile" type="button" data-action="delete" data-id="${entry.id}">Delete</button>
            </td>
          </tr>`).join("") || '<tr><td colspan="7" class="muted">No work logged yet.</td></tr>'}
      </tbody>
    </table>
  `;
  const form = byId("ledger-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = {
      work_performed: form.elements.work_performed.value.trim(),
      service_date: form.elements.service_date.value || null,
      mileage: form.elements.mileage.value ? Number(form.elements.mileage.value) : null,
      cost: form.elements.cost.value ? Number(form.elements.cost.value) : null,
      category: form.elements.category.value.trim(),
      parts: form.elements.parts.value.split(",").map((item) => item.trim()).filter(Boolean),
      notes: form.elements.notes.value.trim(),
    };
    if (state.ledgerEditing) {
      await api(`/api/maintenance/${state.ledgerEditing}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.ledgerEditing = null;
    } else {
      await postJson(`/api/devices/${deviceId}/maintenance/entries`, payload);
    }
    refreshMaintenance();
  });
  const cancel = byId("ledger-cancel");
  if (cancel) cancel.addEventListener("click", () => {
    state.ledgerEditing = null;
    refreshMaintenance();
  });
  host.querySelectorAll("[data-action]").forEach((button) => {
    button.addEventListener("click", async () => {
      const id = Number(button.dataset.id);
      const action = button.dataset.action;
      if (action === "delete") {
        await api(`/api/maintenance/${id}`, { method: "DELETE" });
        refreshMaintenance();
      } else if (action === "edit") {
        state.ledgerEditing = id;
        refreshMaintenance();
      } else if (action === "photo") {
        state.pendingPhotoEntry = id;
        const input = byId("photo-capture");
        if (input) input.click();
      }
    });
  });
}

async function refreshSpecSheet() {
  const host = panel("specs");
  if (!host) return;
  const { ok, data } = await api(`/api/devices/${deviceId}/spec-sheet`);
  const specs = ok && data ? data.specs || [] : [];
  host.innerHTML = `
    <div class="panel-head">
      <h2>Quick specs</h2>
      <input id="spec-filter" placeholder="Filter torque, capacity, part..." autocomplete="off">
    </div>
    <div class="row" id="spec-categories">
      ${["all", "torque", "fluid", "capacity", "fuse", "schedule", "other"].map((category) => `
        <button class="tactile${category === "all" ? " active" : ""}" type="button" data-category="${category}">${category}</button>
      `).join("")}
    </div>
    <table class="ledger-table" id="spec-table">
      <thead><tr><th>Spec</th><th>Value</th><th>Page</th><th>3D</th></tr></thead>
      <tbody>
        ${specs.map((spec) => `
          <tr data-category="${esc(spec.category)}" data-key="${esc((spec.spec_key || "").toLowerCase())}">
            <td>${esc(spec.spec_key)}</td>
            <td>${esc(spec.spec_value)} ${esc(spec.unit || "")}</td>
            <td>${spec.manual_page ? `<button class="tactile" type="button" data-page="${esc(spec.manual_page)}" data-manual="${esc(spec.manual_id ?? "")}">p${esc(spec.manual_page)}</button>` : "--"}</td>
            <td>${spec.part_3d_id ? `<button class="tactile" type="button" data-part="${esc(spec.part_3d_id)}">${esc(spec.part_3d_id)}</button>` : "--"}</td>
          </tr>`).join("") || '<tr><td colspan="4" class="muted">No specs extracted yet. Upload a manual or reindex it.</td></tr>'}
      </tbody>
    </table>
  `;
  let category = "all";
  const apply = () => {
    const needle = (byId("spec-filter") ? byId("spec-filter").value : "").toLowerCase();
    host.querySelectorAll("#spec-table tbody tr[data-category]").forEach((row) => {
      const matchesCategory = category === "all" || row.dataset.category === category;
      const matchesText = !needle || row.dataset.key.includes(needle) || row.textContent.toLowerCase().includes(needle);
      row.hidden = !(matchesCategory && matchesText);
    });
  };
  const filter = byId("spec-filter");
  if (filter) filter.addEventListener("input", apply);
  host.querySelectorAll("[data-category]").forEach((button) => {
    if (!button.classList.contains("tactile")) return;
    button.addEventListener("click", () => {
      category = button.dataset.category;
      host.querySelectorAll("#spec-categories [data-category]").forEach((item) => item.classList.toggle("active", item === button));
      apply();
    });
  });
  host.querySelectorAll("[data-page]").forEach((button) => {
    button.addEventListener("click", () => {
      syncManual({ action: "open", page: Number(button.dataset.page), highlight: "", manual_id: button.dataset.manual || null });
    });
  });
  host.querySelectorAll("[data-part]").forEach((button) => {
    button.addEventListener("click", () => {
      lab.focusPart(button.dataset.part);
      const slider = byId("explode");
      if (slider && Number(slider.value) < 35) {
        slider.value = "45";
        lab.setExplode(0.45);
      }
    });
  });
}

async function refreshIntervals() {
  const host = panel("intervals");
  if (!host) return;
  const { ok, data } = await api(`/api/devices/${deviceId}/intervals`);
  const intervals = ok && data ? data.intervals || [] : [];
  host.innerHTML = `
    <div class="panel-head">
      <h2>Service intervals</h2>
      <p class="muted">Due soon is within 500 miles or 30 days.</p>
    </div>
    <table class="ledger-table">
      <thead><tr><th>Task</th><th>Status</th><th>Remaining</th><th>Due</th><th></th></tr></thead>
      <tbody>
        ${intervals.map((row) => `
          <tr>
            <td>${esc(row.task_name)}</td>
            <td>${badge(row.status)}</td>
            <td>${row.remaining_miles == null ? "--" : `${row.remaining_miles} mi`} / ${row.remaining_days == null ? "--" : `${row.remaining_days} d`}</td>
            <td>${row.due_mileage == null ? "" : `${row.due_mileage} mi`} ${row.due_date ? esc(row.due_date) : ""}</td>
            <td class="row">
              ${row.manual_page ? `<button class="tactile" type="button" data-page="${row.manual_page}">page</button>` : ""}
              ${row.part_3d_id ? `<button class="tactile" type="button" data-part="${esc(row.part_3d_id)}">3D</button>` : ""}
              <button class="tactile" type="button" data-remove="${row.id}">Done</button>
            </td>
          </tr>`).join("") || '<tr><td colspan="5" class="muted">No intervals stored yet.</td></tr>'}
      </tbody>
    </table>
    <form id="interval-form" class="stack">
      <div class="row">
        <input name="task_name" placeholder="Task (oil change, timing belt...)" required>
        <input name="interval_miles" placeholder="Interval miles" inputmode="numeric">
        <input name="interval_days" placeholder="Interval days" inputmode="numeric">
      </div>
      <div class="row">
        <input name="last_mileage" placeholder="Last mileage" inputmode="numeric">
        <input name="last_date" placeholder="Last date (YYYY-MM-DD)">
        <input name="manual_page" placeholder="Manual page" inputmode="numeric">
        <button class="tactile olive" type="submit">Add interval</button>
      </div>
    </form>
  `;
  host.querySelectorAll("[data-page]").forEach((button) => {
    button.addEventListener("click", () => syncManual({ action: "open", page: Number(button.dataset.page) }));
  });
  host.querySelectorAll("[data-part]").forEach((button) => {
    button.addEventListener("click", () => lab.focusPart(button.dataset.part));
  });
  host.querySelectorAll("[data-remove]").forEach((button) => {
    button.addEventListener("click", async () => {
      await api(`/api/intervals/${button.dataset.remove}`, { method: "DELETE" });
      refreshIntervals();
    });
  });
  const form = byId("interval-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    await postJson(`/api/devices/${deviceId}/intervals`, {
      task_name: form.elements.task_name.value.trim(),
      interval_miles: form.elements.interval_miles.value ? Number(form.elements.interval_miles.value) : null,
      interval_days: form.elements.interval_days.value ? Number(form.elements.interval_days.value) : null,
      last_mileage: form.elements.last_mileage.value ? Number(form.elements.last_mileage.value) : null,
      last_date: form.elements.last_date.value.trim() || null,
      manual_page: form.elements.manual_page.value ? Number(form.elements.manual_page.value) : null,
    });
    refreshIntervals();
  });
}

function renderTree(tree) {
  const host = panel("diagnostic");
  if (!host) return;
  const codes = state.dtcs && state.dtcs.length ? state.dtcs : [];
  if (!tree || !tree.step) {
    host.innerHTML = `
      <div class="panel-head">
        <h2>Guided diagnostic</h2>
        <p class="muted">Pick an active code, or start a tree by hand.</p>
      </div>
      <div class="row">
        ${codes.map((code) => `<button class="tactile copper" type="button" data-start="${esc(code)}">${esc(code)}</button>`).join("") || '<span class="muted">No active codes.</span>'}
      </div>
      <form id="tree-form" class="row">
        <input name="code" placeholder="P0171" autocomplete="off">
        <button class="tactile olive" type="submit">Start tree</button>
      </form>
      ${tree && tree.status === "complete" ? '<p class="badge badge-ok">Tree complete</p>' : ""}
    `;
    const form = byId("tree-form");
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      startTree(form.elements.code.value.trim().toUpperCase());
    });
    host.querySelectorAll("[data-start]").forEach((button) => {
      button.addEventListener("click", () => startTree(button.dataset.start));
    });
    return;
  }
  const step = tree.step;
  const evaluated = tree.evaluated || {};
  let check = "No live PID check on this step.";
  if (evaluated && evaluated.pid) {
    check = evaluated.met === null || evaluated.met === undefined
      ? `Expected ${evaluated.pid} ${evaluated.op} ${evaluated.threshold} — no live value yet.`
      : `${evaluated.pid} = ${num(evaluated.value, 2)} (expected ${evaluated.op} ${evaluated.threshold}) — ${evaluated.met ? "met" : "not met"}.`;
  }
  host.innerHTML = `
    <div class="panel-head">
      <h2>${esc(tree.code)} · ${esc(tree.title || "")}</h2>
      <p class="muted">Step ${(tree.index ?? 0) + 1} of ${tree.total ?? "?"} · ${esc(tree.status || "active")}</p>
    </div>
    <article class="diag-step">
      <h3>${esc(step.title || "")}</h3>
      <p>${esc(step.instruction || "")}</p>
      <p class="muted">${esc(check)}</p>
      ${step.torque_spec ? `<p>Torque: <strong>${esc(step.torque_spec)}</strong></p>` : ""}
      <div class="row diag-actions">
        <button class="tactile olive" type="button" data-action="pass">Mark passed</button>
        <button class="tactile" type="button" data-action="fail">Mark failed</button>
        <button class="tactile" type="button" data-action="prev">Previous</button>
        <button class="tactile" type="button" data-action="next">Next</button>
        <button class="tactile" type="button" data-action="restart">Restart</button>
        <button class="tactile" type="button" data-action="stop">Stop</button>
      </div>
      <div class="row">
        ${step.manual_page ? `<button class="tactile" type="button" data-page="${step.manual_page}">Manual p${step.manual_page}</button>` : ""}
        ${step.part_3d_id ? `<button class="tactile" type="button" data-part="${esc(step.part_3d_id)}">3D ${esc(step.part_3d_id)}</button>` : ""}
      </div>
    </article>
    ${(tree.history || []).length ? `<p class="muted">History: ${tree.history.map((item) => `${esc(item.step_id)} ${esc(item.action)}`).join(" · ")}</p>` : ""}
  `;
  host.querySelectorAll("[data-action]").forEach((button) => {
    button.addEventListener("click", () => treeAction(button.dataset.action));
  });
  host.querySelectorAll("[data-page]").forEach((button) => {
    button.addEventListener("click", () => syncManual({ action: "open", page: Number(button.dataset.page) }));
  });
  host.querySelectorAll("[data-part]").forEach((button) => {
    button.addEventListener("click", () => lab.focusPart(button.dataset.part));
  });
}

async function refreshTree() {
  const { ok, data } = await api(`/api/devices/${deviceId}/diagnostic/tree`);
  state.tree = ok && data && data.step ? data : ok && data && data.status ? data : null;
  renderTree(state.tree);
}

async function startTree(code) {
  if (!code) return;
  const { ok, data } = await postJson(`/api/devices/${deviceId}/diagnostic/tree`, { code });
  if (!ok) {
    note(`No guided tree for ${code}.`);
    return;
  }
  state.tree = data;
  renderTree(data);
}

async function treeAction(action) {
  if (action === "stop") {
    await api(`/api/devices/${deviceId}/diagnostic/tree`, { method: "DELETE" });
    state.tree = null;
    renderTree(null);
    return;
  }
  const { ok, data } = await postJson(`/api/devices/${deviceId}/diagnostic/tree/advance`, { action });
  if (!ok) {
    note("That diagnostic step could not move.");
    return;
  }
  state.tree = data;
  renderTree(data);
}

async function refreshRecordings() {
  const host = panel("recordings");
  if (!host) return;
  const { ok, data } = await api(`/api/devices/${deviceId}/telemetry/recordings`);
  const recordings = ok && data ? data.recordings || [] : [];
  const replay = state.replay || {};
  host.innerHTML = `
    <div class="panel-head">
      <h2>Recordings</h2>
      <p class="muted">${state.recording.recording ? `Recording ${state.recording.samples} samples` : "Idle"}</p>
    </div>
    <div class="row">
      <button class="tactile copper" type="button" id="record-toggle">${state.recording.recording ? "Stop recording" : "Start recording"}</button>
      <label>Replay speed
        <select id="replay-speed">
          <option value="0.5">0.5x</option>
          <option value="1" selected>1x</option>
          <option value="2">2x</option>
          <option value="5">5x</option>
          <option value="20">20x</option>
        </select>
      </label>
    </div>
    <table class="ledger-table">
      <thead><tr><th>Session</th><th>Started</th><th>Samples</th><th>Span</th><th></th></tr></thead>
      <tbody>
        ${recordings.map((row) => `
          <tr>
            <td>${esc(row.id)}</td>
            <td>${esc(row.started_at || "")}</td>
            <td>${esc(row.sample_count)}</td>
            <td>${row.duration_s == null ? "--" : `${row.duration_s}s`}</td>
            <td><button class="tactile" type="button" data-replay="${row.id}">Replay</button></td>
          </tr>`).join("") || '<tr><td colspan="5" class="muted">No recordings yet.</td></tr>'}
      </tbody>
    </table>
    <div class="row replay-controls">
      <button class="tactile" type="button" data-replay-action="pause">Pause</button>
      <button class="tactile" type="button" data-replay-action="resume">Resume</button>
      <button class="tactile" type="button" data-replay-action="stop">Stop</button>
      <input id="replay-seek" placeholder="Seek seconds" inputmode="decimal">
      <button class="tactile" type="button" data-replay-action="seek">Seek</button>
      <span class="muted">${replay.active ? `playing x${esc(replay.speed)} at ${esc(replay.position)}s` : "no replay running"}</span>
    </div>
  `;
  const toggle = byId("record-toggle");
  if (toggle) toggle.addEventListener("click", toggleRecording);
  host.querySelectorAll("[data-replay]").forEach((button) => {
    button.addEventListener("click", () => {
      const speed = Number((byId("replay-speed") || {}).value || 1);
      startReplay(Number(button.dataset.replay), speed);
    });
  });
  host.querySelectorAll("[data-replay-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const action = button.dataset.replayAction;
      const position = action === "seek" ? Number((byId("replay-seek") || {}).value || 0) : null;
      replayControl(action, position);
    });
  });
}

async function toggleRecording() {
  const path = state.recording.recording
    ? `/api/devices/${deviceId}/telemetry/record/stop`
    : `/api/devices/${deviceId}/telemetry/record/start`;
  const { ok, data } = await api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notes: "" }),
  });
  if (ok && data) state.recording = data;
  chime(ok ? "executing" : "error");
  if (state.tab === "recordings") refreshRecordings();
}

async function startReplay(sessionId, speed) {
  const { ok, data } = await postJson(`/api/devices/${deviceId}/telemetry/replay`, {
    session_id: sessionId,
    speed_multiplier: speed,
  });
  if (ok && data) {
    state.replay = data;
    note(`Replaying session ${sessionId} at ${speed}x.`);
  } else {
    note("That recording could not be replayed.");
  }
  if (state.tab === "recordings") refreshRecordings();
}

async function replayControl(action, position) {
  const { ok, data } = await postJson(`/api/devices/${deviceId}/telemetry/replay/control`, { action, position });
  if (ok) state.replay = data && data.session_id ? data : null;
  refreshRecordings();
}

function rememberDiagnosis(payload) {
  const diagnosis = byId("diagnosis");
  if (!diagnosis || !payload) return;
  if (diagnosis.dataset.last === String(payload.snapshot_id)) return;
  diagnosis.dataset.last = String(payload.snapshot_id);
  const card = document.createElement("article");
  card.className = "diagnosis-card";
  const title = document.createElement("h3");
  title.textContent = payload.summary || "Diagnosis";
  card.append(title);
  (payload.root_causes || []).forEach((cause) => {
    const row = document.createElement("p");
    row.textContent = `${cause.rank}. ${cause.title} — ${Math.round(cause.confidence * 100)}%`;
    card.append(row);
    (cause.verification_tests || []).forEach((test) => {
      const step = document.createElement("p");
      step.className = "step";
      step.textContent = test;
      card.append(step);
    });
  });
  diagnosis.prepend(card);
}

// ------------------------------------------------------------------ socket ----

function setVoice(next) {
  state.voice = next || "idle";
  const node = byId("voice-state");
  if (node) {
    node.textContent = state.voice;
    node.dataset.state = state.voice;
  }
  if (state.voice === "listening") chime("listening");
  if (state.voice === "thinking") chime("executing");
  updateHud(state.pids);
}

function handleGarageState(message) {
  if (message.active_vehicle && message.active_vehicle.name) {
    document.title = `${message.active_vehicle.name} — Telemetry and Interface Module (T.I.M.)`;
  }
  if (Array.isArray(message.active_dtcs)) {
    state.dtcs = message.active_dtcs;
    renderPills(state.dtcs);
    lab.setTelemetry(state.pids, state.dtcs);
  }
  if (message.live_pids) {
    state.pids = { ...state.pids, ...message.live_pids };
    applyTick({ pids: state.pids, dtcs: state.dtcs });
  }
  if (message.voice_state) setVoice(message.voice_state);
  if (message.recording) state.recording = { ...state.recording, ...message.recording };
  if (message.source_mode) state.sourceMode = message.source_mode;
  if (message.diagnostic_step && message.diagnostic_step.step) {
    state.tree = message.diagnostic_step;
    if (state.tab === "diagnostic") renderTree(state.diagnostic_step);
  }
}

function appendAssistant(text) {
  const transcript = byId("transcript");
  if (!transcript) return;
  let stream = transcript.querySelector(".assistant-stream");
  if (!stream) {
    stream = document.createElement("span");
    stream.className = "assistant-stream";
    transcript.textContent = "";
    transcript.append(stream);
  }
  state.assistant += text || "";
  stream.textContent = state.assistant;
}

function handleSocket(message) {
  if (!message) return;
  switch (message.type) {
    case "garage_state":
      handleGarageState(message);
      break;
    case "telemetry_tick":
      applyTick(message);
      break;
    case "dtc_alert":
      state.dtcs = message.dtcs || [];
      applyTick({ pids: message.pids || state.pids, dtcs: state.dtcs, connected: true });
      break;
    case "scene_command":
      lab.applyScene(message);
      setFaultsFromScene(message);
      if (typeof message.explode === "number") {
        const slider = byId("explode");
        if (slider) slider.value = String(Math.round(message.explode * 100));
      }
      break;
    case "lab3d.command":
      lab.command(message);
      break;
    case "ai_diagnosis":
      if (message.diagnosis) {
        rememberDiagnosis(message.diagnosis);
        if (message.diagnosis.scene_command) {
          lab.applyScene(message.diagnosis.scene_command);
          setFaultsFromScene(message.diagnosis.scene_command);
        }
      }
      break;
    case "manual_sync":
      syncManual(message);
      break;
    case "voice_state":
      setVoice(message.state);
      if (message.hud) updateHud(state.pids);
      break;
    case "voice.caption": {
      const captions = byId("hud-captions");
      if (captions) captions.textContent = message.text || "";
      if (message.final) note(message.text || "");
      break;
    }
    case "recording_state":
      state.recording = { recording: Boolean(message.recording), session_id: message.session_id, samples: message.samples || 0 };
      updateHud(state.pids);
      if (state.tab === "recordings") refreshRecordings();
      break;
    case "diagnostic_step":
      state.tree = { ...message, step: message.step };
      if (state.tab === "diagnostic") renderTree(state.tree);
      break;
    case "diagnostic_tree_end":
      state.tree = null;
      if (state.tab === "diagnostic") refreshTree();
      break;
    case "assistant_delta":
      appendAssistant(message.text || "");
      break;
    case "assistant_message":
      state.assistant = message.text || state.assistant;
      note(state.assistant);
      break;
    case "pong":
      break;
    default:
      break;
  }
}

function scheduleReconnect() {
  if (!deviceId || state.reconnectTimer) return;
  const base = Math.max(800, Math.min(15000, state.reconnectDelay));
  // Jitter stops a shop full of tablets reconnecting in lockstep after a
  // server restart.
  const wait = base + Math.round(base * 0.25 * Math.random());
  state.reconnectDelay = Math.min(15000, base * 1.6);
  state.reconnectTimer = setTimeout(() => {
    state.reconnectTimer = null;
    connectSocket();
  }, wait);
}

function connectSocket() {
  if (!deviceId) return;
  // Never open a second socket: CONNECTING and OPEN both count as live.
  if (state.socket && state.socket.readyState <= WebSocket.OPEN) return;
  if (state.reconnectTimer) {
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  let socket;
  try {
    socket = new WebSocket(`${protocol}://${location.host}/ws/garage/${deviceId}`);
  } catch (error) {
    scheduleReconnect();
    return;
  }
  state.socket = socket;
  socket.addEventListener("open", () => {
    state.reconnectDelay = 800;
    state.connected = true;
    try {
      socket.send(JSON.stringify({ type: "ping" }));
    } catch (error) {
      /* the close handler reconnects */
    }
    if (state.heartbeat) clearInterval(state.heartbeat);
    state.heartbeat = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) {
        try {
          socket.send(JSON.stringify({ type: "ping" }));
        } catch (error) {
          /* the close handler reconnects */
        }
      }
    }, 20000);
  });
  socket.addEventListener("message", (event) => {
    let payload = null;
    try {
      payload = JSON.parse(event.data);
    } catch (error) {
      payload = null;
    }
    handleSocket(payload);
  });
  socket.addEventListener("close", () => {
    state.connected = false;
    if (state.heartbeat) {
      clearInterval(state.heartbeat);
      state.heartbeat = null;
    }
    if (state.socket === socket) state.socket = null;
    scheduleReconnect();
  });
  socket.addEventListener("error", () => {
    try {
      socket.close();
    } catch (error) {
      /* the close handler schedules the retry */
    }
  });
}

window.addEventListener("pagehide", () => {
  if (state.reconnectTimer) clearTimeout(state.reconnectTimer);
  state.reconnectTimer = null;
  if (state.heartbeat) clearInterval(state.heartbeat);
  state.heartbeat = null;
  const socket = state.socket;
  state.socket = null;
  if (socket) {
    try {
      socket.close();
    } catch (error) {
      /* nothing left to close */
    }
  }
});

window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  state.reconnectDelay = 800;
  connectSocket();
});

// -------------------------------------------------------------- interactions ----

let analyser = null;
let waveData = null;
let pttStream = null;
let recorder = null;
let recordChunks = [];
let pttDown = false;

async function beginPtt() {
  if (pttDown) return;
  pttDown = true;
  setVoice("listening");
  let stream = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    pttDown = false;
    setVoice("idle");
    note("Microphone permission was denied. Type the command instead.");
    return;
  }
  if (!pttDown) {
    // The key went up while the permission prompt or the mic was opening.
    stream.getTracks().forEach((track) => track.stop());
    return;
  }
  pttStream = stream;
  try {
    const ctx = ensureAudio();
    if (ctx) {
      const source = ctx.createMediaStreamSource(pttStream);
      analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      source.connect(analyser);
    }
  } catch (error) {
    analyser = null;
  }
  recordChunks = [];
  try {
    recorder = new MediaRecorder(pttStream);
  } catch (error) {
    recorder = null;
  }
  if (!recorder) {
    pttDown = false;
    pttStream.getTracks().forEach((track) => track.stop());
    pttStream = null;
    setVoice("idle");
    note("This browser cannot record audio. Type the command instead.");
    return;
  }
  recorder.addEventListener("dataavailable", (event) => {
    if (event.data && event.data.size) recordChunks.push(event.data);
  });
  recorder.addEventListener("stop", async () => {
    setVoice("transcribing");
    const blob = new Blob(recordChunks, { type: recorder.mimeType || "audio/webm" });
    const form = new FormData();
    form.append("file", blob, "utterance.webm");
    if (pttStream) {
      pttStream.getTracks().forEach((track) => track.stop());
      pttStream = null;
    }
    analyser = null;
    const { ok, data } = await api(`/api/devices/${deviceId}/voice/transcribe`, { method: "POST", body: form });
    if (!ok || !data) {
      note("The command could not be sent.");
      setVoice("idle");
      return;
    }
    if (data.transcript) note(data.transcript);
    else note(data.detail || "No transcript. Type the command.");
    if (data.command && data.command.audio_url) {
      const player = new Audio(data.command.audio_url);
      player.addEventListener("ended", () => setVoice("idle"));
      player.play().catch(() => setVoice("idle"));
    } else if (!data.command) {
      setVoice("idle");
    }
  });
  recorder.start();
}

function endPtt() {
  if (!pttDown) return;
  pttDown = false;
  if (recorder && recorder.state === "recording") recorder.stop();
  else if (pttStream) {
    // No recorder is running yet: release the mic so the lamp goes out.
    pttStream.getTracks().forEach((track) => track.stop());
    pttStream = null;
    analyser = null;
  }
}

async function sendCommand(text) {
  state.assistant = "";
  note(text);
  setVoice("thinking");
  if (text.startsWith("?")) {
    const { ok, data } = await postJson(`/api/devices/${deviceId}/ask-tools`, { question: text.replace(/^\?+/, "").trim() });
    if (ok && data) {
      note(data.text || (data.degraded ? "No local model answered. The tools and manual search still work." : "Done."));
      if (Array.isArray(data.tool_calls) && data.tool_calls.length) note(`${data.text || ""}\n(tools: ${data.tool_calls.join(", ")})`.trim());
    } else {
      note("The local model did not answer.");
    }
    setVoice("idle");
    return;
  }
  const { ok, data } = await api(`/api/devices/${deviceId}/voice/command`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, play_local: false }),
  });
  if (!ok || !data) {
    note("The command could not be sent.");
    setVoice("idle");
    return;
  }
  note(data.response_text || data.transcript || text);
  if (data.audio_url) {
    const player = new Audio(data.audio_url);
    player.addEventListener("ended", () => setVoice("idle"));
    player.play().catch(() => setVoice("idle"));
  } else {
    setVoice("idle");
  }
}

async function startTelemetry(scenario) {
  const { ok, data } = await postJson(`/api/devices/${deviceId}/telemetry/start`, { mode: "simulator", scenario });
  if (ok && data) {
    state.sourceMode = "simulator";
    note(`Simulator running: ${scenario}.`);
  }
}

async function refreshMeta() {
  const { ok, data } = await api(`/api/devices/${deviceId}`);
  if (!ok || !data) return;
  state.manuals = data.manuals || [];
  state.hotspots = data.hotspots || [];
  const list = byId("manual-list");
  if (list) {
    list.innerHTML = "";
    state.manuals.forEach((manual) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = `/viewer/${deviceId}?manual=${manual.id}&page=1`;
      link.textContent = `${manual.filename} (${manual.page_count} pages)`;
      item.append(link);
      list.append(item);
    });
  }
  const specList = byId("spec-list");
  if (specList) {
    specList.innerHTML = "";
    (data.specs || []).forEach((spec) => {
      const item = document.createElement("li");
      item.textContent = `${spec.name}: ${spec.value} ${spec.unit || ""} ${spec.verified ? "verified" : "unverified"}`;
      if (!spec.verified) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "tactile";
        button.textContent = "Verify";
        button.addEventListener("click", async () => {
          await api(`/api/specs/${spec.id}/verify`, { method: "POST" });
          refreshMeta();
        });
        item.append(button);
      }
      specList.append(item);
    });
  }
  if (data.telemetry && data.telemetry.running) {
    applyTick(data.telemetry.latest || { pids: {}, dtcs: [] });
  }
}

// ----------------------------------------------------------- 3D model lab ----

function setDropHint(show) {
  const hint = byId("lab-drop-hint");
  if (hint) hint.hidden = !show;
}

function setXrayPressed(on) {
  const xray = byId("lab-xray");
  if (!xray) return;
  xray.setAttribute("aria-pressed", on ? "true" : "false");
  xray.classList.toggle("active", on);
}

function ensureCustomOption(label) {
  const assembly = byId("assembly");
  if (!assembly) return null;
  let option = assembly.querySelector('option[value="custom"]');
  if (!option) {
    option = document.createElement("option");
    option.value = "custom";
    assembly.append(option);
  }
  option.textContent = label ? `Uploaded: ${label}` : "Uploaded assembly";
  assembly.value = "custom";
  return assembly;
}

function dropCustomOption() {
  const assembly = byId("assembly");
  const option = assembly ? assembly.querySelector('option[value="custom"]') : null;
  if (option) option.remove();
  body.dataset.custom = "";
  body.dataset.model = "inline4_engine";
  if (assembly) assembly.value = "inline4_engine";
  return assembly;
}

function setModelControls(stored) {
  const revert = byId("lab-revert");
  if (revert) revert.hidden = !stored;
}

async function mountVehicleModel(url, filename) {
  ensureCustomOption(filename);
  setModelControls(true);
  try {
    await lab.loadCustom(url);
    return true;
  } catch (error) {
    note("The uploaded assembly could not be loaded.");
    return false;
  }
}

async function uploadVehicleModel(file) {
  if (!file) return false;
  if (!/\.(glb|gltf)$/i.test(file.name || "")) {
    note("Choose a .glb or .gltf assembly.");
    return false;
  }
  const form = new FormData();
  form.append("file", file, file.name);
  const { ok, status, data } = await api(`/api/vehicles/${deviceId}/model3d`, { method: "POST", body: form });
  if (!ok || !data) {
    note(status === 413 ? "That assembly is larger than the upload limit." : "The 3D model was rejected.");
    return false;
  }
  body.dataset.custom = data.filename || "";
  body.dataset.model = "custom";
  const loaded = await mountVehicleModel(data.url || `/api/vehicles/${deviceId}/model3d`, data.filename);
  if (loaded) note(`Uploaded ${data.filename || "the assembly"}.`);
  return loaded;
}

async function revertVehicleModel() {
  const { ok } = await api(`/api/vehicles/${deviceId}/model3d`, { method: "DELETE" });
  if (!ok) {
    note("The built-in assembly could not be restored.");
    return;
  }
  dropCustomOption();
  lab.setAssembly("inline4_engine");
  setModelControls(false);
  setXrayPressed(false);
  note("Back to the built-in assembly.");
}

async function loadStoredVehicleModel() {
  const { ok, data } = await api(`/api/devices/${deviceId}`);
  const model = ok && data ? data.model3d : null;
  if (!model || !model.stored) return false;
  const name = (model.meta && model.meta.filename) || body.dataset.custom || "";
  body.dataset.custom = name;
  body.dataset.model = "custom";
  await mountVehicleModel(model.url || `/api/vehicles/${deviceId}/model3d`, name);
  return true;
}

function bindControls() {
  const explode = byId("explode");
  const explodeReadout = byId("explode-readout");
  const syncExplode = () => {
    if (explode && explodeReadout) explodeReadout.textContent = `${Math.round(Number(explode.value) || 0)}%`;
  };
  if (explode) {
    explode.addEventListener("input", () => {
      lab.setExplode(Number(explode.value) / 100);
      syncExplode();
    });
    syncExplode();
  }
  document.querySelectorAll("[data-view]").forEach((button) => {
    button.addEventListener("click", () => {
      const mode = button.dataset.view;
      lab.setView(mode);
      setXrayPressed(mode === "xray");
    });
  });
  const xray = byId("lab-xray");
  if (xray) {
    xray.addEventListener("click", () => {
      const on = xray.getAttribute("aria-pressed") !== "true";
      lab.setView(on ? "xray" : "solid");
      setXrayPressed(on);
    });
  }
  const lighting = byId("lab-lighting");
  if (lighting && typeof lab.setLighting === "function") {
    lab.setLighting(lighting.value || "shop");
    lighting.addEventListener("change", () => lab.setLighting(lighting.value || "shop"));
  }
  const resetLab = byId("lab-reset");
  if (resetLab) {
    resetLab.addEventListener("click", () => {
      lab.resetView();
      if (explode) explode.value = "0";
      syncExplode();
      setXrayPressed(false);
      if (lighting && typeof lab.setLighting === "function") {
        lighting.value = "shop";
        lab.setLighting("shop");
      }
    });
  }
  const pickModel = byId("lab-model-file");
  const uploadModel = byId("lab-upload");
  if (pickModel && uploadModel) {
    uploadModel.addEventListener("click", () => pickModel.click());
    pickModel.addEventListener("change", () => {
      const file = pickModel.files && pickModel.files[0];
      pickModel.value = "";
      if (file) uploadVehicleModel(file);
    });
  }
  const revertModel = byId("lab-revert");
  if (revertModel) revertModel.addEventListener("click", () => revertVehicleModel());
  const torque = byId("torque-btn");
  if (torque) {
    torque.addEventListener("click", () => {
      const on = torque.dataset.on !== "1";
      torque.dataset.on = on ? "1" : "0";
      lab.showTorque(on);
      const slider = byId("explode");
      if (on && slider && Number(slider.value) < 35) {
        slider.value = "45";
        lab.setExplode(0.45);
      }
    });
  }
  const assembly = byId("assembly");
  if (assembly) {
    assembly.addEventListener("change", () => {
      if (assembly.value === "custom" && body.dataset.custom) {
        lab.loadCustom(`/api/devices/${deviceId}/models3d/${encodeURIComponent(body.dataset.custom)}`).catch(() => {
          note("The uploaded assembly could not be loaded.");
        });
        return;
      }
      lab.setAssembly(assembly.value);
      setManualContext({ deviceId });
    });
  }
  const hudToggle = byId("hud-toggle");
  if (hudToggle) hudToggle.addEventListener("click", () => setHud(!state.hudOpen));
  const hudExit = byId("hud-exit");
  if (hudExit) hudExit.addEventListener("click", () => setHud(false));

  const snapshot = byId("snapshot-btn");
  if (snapshot) {
    snapshot.addEventListener("click", async () => {
      const { ok, data } = await api(`/api/devices/${deviceId}/telemetry/snapshot`, { method: "POST" });
      if (!ok || !data) {
        note("The snapshot could not be taken.");
        return;
      }
      rememberDiagnosis(data);
      if (data.scene_command) {
        lab.applyScene(data.scene_command);
        setFaultsFromScene(data.scene_command);
      }
    });
  }
  const clear = byId("clear-btn");
  if (clear) {
    clear.addEventListener("click", async () => {
      await api(`/api/devices/${deviceId}/telemetry/clear`, { method: "POST" });
    });
  }
  const scenarioSelect = byId("scenario-select");
  if (scenarioSelect) {
    scenarioSelect.addEventListener("change", async (event) => {
      const scenario = event.target.value;
      const { ok, data } = await api(`/api/devices/${deviceId}/telemetry/state`);
      if (!ok) return;
      if (!data || !data.running) {
        await startTelemetry(scenario);
        return;
      }
      await postJson(`/api/devices/${deviceId}/telemetry/scenario`, { scenario });
    });
  }
  const simStart = byId("sim-start");
  if (simStart) {
    simStart.addEventListener("click", () => {
      const select = byId("scenario-select");
      startTelemetry(select ? select.value : "normal");
    });
  }
  const commandForm = byId("command-form");
  if (commandForm) {
    commandForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const input = byId("command-text");
      if (!input || !input.value.trim()) return;
      sendCommand(input.value.trim());
      input.value = "";
    });
  }
  const ptt = byId("ptt");
  if (ptt) {
    ptt.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      beginPtt();
    });
    ptt.addEventListener("pointerup", endPtt);
    ptt.addEventListener("pointerleave", endPtt);
  }
  const partClose = byId("part-close");
  if (partClose) {
    partClose.addEventListener("click", () => {
      const card = byId("part-card");
      if (card) card.hidden = true;
    });
  }
  const openManualButton = byId("open-manual");
  if (openManualButton) {
    openManualButton.addEventListener("click", () => {
      const card = byId("part-card");
      syncManual({
        action: "open",
        page: Number((card && card.dataset.page) || 1),
        highlight: (card && card.dataset.highlight) || "",
        manual_id: currentManualId,
      });
    });
  }
  const editHotspot = byId("edit-hotspot");
  if (editHotspot) {
    editHotspot.addEventListener("click", () => {
      const form = byId("hotspot-form");
      if (form) form.hidden = !form.hidden;
    });
  }
  const hotspotForm = byId("hotspot-form");
  if (hotspotForm) {
    hotspotForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const model = assembly && assembly.value === "custom" ? body.dataset.model : (assembly ? assembly.value : "");
      await api(`/api/devices/${deviceId}/parts/${encodeURIComponent(activeMesh)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model_id: model,
          display_name: hotspotForm.elements.display_name.value,
          subsystem: hotspotForm.elements.subsystem.value,
          spec_query: hotspotForm.elements.spec_query.value,
          manual_page: hotspotForm.elements.manual_page.value ? Number(hotspotForm.elements.manual_page.value) : null,
          part_number: hotspotForm.elements.part_number.value,
          service_interval: hotspotForm.elements.service_interval.value,
          dtc_codes: hotspotForm.elements.dtc_codes.value.split(",").map((item) => item.trim()).filter(Boolean),
        }),
      });
      hotspotForm.hidden = true;
      showPart(activeMesh);
    });
  }
  const manualUpload = byId("manual-upload");
  if (manualUpload) {
    manualUpload.addEventListener("submit", async (event) => {
      event.preventDefault();
      const fileInput = byId("manual-file");
      const file = fileInput && fileInput.files ? fileInput.files[0] : null;
      if (!file) return;
      const form = new FormData();
      form.append("file", file);
      const { ok } = await api(`/api/devices/${deviceId}/manuals`, { method: "POST", body: form });
      note(ok ? "Manual indexed. Search and specs are ready." : "The manual could not be indexed.");
      await refreshMeta();
      if (state.tab === "specs") refreshSpecSheet();
    });
  }
  const obdForm = byId("obd-form");
  if (obdForm) {
    obdForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const select = byId("scenario-select");
      await postJson(`/api/devices/${deviceId}/telemetry/start`, {
        mode: obdForm.elements.mode.value,
        scenario: select ? select.value : "normal",
        port: obdForm.elements.port.value || null,
        host: obdForm.elements.host.value || null,
        tcp_port: Number(obdForm.elements.tcp_port.value || 35000),
        baud: Number(obdForm.elements.baud.value || 38400),
      });
    });
  }
  document.querySelectorAll("#build-tabs [data-tab]").forEach((button) => {
    button.addEventListener("click", () => switchTab(button.dataset.tab));
  });
  const photo = byId("photo-capture");
  if (photo) {
    photo.addEventListener("change", async () => {
      const file = photo.files && photo.files[0];
      if (!file || !state.pendingPhotoEntry) return;
      const form = new FormData();
      form.append("file", file, file.name || "photo.jpg");
      const { ok, data } = await api(`/api/devices/${deviceId}/maintenance/${state.pendingPhotoEntry}/photo`, {
        method: "POST",
        body: form,
      });
      note(ok ? "Photo attached to the entry." : "The photo could not be uploaded.");
      if (ok && data) state.ledgerEditing = null;
      state.pendingPhotoEntry = null;
      photo.value = "";
      refreshMaintenance();
    });
  }
  const canvas = byId("lab");
  if (canvas) {
    canvas.addEventListener("tim-part", (event) => {
      if (event.detail && event.detail.mesh) showPart(event.detail.mesh);
    });
    canvas.addEventListener("tim-hotspots", async (event) => {
      const hotspots = (event.detail && event.detail.hotspots) || [];
      if (!hotspots.length || !assembly || assembly.value !== "custom") return;
      const known = new Set(state.hotspots.map((item) => item.mesh_name));
      for (const hotspot of hotspots) {
        if (known.has(hotspot.mesh)) continue;
        await api(`/api/devices/${deviceId}/parts/${encodeURIComponent(hotspot.mesh)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            model_id: body.dataset.model || "custom",
            display_name: hotspot.display_name,
            subsystem: hotspot.subsystem,
            dtc_codes: [],
          }),
        });
      }
    });
    canvas.addEventListener("dragover", (event) => {
      event.preventDefault();
      setDropHint(true);
    });
    canvas.addEventListener("dragleave", () => setDropHint(false));
    canvas.addEventListener("drop", async (event) => {
      event.preventDefault();
      setDropHint(false);
      const file = event.dataTransfer && event.dataTransfer.files ? event.dataTransfer.files[0] : null;
      if (!file) return;
      if (!/\.(glb|gltf)$/i.test(file.name)) {
        note("Drop a .glb or .gltf assembly.");
        return;
      }
      await uploadVehicleModel(file);
    });
  }
  document.addEventListener("keydown", (event) => {
    if (event.target && event.target.matches && event.target.matches("input, textarea, select")) return;
    if (event.key === "h" || event.key === "H") {
      event.preventDefault();
      setHud(!state.hudOpen);
    }
    if (event.code === "Space" && !event.repeat) {
      event.preventDefault();
      beginPtt();
    }
    ensureAudio();
  }, { once: false });
  document.addEventListener("keyup", (event) => {
    if (event.code === "Space") endPtt();
  });
  document.addEventListener("pointerdown", ensureAudio, { once: true });
}

// ------------------------------------------------------------------- frame ----

let lastFrame = 0;
let lastHudFrame = 0;
let frameHandle = null;

function frame(timestamp) {
  if (document.hidden) {
    // A background tab stops drawing: no rAF loop on an idle shop tablet.
    frameHandle = null;
    return;
  }
  frameHandle = requestAnimationFrame(frame);
  // One draw per animation frame, capped near 60 fps.
  if (timestamp - lastFrame < 14) return;
  lastFrame = timestamp;
  if (scope.canvas) drawSingleScope(scope.canvas, CHANNELS);
  // Telemetry arrives at 8 Hz, so the garage HUD redraws at 20 fps: the slice
  // copies it makes every frame cost a third of the garbage this way.
  if (state.hudOpen && scope.hudCanvas && timestamp - lastHudFrame >= 45) {
    lastHudFrame = timestamp;
    const windowed = CHANNELS.map((channel) => ({ ...channel, values: channel.values.slice(-200) }));
    drawSingleScope(scope.hudCanvas, windowed, { background: "#090b0f", thin: true, windowed: true });
  }
  drawWave();
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (frameHandle) cancelAnimationFrame(frameHandle);
    frameHandle = null;
    return;
  }
  if (frameHandle === null) {
    lastFrame = 0;
    frameHandle = requestAnimationFrame(frame);
  }
});

// -------------------------------------------------------------------- boot ----

// The garage shell asks for a guided tree or a question through events, so the
// two modules stay independent.
document.addEventListener("tim-start-tree", async (event) => {
  const code = event.detail && event.detail.code;
  if (!code || !deviceId) return;
  const { ok, data } = await postJson(`/api/devices/${deviceId}/diagnostic/tree`, { code });
  if (!ok || !data) {
    note(`No guided tree is stored for ${code}.`);
    return;
  }
  refreshTree();
});

document.addEventListener("tim-ask", (event) => {
  const question = event.detail && event.detail.question;
  if (question) sendCommand(question);
});

function boot() {
  const assembly = byId("assembly");
  buildScopeLegend();
  bindScopeEvents();
  buildHud();
  bindControls();
  pushSample({});
  frameHandle = requestAnimationFrame(frame);
  if (!deviceId) return;
  connectSocket();
  refreshMeta();
  api(`/api/devices/${deviceId}/telemetry/state`).then(({ ok, data }) => {
    if (!ok || !data) return;
    if (data.recording) state.recording = data.recording;
    if (data.replay) state.replay = data.replay;
    if (data.latest && data.latest.pids) applyTick({ ...data.latest, pids: data.latest.pids });
  });
  api(`/api/devices/${deviceId}/telemetry/record/status`).then(({ ok, data }) => {
    if (ok && data) state.recording = data;
  });
  switchTab("scope");
  if (body.dataset.hud === "1") {
    setHud(true);
    const select = byId("scenario-select");
    if (select) select.value = "vacuum_leak";
    startTelemetry("vacuum_leak");
  }
  loadStoredVehicleModel().then((loaded) => {
    if (loaded) return;
    if (body.dataset.custom && assembly && body.dataset.model === "custom") {
      // Older device rows carry the filename on the body, not in vehicles.
      const option = document.createElement("option");
      option.value = "custom";
      option.textContent = "Uploaded assembly";
      assembly.append(option);
      assembly.value = "custom";
      lab.loadCustom(`/api/devices/${deviceId}/models3d/${encodeURIComponent(body.dataset.custom)}`).catch(() => {});
    } else if (body.dataset.model && assembly) {
      assembly.value = body.dataset.model;
      lab.setAssembly(body.dataset.model);
    }
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}

export { MANUAL_HIT_CLASS };
