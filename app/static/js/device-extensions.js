/**
 * Telemetry and Interface Module (T.I.M.) — shop-floor HUD controller.
 */
import { createLab } from "/static/js/lab3d.js";
import { changePage, closeManual, currentPage, openManual } from "/static/js/manual-pane.js";

const body = document.body;
const deviceId = body.dataset.deviceId;
const canvas = document.getElementById("lab");
const lab = createLab(canvas);
const dock = document.getElementById("pdf-dock");
const explode = document.getElementById("explode");
const assembly = document.getElementById("assembly");
const transcript = document.getElementById("transcript");
const diagnosis = document.getElementById("diagnosis");
const voiceState = document.getElementById("voice-state");
const pills = document.getElementById("dtc-pills");
const spark = document.getElementById("o2-spark");
const partCard = document.getElementById("part-card");
const partBody = document.getElementById("part-body");
const partTitle = document.getElementById("part-title");
const hotspotForm = document.getElementById("hotspot-form");
const wave = document.getElementById("voice-wave");

const o2History = [];
const seenSnapshots = new Set();
let manuals = [];
let activeMesh = null;
let socket;
let recorder = null;
let recordChunks = [];
let pttStream = null;
let audioCtx = null;
let analyser = null;
let pttDown = false;
let manualPage = 1;

function setVoice(state) {
  voiceState.textContent = state;
  voiceState.dataset.state = state;
}

function gauge(id, text) {
  const node = document.getElementById(id);
  if (node) node.textContent = text;
}

function drawSpark() {
  const ctx = spark.getContext("2d");
  const w = spark.width;
  const h = spark.height;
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
  const ctx = wave.getContext("2d");
  const w = wave.width;
  const h = wave.height;
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = voiceState.dataset.state === "speaking" ? "#d97742" : "#b388ff";
  ctx.lineWidth = 2;
  ctx.beginPath();
  const now = performance.now() / 1000;
  for (let i = 0; i < w; i += 4) {
    let amp = 0.15;
    if (analyser) {
      const data = new Uint8Array(analyser.fftSize);
      analyser.getByteTimeDomainData(data);
      amp = Math.abs(data[i % data.length] - 128) / 128;
    } else if (voiceState.dataset.state === "speaking") {
      amp = 0.35 + 0.25 * Math.sin(now * 14 + i * 0.08);
    }
    const y = h / 2 + Math.sin(i * 0.08 + now * 6) * amp * (h * 0.4);
    if (i === 0) ctx.moveTo(i, y);
    else ctx.lineTo(i, y);
  }
  ctx.stroke();
  requestAnimationFrame(drawWave);
}

function applyTick(message) {
  const pids = message.pids || {};
  lab.setTelemetry(pids, message.dtcs || []);
  gauge("g-rpm", pids.rpm == null ? "--" : Math.round(pids.rpm).toString());
  gauge("g-coolant", pids.coolant_temp_c == null ? "--" : `${pids.coolant_temp_c.toFixed(0)} C`);
  gauge("g-stft", pids.stft_b1 == null ? "--" : `${pids.stft_b1.toFixed(1)}%`);
  gauge("g-ltft", pids.ltft_b1 == null ? "--" : `${pids.ltft_b1.toFixed(1)}%`);
  gauge("g-timing", pids.timing_advance_deg == null ? "--" : `${pids.timing_advance_deg.toFixed(1)}°`);
  gauge("g-battery", pids.battery_v == null ? "--" : `${pids.battery_v.toFixed(1)} V`);
  gauge("g-speed", pids.vehicle_speed_kph == null ? "--" : `${pids.vehicle_speed_kph.toFixed(0)}`);
  gauge("g-load", pids.load_pct == null ? "--" : `${pids.load_pct.toFixed(0)}%`);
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
  pills.innerHTML = "";
  (message.dtcs || []).forEach((code) => {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "pill";
    pill.textContent = code;
    pill.addEventListener("click", () => focusCode(code));
    pills.append(pill);
  });
  const link = document.getElementById("obd-link");
  if (link) {
    link.textContent = message.connected === false ? "Adapter reconnecting" : message.scenario || message.source_mode || "live";
  }
}

function focusCode(code) {
  fetch(`/api/dtc/${code}`).then((res) => res.json()).then((info) => {
    lab.applyScene(info.scene_command);
    explode.value = String(Math.round((info.scene_command.explode || 0) * 100));
  });
}

function rememberDiagnosis(payload) {
  if (!payload || seenSnapshots.has(payload.snapshot_id)) return;
  if (payload.snapshot_id != null) seenSnapshots.add(payload.snapshot_id);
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

async function showPart(mesh) {
  activeMesh = mesh;
  const model = assembly.value === "custom" ? body.dataset.model : assembly.value;
  const response = await fetch(`/api/devices/${deviceId}/parts/${encodeURIComponent(mesh)}?model_id=${encodeURIComponent(model)}`);
  const data = await response.json();
  const hotspot = data.hotspot;
  partCard.hidden = false;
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
  const note = (data.maintenance || [])[0];
  const maint = document.createElement("p");
  maint.textContent = note ? `Last note: ${note.note}` : "No maintenance note logged.";
  partBody.append(maint);
  partCard.dataset.page = hotspot && hotspot.manual_page ? String(hotspot.manual_page) : "";
  partCard.dataset.highlight = hotspot && hotspot.spec_query ? hotspot.spec_query : mesh.replaceAll("_", " ");
  const form = hotspotForm;
  form.elements.display_name.value = hotspot ? hotspot.display_name : mesh.replaceAll("_", " ");
  form.elements.subsystem.value = hotspot ? hotspot.subsystem || "" : "";
  form.elements.spec_query.value = hotspot ? hotspot.spec_query || "" : "";
  form.elements.manual_page.value = hotspot && hotspot.manual_page ? hotspot.manual_page : "";
  form.elements.part_number.value = hotspot ? hotspot.part_number || "" : "";
  form.elements.service_interval.value = hotspot ? hotspot.service_interval || "" : "";
  form.elements.dtc_codes.value = hotspot ? (hotspot.dtc_codes || []).join(", ") : "";
}

async function syncManual(message) {
  if (message.action === "close") {
    closeManual(dock);
    return;
  }
  if (!manuals.length) {
    dock.hidden = false;
    dock.textContent = "Upload a service manual to open a page.";
    return;
  }
  if (message.action === "next") manualPage = currentPage() + 1;
  else if (message.action === "prev") manualPage = Math.max(1, currentPage() - 1);
  else if (message.page) manualPage = message.page;
  const manual = manuals[0];
  await openManual(dock, `/api/manuals/${manual.id}/file`, manualPage, message.highlight || "");
}

function handleSocket(message) {
  if (message.type === "telemetry_tick") applyTick(message);
  if (message.type === "dtc_alert") applyTick({ pids: message.pids || {}, dtcs: message.dtcs || [], connected: true });
  if (message.type === "scene_command") {
    lab.applyScene(message);
    if (typeof message.explode === "number") explode.value = String(Math.round(message.explode * 100));
  }
  if (message.type === "ai_diagnosis" && message.diagnosis) {
    rememberDiagnosis(message.diagnosis);
    if (message.diagnosis.scene_command) lab.applyScene(message.diagnosis.scene_command);
  }
  if (message.type === "manual_sync") syncManual(message);
  if (message.type === "voice_state") setVoice(message.state || "idle");
}

function connectSocket() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${protocol}://${location.host}/ws/garage/${deviceId}`);
  socket.addEventListener("message", (event) => {
    handleSocket(JSON.parse(event.data));
  });
  socket.addEventListener("close", () => {
    setTimeout(connectSocket, 1200);
  });
}

async function startTelemetry(scenario) {
  await fetch(`/api/devices/${deviceId}/telemetry/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: "simulator", scenario }),
  });
}

async function sendCommand(text) {
  transcript.textContent = text;
  setVoice("thinking");
  const response = await fetch(`/api/devices/${deviceId}/voice/command`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, play_local: false }),
  });
  const data = await response.json();
  transcript.textContent = data.response_text || data.transcript || text;
  if (data.audio_url) {
    const player = new Audio(data.audio_url);
    player.addEventListener("ended", () => setVoice("idle"));
    player.play().catch(() => setVoice("idle"));
  } else {
    setVoice("idle");
  }
}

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
    const body = new FormData();
    body.append("file", blob, "utterance.webm");
    const response = await fetch(`/api/devices/${deviceId}/voice/transcribe`, { method: "POST", body });
    const data = await response.json();
    pttStream.getTracks().forEach((track) => track.stop());
    if (audioCtx) audioCtx.close();
    analyser = null;
    if (data.transcript) transcript.textContent = data.transcript;
    else transcript.textContent = data.detail || "No transcript. Type the command.";
    if (data.command && data.command.audio_url) {
      const player = new Audio(data.command.audio_url);
      player.play().catch(() => setVoice("idle"));
    }
    if (!data.command) setVoice("idle");
  });
  recorder.start();
}

function endPtt() {
  if (!pttDown) return;
  pttDown = false;
  if (recorder && recorder.state === "recording") recorder.stop();
}

function toggleHud() {
  const on = body.classList.toggle("hud-mode");
  const button = document.getElementById("hud-toggle");
  button.textContent = on ? "Exit T.I.M. HUD" : "Launch T.I.M. HUD";
  window.dispatchEvent(new Event("resize"));
}

explode.addEventListener("input", () => lab.setExplode(Number(explode.value) / 100));
document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => lab.setView(button.dataset.view));
});
document.getElementById("torque-btn").addEventListener("click", () => {
  const on = document.getElementById("torque-btn").dataset.on !== "1";
  document.getElementById("torque-btn").dataset.on = on ? "1" : "0";
  lab.showTorque(on);
  if (on && Number(explode.value) < 35) {
    explode.value = "45";
    lab.setExplode(0.45);
  }
});
assembly.addEventListener("change", () => {
  if (assembly.value === "custom" && body.dataset.custom) {
    lab.loadCustom(`/api/devices/${deviceId}/models3d/${encodeURIComponent(body.dataset.custom)}`);
    return;
  }
  lab.setAssembly(assembly.value);
});
document.getElementById("hud-toggle").addEventListener("click", toggleHud);
document.getElementById("snapshot-btn").addEventListener("click", async () => {
  const response = await fetch(`/api/devices/${deviceId}/telemetry/snapshot`, { method: "POST" });
  if (!response.ok) return;
  const data = await response.json();
  rememberDiagnosis(data);
  if (data.scene_command) lab.applyScene(data.scene_command);
});
document.getElementById("clear-btn").addEventListener("click", async () => {
  await fetch(`/api/devices/${deviceId}/telemetry/clear`, { method: "POST" });
});
document.getElementById("scenario-select").addEventListener("change", async (event) => {
  const scenario = event.target.value;
  const state = await fetch(`/api/devices/${deviceId}/telemetry/state`).then((res) => res.json());
  if (!state.running) await startTelemetry(scenario);
  else {
    await fetch(`/api/devices/${deviceId}/telemetry/scenario`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scenario }),
    });
  }
});
document.getElementById("sim-start").addEventListener("click", () => {
  startTelemetry(document.getElementById("scenario-select").value);
});
document.getElementById("command-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = document.getElementById("command-text");
  if (!input.value.trim()) return;
  sendCommand(input.value.trim());
  input.value = "";
});
document.getElementById("ptt").addEventListener("pointerdown", (event) => {
  event.preventDefault();
  beginPtt();
});
document.getElementById("ptt").addEventListener("pointerup", endPtt);
document.getElementById("ptt").addEventListener("pointerleave", endPtt);
document.getElementById("part-close").addEventListener("click", () => {
  partCard.hidden = true;
});
document.getElementById("open-manual").addEventListener("click", () => {
  const page = Number(partCard.dataset.page || 1);
  syncManual({ action: "open", page, highlight: partCard.dataset.highlight || "" });
});
document.getElementById("edit-hotspot").addEventListener("click", () => {
  hotspotForm.hidden = !hotspotForm.hidden;
});
hotspotForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    model_id: assembly.value === "custom" ? body.dataset.model : assembly.value,
    display_name: hotspotForm.elements.display_name.value,
    subsystem: hotspotForm.elements.subsystem.value,
    spec_query: hotspotForm.elements.spec_query.value,
    manual_page: hotspotForm.elements.manual_page.value ? Number(hotspotForm.elements.manual_page.value) : null,
    part_number: hotspotForm.elements.part_number.value,
    service_interval: hotspotForm.elements.service_interval.value,
    dtc_codes: hotspotForm.elements.dtc_codes.value.split(",").map((item) => item.trim()).filter(Boolean),
  };
  await fetch(`/api/devices/${deviceId}/parts/${encodeURIComponent(activeMesh)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  hotspotForm.hidden = true;
  showPart(activeMesh);
});
document.getElementById("manual-upload").addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = document.getElementById("manual-file").files[0];
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  await fetch(`/api/devices/${deviceId}/manuals`, { method: "POST", body });
  await refreshMeta();
});
document.getElementById("obd-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  await fetch(`/api/devices/${deviceId}/telemetry/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      mode: form.elements.mode.value,
      scenario: document.getElementById("scenario-select").value,
      port: form.elements.port.value || null,
      host: form.elements.host.value || null,
      tcp_port: Number(form.elements.tcp_port.value || 35000),
      baud: Number(form.elements.baud.value || 38400),
    }),
  });
});
canvas.addEventListener("tim-part", (event) => showPart(event.detail.mesh));
canvas.addEventListener("dragover", (event) => event.preventDefault());
canvas.addEventListener("drop", async (event) => {
  event.preventDefault();
  const file = event.dataTransfer.files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`/api/devices/${deviceId}/models3d`, { method: "POST", body: form });
  if (!response.ok) {
    transcript.textContent = "Drop a .glb or .gltf assembly.";
    return;
  }
  const data = await response.json();
  document.body.dataset.custom = data.filename;
  const option = assembly.querySelector('option[value="custom"]') || document.createElement("option");
  option.value = "custom";
  option.textContent = "Uploaded assembly";
  if (!option.parentElement) assembly.append(option);
  assembly.value = "custom";
  await lab.loadCustom(data.url);
});

document.addEventListener("keydown", (event) => {
  if (event.target.matches("input, textarea, select")) return;
  if (event.key === "h" || event.key === "H") {
    event.preventDefault();
    toggleHud();
  }
  if (event.code === "Space" && !event.repeat) {
    event.preventDefault();
    beginPtt();
  }
});
document.addEventListener("keyup", (event) => {
  if (event.code === "Space") endPtt();
});

async function refreshMeta() {
  const payload = await fetch(`/api/devices/${deviceId}`).then((res) => res.json());
  manuals = payload.manuals || [];
  const list = document.getElementById("manual-list");
  list.innerHTML = "";
  manuals.forEach((manual) => {
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.href = `/viewer/${deviceId}?manual_id=${manual.id}&page=1`;
    link.textContent = `${manual.filename} (${manual.page_count} pages)`;
    item.append(link);
    list.append(item);
  });
  const specList = document.getElementById("spec-list");
  specList.innerHTML = "";
  (payload.specs || []).forEach((spec) => {
    const item = document.createElement("li");
    item.textContent = `${spec.name}: ${spec.value} ${spec.unit || ""} ${spec.verified ? "verified" : "unverified"}`;
    if (!spec.verified) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "tactile";
      button.textContent = "Verify";
      button.addEventListener("click", async () => {
        await fetch(`/api/specs/${spec.id}/verify`, { method: "POST" });
        refreshMeta();
      });
      item.append(button);
    }
    specList.append(item);
  });
}

if (body.dataset.custom) {
  const option = document.createElement("option");
  option.value = "custom";
  option.textContent = "Uploaded assembly";
  assembly.append(option);
}
if (body.dataset.model && body.dataset.model !== "custom") {
  assembly.value = body.dataset.model;
  lab.setAssembly(body.dataset.model);
} else if (body.dataset.model === "custom" && body.dataset.custom) {
  assembly.value = "custom";
  lab.loadCustom(`/api/devices/${deviceId}/models3d/${encodeURIComponent(body.dataset.custom)}`);
}

connectSocket();
refreshMeta();
drawWave();
if (body.dataset.hud === "1") {
  if (!body.classList.contains("hud-mode")) toggleHud();
  const select = document.getElementById("scenario-select");
  select.value = "vacuum_leak_p0171";
  startTelemetry("vacuum_leak_p0171");
}
