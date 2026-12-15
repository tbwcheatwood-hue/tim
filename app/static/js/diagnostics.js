/**
 * Telemetry and Interface Module (T.I.M.) — Diagnostics tab.
 *
 * The adapter session lives on the server. This page only listens, so opening a
 * figure or switching tabs never stops polling or starts a second session.
 */
const body = document.body;
const deviceId = body.dataset.deviceId;

const statusBadge = document.getElementById("diag-status");
const sourceText = document.getElementById("diag-source");
const obdForm = document.getElementById("obd-form");
const obdMessage = document.getElementById("obd-message");
const scenarioSelect = document.getElementById("scenario-select");
const pills = document.getElementById("dtc-pills");
const diagnosis = document.getElementById("diagnosis");
const snapshotList = document.getElementById("snapshot-list");
const transcript = document.getElementById("transcript");
const voiceState = document.getElementById("voice-state");
const wave = document.getElementById("voice-wave");
const spark = document.getElementById("o2-spark");
const telemetryChart = document.getElementById("telemetry-chart");
const recordingChart = document.getElementById("recording-chart");
const chartToggles = document.getElementById("chart-toggles");
const recordStart = document.getElementById("record-start");
const recordStop = document.getElementById("record-stop");
const recordNote = document.getElementById("record-note");
const recordingSelect = document.getElementById("recording-select");
const replaySpeed = document.getElementById("replay-speed");
const replayStart = document.getElementById("replay-start");
const replayScrub = document.getElementById("replay-scrub");
const replayNote = document.getElementById("replay-note");

const CHART_SERIES = [
  { key: "rpm", label: "RPM", pid: "rpm", color: "#b388ff", min: 0, max: 6000, unit: "" },
  { key: "stft", label: "STFT", pid: "stft_b1", color: "#8bc34a", min: -25, max: 25, unit: "%" },
  { key: "ltft", label: "LTFT", pid: "ltft_b1", color: "#4caf50", min: -25, max: 25, unit: "%" },
  { key: "maf", label: "MAF", pid: "maf_gs", color: "#d97742", min: 0, max: 100, unit: "g/s" },
  { key: "coolant", label: "Coolant", pid: "coolant_temp_c", color: "#ffb300", min: 40, max: 120, unit: "C" },
  { key: "throttle", label: "Throttle", pid: "throttle_pct", color: "#e91e63", min: 0, max: 100, unit: "%" },
  { key: "load", label: "Load", pid: "load_pct", color: "#00bcd4", min: 0, max: 100, unit: "%" },
  { key: "speed", label: "Speed", pid: "vehicle_speed_kph", color: "#4dd0e1", min: 0, max: 160, unit: "kph" },
];
const LIVE_WINDOW_S = 60;
const chartState = {
  visible: new Set(["rpm", "stft", "maf"]),
  live: [],
  recorded: [],
  scrub: 0,
  activeRecordingId: null,
  chartTimer: null,
  resizeTimer: null,
};

const o2History = [];
const seenSnapshots = new Set();
let socket;
let state = { running: false, connected: false, source_mode: null, session_id: null, latest: null };
let lastTickAt = 0;
let recorder = null;
let recordChunks = [];
let pttStream = null;
let audioCtx = null;
let analyser = null;
let pttDown = false;

async function api(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.detail || response.statusText || "Request failed");
  return payload;
}

function gauge(id, text) {
  const node = document.getElementById(id);
  if (node) node.textContent = text;
}

function setVoice(value) {
  voiceState.textContent = value;
  voiceState.dataset.state = value;
}

function updateStatus() {
  let label = "Disconnected";
  let tone = "muted";
  if (state.running && state.source_mode === "simulator") {
    label = "Simulator";
    tone = "warn";
  } else if (state.running && state.source_mode === "replay") {
    label = "Replay";
    tone = "warn";
  } else if (state.running && !state.connected) {
    label = "Disconnected";
    tone = "bad";
  } else if (state.running && Date.now() - lastTickAt > 4000) {
    label = "Stale";
    tone = "warn";
  } else if (state.running) {
    label = "Live";
    tone = "good";
  }
  statusBadge.textContent = label;
  statusBadge.dataset.tone = tone;
  const mode = state.source_mode || "none";
  sourceText.textContent = state.session_id ? `Source: ${mode} · session ${state.session_id}` : "No session";
}

function drawSpark() {
  const ctx = spark.getContext("2d");
  const width = spark.width;
  const height = spark.height;
  ctx.clearRect(0, 0, width, height);
  ctx.strokeStyle = "#8bc34a";
  ctx.lineWidth = 2;
  ctx.beginPath();
  o2History.forEach((value, index) => {
    const x = (index / Math.max(1, o2History.length - 1)) * (width - 4) + 2;
    const y = height - 4 - Math.max(0, Math.min(1, value)) * (height - 8);
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
}

function drawWave() {
  const ctx = wave.getContext("2d");
  const width = wave.width;
  const height = wave.height;
  ctx.clearRect(0, 0, width, height);
  ctx.strokeStyle = voiceState.dataset.state === "speaking" ? "#d97742" : "#b388ff";
  ctx.lineWidth = 2;
  ctx.beginPath();
  const now = performance.now() / 1000;
  for (let i = 0; i < width; i += 4) {
    let amp = 0.15;
    if (analyser) {
      const data = new Uint8Array(analyser.fftSize);
      analyser.getByteTimeDomainData(data);
      amp = Math.abs(data[i % data.length] - 128) / 128;
    } else if (voiceState.dataset.state === "speaking") {
      amp = 0.35 + 0.25 * Math.sin(now * 14 + i * 0.08);
    }
    const y = height / 2 + Math.sin(i * 0.08 + now * 6) * amp * (height * 0.4);
    if (i === 0) ctx.moveTo(i, y);
    else ctx.lineTo(i, y);
  }
  ctx.stroke();
  requestAnimationFrame(drawWave);
}

function chartSetup(canvas) {
  const width = Math.max(240, canvas.clientWidth || canvas.parentElement?.clientWidth || 360);
  const height = canvas.clientHeight || 170;
  const ratio = Math.min(2, window.devicePixelRatio || 1);
  const pixelWidth = Math.floor(width * ratio);
  const pixelHeight = Math.floor(height * ratio);
  if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
  if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  return { ctx, width, height };
}

function drawMultiChart(canvas, samples, options = {}) {
  if (!canvas) return;
  const { ctx, width, height } = chartSetup(canvas);
  const pad = { left: 10, right: 10, top: 24, bottom: 16 };
  ctx.fillStyle = "#0b0d10";
  ctx.fillRect(0, 0, width, height);
  ctx.strokeStyle = "rgba(154, 163, 173, 0.18)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 3; i += 1) {
    const y = pad.top + ((height - pad.top - pad.bottom) * i) / 3;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
  }
  const visible = CHART_SERIES.filter((series) => chartState.visible.has(series.key));
  const rows = samples || [];
  if (!rows.length) {
    ctx.fillStyle = "#9aa3ad";
    ctx.font = "12px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(options.emptyText || "No samples yet.", width / 2, height / 2);
    ctx.textAlign = "left";
    return;
  }
  const plotWidth = width - pad.left - pad.right;
  const plotHeight = height - pad.top - pad.bottom;
  const firstT = Number(rows[0].t) || 0;
  const lastT = Number(rows[rows.length - 1].t) || firstT;
  const tMax = lastT;
  const tMin = options.windowSeconds ? tMax - options.windowSeconds : firstT;
  const span = Math.max(0.001, tMax - tMin);
  const xOf = (t) => pad.left + ((t - tMin) / span) * plotWidth;
  visible.forEach((series) => {
    let started = false;
    ctx.strokeStyle = series.color;
    ctx.lineWidth = 1.8;
    ctx.lineJoin = "round";
    ctx.beginPath();
    rows.forEach((sample) => {
      const raw = sample.pids ? sample.pids[series.pid] : undefined;
      const t = Number(sample.t) || 0;
      if (raw == null || Number.isNaN(Number(raw)) || t < tMin) {
        return;
      }
      const norm = Math.max(0, Math.min(1, (Number(raw) - series.min) / (series.max - series.min)));
      const x = xOf(t);
      const y = pad.top + (1 - norm) * plotHeight;
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else {
        ctx.lineTo(x, y);
      }
    });
    if (started) ctx.stroke();
  });
  if (options.scrub != null) {
    const scrubX = xOf(options.scrub);
    ctx.strokeStyle = "#e7e1d6";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(scrubX, pad.top);
    ctx.lineTo(scrubX, height - pad.bottom);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.font = "11px sans-serif";
  ctx.textAlign = "left";
  let legendX = pad.left;
  visible.forEach((series) => {
    let latest = null;
    for (let i = rows.length - 1; i >= 0; i -= 1) {
      const value = rows[i].pids ? rows[i].pids[series.pid] : undefined;
      if (value != null && !Number.isNaN(Number(value))) {
        latest = Number(value);
        break;
      }
    }
    const text = `${series.label} ${latest == null ? "--" : latest.toFixed(1)}${series.unit}`;
    ctx.fillStyle = series.color;
    ctx.fillText(text, legendX, 14);
    legendX += ctx.measureText(text).width + 12;
  });
}

function drawLiveChart() {
  drawMultiChart(telemetryChart, chartState.live, {
    emptyText: "Connect an adapter or start test mode to graph live data.",
    windowSeconds: LIVE_WINDOW_S,
  });
}

function drawRecordingChart() {
  drawMultiChart(recordingChart, chartState.recorded, {
    emptyText: "Pick a recording to graph it.",
    scrub: chartState.recorded.length ? chartState.scrub : null,
  });
}

function scheduleLiveChart() {
  if (chartState.chartTimer) return;
  chartState.chartTimer = setTimeout(() => {
    chartState.chartTimer = null;
    drawLiveChart();
  }, 150);
}

function buildChartToggles() {
  chartToggles.innerHTML = "";
  CHART_SERIES.forEach((series) => {
    const label = document.createElement("label");
    label.className = "chart-toggle";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = chartState.visible.has(series.key);
    box.addEventListener("change", () => {
      if (box.checked) chartState.visible.add(series.key);
      else chartState.visible.delete(series.key);
      drawLiveChart();
      drawRecordingChart();
    });
    const swatch = document.createElement("span");
    swatch.className = "chart-swatch";
    swatch.style.background = series.color;
    const text = document.createElement("span");
    text.textContent = series.label;
    label.append(box, swatch, text);
    chartToggles.append(label);
  });
}

function applyTick(message) {
  const pids = message.pids || {};
  lastTickAt = Date.now();
  const nowSeconds = Date.now() / 1000;
  chartState.live.push({ t: nowSeconds, pids });
  while (chartState.live.length && chartState.live[0].t < nowSeconds - LIVE_WINDOW_S - 2) {
    chartState.live.shift();
  }
  scheduleLiveChart();
  state.running = true;
  state.connected = message.connected !== false;
  state.source_mode = message.source_mode || state.source_mode;
  state.session_id = message.session_id || state.session_id;
  gauge("g-rpm", pids.rpm == null ? "--" : Math.round(pids.rpm).toString());
  gauge("g-coolant", pids.coolant_temp_c == null ? "--" : `${pids.coolant_temp_c.toFixed(0)} C`);
  gauge("g-stft", pids.stft_b1 == null ? "--" : `${pids.stft_b1.toFixed(1)}%`);
  gauge("g-ltft", pids.ltft_b1 == null ? "--" : `${pids.ltft_b1.toFixed(1)}%`);
  gauge("g-timing", pids.timing_advance_deg == null ? "--" : `${pids.timing_advance_deg.toFixed(1)}°`);
  gauge("g-battery", pids.battery_v == null ? "--" : `${pids.battery_v.toFixed(1)} V`);
  gauge("g-speed", pids.vehicle_speed_kph == null ? "--" : `${pids.vehicle_speed_kph.toFixed(0)}`);
  gauge("g-load", pids.load_pct == null ? "--" : `${pids.load_pct.toFixed(0)}%`);
  gauge("g-maf", pids.maf_gs == null ? "--" : `${pids.maf_gs.toFixed(1)} g/s`);
  gauge("g-throttle", pids.throttle_pct == null ? "--" : `${pids.throttle_pct.toFixed(0)}%`);
  gauge("g-o2", pids.o2_b1s1_v == null ? "--" : `${pids.o2_b1s1_v.toFixed(2)} V`);
  gauge("g-intake", pids.intake_temp_c == null ? "--" : `${pids.intake_temp_c.toFixed(0)} C`);
  const trim = document.getElementById("trim-bar");
  if (trim && pids.stft_b1 != null) {
    const clamped = Math.max(-25, Math.min(25, pids.stft_b1));
    trim.style.width = `${Math.abs(clamped) * 2}%`;
    trim.style.marginLeft = clamped >= 0 ? "50%" : `${50 + clamped * 2}%`;
    trim.style.background = Math.abs(clamped) > 10 ? "#d97742" : "#8bc34a";
  }
  if (pids.o2_b1s1_v != null) {
    o2History.push(pids.o2_b1s1_v);
    if (o2History.length > 80) o2History.shift();
    drawSpark();
  }
  renderCodes(message.dtcs || []);
  updateStatus();
}

function renderCodes(codes) {
  pills.innerHTML = "";
  if (!codes.length) {
    const empty = document.createElement("span");
    empty.className = "muted";
    empty.textContent = "No active codes.";
    pills.append(empty);
    return;
  }
  codes.forEach((code) => {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "pill";
    pill.textContent = code;
    pill.addEventListener("click", () => showCode(code));
    pills.append(pill);
  });
}

async function showCode(code) {
  try {
    const info = await api(`/api/dtc/${code}`);
    const card = document.createElement("article");
    card.className = "diagnosis-card";
    const title = document.createElement("h3");
    title.textContent = `${info.code}: ${info.description}`;
    const bodyText = document.createElement("p");
    bodyText.textContent = info.summary;
    card.append(title, bodyText);
    diagnosis.prepend(card);
  } catch (error) {
    obdMessage.textContent = error.message;
  }
}

async function findManualMatch(queries) {
  for (const query of queries) {
    try {
      const data = await api(`/api/devices/${deviceId}/manual-match?q=${encodeURIComponent(query)}`);
      if (data.match) return { match: data.match, query };
    } catch (error) {
      // Try the next suspect part.
    }
  }
  return { match: null, query: queries[0] || "" };
}

function manualButton(queries) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "tactile";
  button.textContent = "Checking manual…";
  button.disabled = true;
  findManualMatch(queries).then(({ match, query }) => {
    button.disabled = false;
    if (match) {
      button.textContent = "Open in Manual";
      button.addEventListener("click", () => {
        location.href = `/viewer/${deviceId}?manual_id=${match.manual_id}&page=${match.page_index + 1}`;
      });
      return;
    }
    button.textContent = "Search manual";
    button.addEventListener("click", () => {
      if (typeof window.timSearchManual === "function") window.timSearchManual(query);
    });
  });
  return button;
}

function sourceLabel(mode) {
  if (!mode) return "source not recorded";
  if (mode === "simulator") return "Simulator (test mode)";
  if (mode === "replay") return "Replay (recorded session)";
  return `Adapter (${mode})`;
}

function renderDiagnosis(payload) {
  if (!payload || seenSnapshots.has(payload.snapshot_id)) return;
  if (payload.snapshot_id != null) seenSnapshots.add(payload.snapshot_id);
  const card = document.createElement("article");
  card.className = "diagnosis-card";
  const title = document.createElement("h3");
  title.textContent = payload.summary || "Diagnosis";
  card.append(title);
  const source = document.createElement("p");
  source.className = "muted small";
  source.textContent = `Snapshot ${payload.snapshot_id} · ${payload.source} · ${sourceLabel(payload.source_mode)} · ${payload.ring_sample_count} samples`;
  card.append(source);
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
    card.append(manualButton([...(cause.suspect_meshes || []), cause.title]));
  });
  diagnosis.prepend(card);
}

async function loadSnapshots() {
  try {
    const rows = await api(`/api/devices/${deviceId}/telemetry/snapshots`);
    snapshotList.innerHTML = "";
    if (!rows.length) {
      const empty = document.createElement("li");
      empty.className = "muted";
      empty.textContent = "No saved result yet.";
      snapshotList.append(empty);
      return;
    }
    rows.slice(0, 10).forEach((row) => {
      const item = document.createElement("li");
      const open = document.createElement("button");
      open.type = "button";
      open.className = "linkish";
      open.textContent = `${row.captured_at} · ${(row.dtcs || []).join(", ") || "no codes"} · ${sourceLabel(row.source_mode)}`;
      open.addEventListener("click", () => {
        const card = document.createElement("article");
        card.className = "diagnosis-card";
        const title = document.createElement("h3");
        title.textContent = `Snapshot ${row.id} · ${sourceLabel(row.source_mode)}`;
        const text = document.createElement("pre");
        text.className = "markdown";
        text.textContent = row.ai_diagnosis_md || "No diagnosis text.";
        card.append(title, text);
        diagnosis.prepend(card);
      });
      item.append(open);
      snapshotList.append(item);
    });
  } catch (error) {
    obdMessage.textContent = error.message;
  }
}

async function refreshState() {
  try {
    const payload = await api(`/api/devices/${deviceId}/telemetry/state`);
    state.running = Boolean(payload.running);
    state.connected = Boolean(payload.connected);
    state.source_mode = payload.source_mode || payload.mode || null;
    state.session_id = payload.session_id || null;
    if (payload.latest) applyTick({ ...payload.latest, session_id: payload.session_id });
    if (payload.error) obdMessage.textContent = payload.error;
    updateStatus();
  } catch (error) {
    obdMessage.textContent = error.message;
  }
}

function handleSocket(message) {
  if (message.type === "telemetry_tick") applyTick(message);
  if (message.type === "dtc_alert") renderCodes(message.dtcs || []);
  if (message.type === "ai_diagnosis" && message.diagnosis) renderDiagnosis(message.diagnosis);
  if (message.type === "voice_state") setVoice(message.state || "idle");
  if (message.type === "manual_sync" && message.page && typeof window.timOpenManualPage === "function") {
    window.timOpenManualPage(message.page);
  }
}

function connectSocket() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${protocol}://${location.host}/ws/garage/${deviceId}`);
  socket.addEventListener("message", (event) => handleSocket(JSON.parse(event.data)));
  socket.addEventListener("close", () => setTimeout(connectSocket, 1200));
}

async function startTelemetry(mode, scenario) {
  obdMessage.textContent = "Connecting…";
  try {
    const payload = await api(`/api/devices/${deviceId}/telemetry/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, scenario }),
    });
    state.running = Boolean(payload.running);
    state.connected = Boolean(payload.connected);
    state.source_mode = payload.source_mode || mode;
    state.session_id = payload.session_id || null;
    obdMessage.textContent = payload.error ? payload.error : `Session ${payload.session_id} on ${payload.source_mode}.`;
    if (payload.latest) applyTick({ ...payload.latest, session_id: payload.session_id });
    updateStatus();
  } catch (error) {
    obdMessage.textContent = error.message;
  }
}

obdForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  await startTelemetry(form.elements.mode.value, scenarioSelect.value);
});

document.getElementById("disconnect").addEventListener("click", async () => {
  try {
    await api(`/api/devices/${deviceId}/telemetry/stop`, { method: "POST" });
    state.running = false;
    state.connected = false;
    state.session_id = null;
    recordStart.disabled = false;
    recordStop.disabled = true;
    recordNote.textContent = "";
    obdMessage.textContent = "Session stopped.";
    updateStatus();
    loadRecordings();
  } catch (error) {
    obdMessage.textContent = error.message;
  }
});

document.getElementById("sim-start").addEventListener("click", () => startTelemetry("simulator", scenarioSelect.value));

scenarioSelect.addEventListener("change", async () => {
  if (!state.running || state.source_mode !== "simulator") return;
  try {
    await api(`/api/devices/${deviceId}/telemetry/scenario`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scenario: scenarioSelect.value }),
    });
  } catch (error) {
    obdMessage.textContent = error.message;
  }
});

document.getElementById("pull-codes").addEventListener("click", async () => {
  try {
    const payload = await api(`/api/devices/${deviceId}/telemetry/state`);
    if (!payload.running) {
      pills.innerHTML = "";
      const empty = document.createElement("span");
      empty.className = "muted";
      empty.textContent = "No session. Connect an adapter or start test mode.";
      pills.append(empty);
      return;
    }
    renderCodes((payload.latest && payload.latest.dtcs) || []);
  } catch (error) {
    obdMessage.textContent = error.message;
  }
});

document.getElementById("snapshot-btn").addEventListener("click", async () => {
  try {
    const payload = await api(`/api/devices/${deviceId}/telemetry/snapshot`, { method: "POST" });
    renderDiagnosis(payload);
    loadSnapshots();
  } catch (error) {
    obdMessage.textContent = error.message;
  }
});

document.getElementById("clear-btn").addEventListener("click", async () => {
  try {
    await api(`/api/devices/${deviceId}/telemetry/clear`, { method: "POST" });
  } catch (error) {
    obdMessage.textContent = error.message;
  }
});

document.getElementById("command-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.getElementById("command-text");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  transcript.textContent = text;
  setVoice("thinking");
  try {
    const data = await api(`/api/devices/${deviceId}/voice/command`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, play_local: false }),
    });
    transcript.textContent = data.response_text || data.transcript || text;
    if (data.audio_url) {
      const player = new Audio(data.audio_url);
      player.addEventListener("ended", () => setVoice("idle"));
      player.play().catch(() => setVoice("idle"));
    } else {
      setVoice("idle");
    }
    if (data.action && data.action.snapshot_id) loadSnapshots();
  } catch (error) {
    transcript.textContent = error.message;
    setVoice("idle");
  }
});

async function beginPtt() {
  if (pttDown) return;
  pttDown = true;
  setVoice("listening");
  try {
    pttStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    pttDown = false;
    setVoice("idle");
    transcript.textContent = "Microphone permission was denied. Type the command instead.";
    return;
  }
  audioCtx = new AudioContext();
  const source = audioCtx.createMediaStreamSource(pttStream);
  analyser = audioCtx.createAnalyser();
  analyser.fftSize = 256;
  source.connect(analyser);
  recordChunks = [];
  recorder = new MediaRecorder(pttStream);
  recorder.addEventListener("dataavailable", (event) => {
    if (event.data.size) recordChunks.push(event.data);
  });
  recorder.addEventListener("stop", async () => {
    setVoice("transcribing");
    const blob = new Blob(recordChunks, { type: recorder.mimeType || "audio/webm" });
    const form = new FormData();
    form.append("file", blob, "utterance.webm");
    try {
      const data = await api(`/api/devices/${deviceId}/voice/transcribe`, { method: "POST", body: form });
      transcript.textContent = data.transcript || data.detail || "No transcript. Type the command.";
      if (data.command && data.command.audio_url) {
        const player = new Audio(data.command.audio_url);
        player.play().catch(() => setVoice("idle"));
      } else {
        setVoice("idle");
      }
    } catch (error) {
      transcript.textContent = error.message;
      setVoice("idle");
    }
    pttStream.getTracks().forEach((track) => track.stop());
    if (audioCtx) audioCtx.close();
    analyser = null;
  });
  recorder.start();
}

function endPtt() {
  if (!pttDown) return;
  pttDown = false;
  if (recorder && recorder.state === "recording") recorder.stop();
}

document.getElementById("ptt").addEventListener("pointerdown", (event) => {
  event.preventDefault();
  beginPtt();
});
document.getElementById("ptt").addEventListener("pointerup", endPtt);
document.getElementById("ptt").addEventListener("pointerleave", endPtt);

function diagnosticsVisible() {
  const panel = document.getElementById("tab-diagnostics");
  return Boolean(panel) && !panel.hidden;
}

document.addEventListener("keydown", (event) => {
  if (!diagnosticsVisible()) return;
  if (!(event.target instanceof Element)) return;
  if (event.target.closest("input, textarea, select, button, a")) return;
  if (event.code === "Space" && !event.repeat) {
    event.preventDefault();
    beginPtt();
  }
});
document.addEventListener("keyup", (event) => {
  if (event.code === "Space" && diagnosticsVisible()) endPtt();
});

async function loadRecordings() {
  const previous = recordingSelect.value;
  try {
    const data = await api(`/api/devices/${deviceId}/telemetry/recordings`);
    const rows = data.recordings || [];
    recordingSelect.innerHTML = "";
    if (!rows.length) {
      const empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "No recordings";
      recordingSelect.append(empty);
      return;
    }
    rows.forEach((row) => {
      const option = document.createElement("option");
      option.value = String(row.id);
      const label = row.label || `Recording #${row.id}`;
      option.textContent = `${label} · ${sourceLabel(row.source_mode)} · ${Number(row.duration_s || 0).toFixed(1)} s · ${row.sample_count || 0} samples`;
      recordingSelect.append(option);
    });
    if (previous && rows.some((row) => String(row.id) === previous)) {
      recordingSelect.value = previous;
    }
  } catch (error) {
    recordingSelect.innerHTML = "";
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = "Recordings are not available";
    recordingSelect.append(empty);
  }
}

async function loadRecordingSamples(recordingId) {
  recordingSelect.disabled = true;
  try {
    const data = await api(`/api/recordings/${recordingId}/samples`);
    chartState.recorded = data.samples || [];
    const last = chartState.recorded[chartState.recorded.length - 1];
    const maxT = last ? Number(last.t) || 0 : 0;
    replayScrub.min = "0";
    replayScrub.max = String(maxT);
    replayScrub.step = maxT > 20 ? "0.25" : "0.05";
    replayScrub.value = "0";
    replayScrub.disabled = !chartState.recorded.length;
    chartState.scrub = 0;
    replayNote.textContent = chartState.recorded.length
      ? `Recording #${recordingId}: ${chartState.recorded.length} samples over ${maxT.toFixed(1)} s. Drag the slider to scrub, then press Replay to start there.`
      : `Recording #${recordingId} has no samples.`;
    drawRecordingChart();
  } catch (error) {
    chartState.recorded = [];
    replayScrub.disabled = true;
    replayNote.textContent = error.message;
    drawRecordingChart();
  } finally {
    recordingSelect.disabled = false;
  }
}

recordStart.addEventListener("click", async () => {
  try {
    const data = await api(`/api/devices/${deviceId}/telemetry/record/start`, { method: "POST" });
    chartState.activeRecordingId = data.recording_id;
    recordStart.disabled = true;
    recordStop.disabled = false;
    recordNote.textContent = `Recording #${data.recording_id}...`;
  } catch (error) {
    recordNote.textContent = error.message;
  }
});

recordStop.addEventListener("click", async () => {
  try {
    const data = await api(`/api/devices/${deviceId}/telemetry/record/stop`, { method: "POST" });
    chartState.activeRecordingId = null;
    recordStart.disabled = false;
    recordStop.disabled = true;
    recordNote.textContent = `Saved recording #${data.recording_id}: ${data.sample_count || 0} samples, ${Number(data.duration_s || 0).toFixed(1)} s.`;
    await loadRecordings();
    if (data.recording_id != null) {
      recordingSelect.value = String(data.recording_id);
      await loadRecordingSamples(data.recording_id);
    }
  } catch (error) {
    recordNote.textContent = error.message;
  }
});

recordingSelect.addEventListener("change", async () => {
  const value = recordingSelect.value;
  if (!value) {
    chartState.recorded = [];
    replayScrub.disabled = true;
    replayScrub.value = "0";
    replayNote.textContent = "";
    drawRecordingChart();
    return;
  }
  await loadRecordingSamples(value);
});

replayScrub.addEventListener("input", () => {
  chartState.scrub = Number(replayScrub.value) || 0;
  drawRecordingChart();
  replayNote.textContent = `Scrub position: ${chartState.scrub.toFixed(1)} s`;
});

replayStart.addEventListener("click", async () => {
  const value = recordingSelect.value;
  if (!value) {
    replayNote.textContent = "Pick a recording first.";
    return;
  }
  replayNote.textContent = "Starting replay...";
  try {
    await api(`/api/devices/${deviceId}/telemetry/replay`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        recording_id: Number(value),
        speed: Number(replaySpeed.value) || 1,
        start_s: Number(replayScrub.value) || 0,
      }),
    });
    replayNote.textContent = `Replaying recording #${value} at ${replaySpeed.value}x from ${(Number(replayScrub.value) || 0).toFixed(1)} s.`;
    await refreshState();
  } catch (error) {
    replayNote.textContent = error.message;
  }
});

window.addEventListener("resize", () => {
  clearTimeout(chartState.resizeTimer);
  chartState.resizeTimer = setTimeout(() => {
    drawLiveChart();
    drawRecordingChart();
  }, 180);
});

buildChartToggles();
drawLiveChart();
drawRecordingChart();
loadRecordings();
connectSocket();
refreshState();
loadSnapshots();
drawWave();
setInterval(updateStatus, 1000);
