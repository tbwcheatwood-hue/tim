/**
 * Telemetry and Interface Module (T.I.M.) — Vehicle & Logs workspace.
 *
 * Identification (manual first, optional VIN decode), the vehicle switcher,
 * the recordings list and session replay. Nothing here talks to the adapter:
 * the page controller supplies `fetchJson` and `onSwitchDevice`, and the
 * module only reads and writes the vehicle profile plus replay controls.
 *
 * The pure helpers at the top are exported so they can be tested without a
 * DOM. `destroy()` removes every listener, timer and node this module made.
 */

/* ------------------------------------------------------------- helpers ---- */

const VIN_PATTERN = /\b[A-HJ-NPR-Z0-9]{17}\b/gi;

/** First three and last four characters: enough to tell two cars apart. */
export function redactVin(vin) {
  const value = String(vin || "").trim().toUpperCase();
  if (!value) return "";
  if (value.length <= 7) return "•".repeat(value.length);
  return `${value.slice(0, 3)}…${value.slice(-4)}`;
}

/** Replaces any full VIN inside free text with its redacted form. */
export function redactText(text) {
  return String(text || "").replace(VIN_PATTERN, (match) => redactVin(match));
}

/** Normalises a vPIC decode into the five fields the form can use. */
export function decodeSuggestion(decoded) {
  if (!decoded || typeof decoded !== "object") {
    return { year: "", make: "", model: "", engine: "", note: "" };
  }
  const text = (value) => (value === null || value === undefined ? "" : String(value).trim());
  return {
    year: text(decoded.year),
    make: text(decoded.make),
    model: text(decoded.model),
    engine: text(decoded.engine),
    note: text(decoded.note),
  };
}

/** One line that describes the replay state for the badge and the button row. */
export function replayLabel(status) {
  if (!status || typeof status !== "object") return "Not replaying";
  if (status.active) {
    const position = Number(status.position_s ?? status.position ?? 0);
    const duration = Number(status.duration_s ?? status.duration ?? 0);
    const speed = Number(status.speed_multiplier || 1);
    const state = status.paused ? "Replay paused" : "Replaying";
    const span = duration > 0 ? `${position.toFixed(1)} s / ${duration.toFixed(1)} s` : `${position.toFixed(1)} s`;
    return `${state} · ${span} · ${speed}x`;
  }
  if (status.finished) return "Replay finished";
  return "Not replaying";
}

function stamp(value) {
  const text = String(value || "").trim();
  if (!text) return "—";
  const parsed = new Date(text);
  if (Number.isNaN(parsed.getTime())) return text;
  return parsed.toLocaleString();
}

function seconds(value) {
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return "—";
  if (number < 60) return `${number.toFixed(1)} s`;
  const minutes = Math.floor(number / 60);
  const rest = Math.round(number % 60);
  return `${minutes} min ${rest} s`;
}

/* -------------------------------------------------------------- module ---- */

export function createVehicle({ root, deviceId, fetchJson, onError, onSwitchDevice } = {}) {
  if (!root || typeof root.appendChild !== "function") {
    return {
      refresh: async () => {},
      destroy: () => {},
      element: null,
    };
  }

  const controller = new AbortController();
  const signal = controller.signal;
  const state = {
    deviceId: String(deviceId || ""),
    devices: [],
    vehicle: {},
    recordings: [],
    replay: null,
    showFullVin: false,
    suggestion: null,
    busy: false,
    message: "",
    tone: "info",
    // Add-vehicle flow: the form works with no VIN at all, and a decoded VIN
    // only fills the form after an explicit review step.
    addOpen: false,
    addBusy: false,
    addSuggestion: null,
    add: {
      nickname: "",
      year: "",
      make: "",
      model: "",
      engine_code: "",
      fuel_type: "petrol",
      vin: "",
    },
  };
  let replayTimer = null;
  let mounted = false;

  const nodes = {};

  /* ---------------------------------------------------------- plumbing ---- */

  function report(error, fallback) {
    // A reply that lands after destroy() is not this workspace's news.
    if (!mounted) return;
    const text = fallback || (error && error.message) || "Something went wrong.";
    if (typeof onError === "function") onError(error);
    setMessage(text, "fault");
  }

  async function request(path, options) {
    if (typeof fetchJson !== "function") throw new Error("No request helper was supplied");
    // Every request carries this module's abort signal, so a reply that arrives
    // after the page moved cannot write into a workspace that is gone.
    const opts = { ...(options || {}) };
    if (!opts.signal) opts.signal = signal;
    const result = await fetchJson(path, opts);
    if (!mounted) throw new DOMException("The workspace was closed", "AbortError");
    // Accept either the raw payload or a {ok, status, data} envelope.
    if (result && typeof result === "object" && "ok" in result && "data" in result) {
      if (!result.ok) {
        const detail = (result.data && (result.data.detail || result.data.message)) || `Request failed (${result.status})`;
        throw new Error(detail);
      }
      return result.data;
    }
    return result;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function button(label, className, onClick) {
    const node = el("button", `veh-button ${className || ""}`.trim(), label);
    node.type = "button";
    node.addEventListener("click", onClick, { signal });
    return node;
  }

  function setMessage(text, tone) {
    state.message = redactText(text || "");
    state.tone = tone || "info";
    if (!nodes.message) return;
    nodes.message.textContent = state.message;
    nodes.message.dataset.tone = state.tone;
  }

  function field(labelText, name, options = {}) {
    const wrap = el("label", "veh-field");
    wrap.append(el("span", "veh-field-label", labelText));
    const input = document.createElement("input");
    input.type = options.type || "text";
    input.name = name;
    input.autocomplete = "off";
    input.inputMode = options.inputMode || "text";
    if (options.placeholder) input.placeholder = options.placeholder;
    if (options.maxLength) input.maxLength = options.maxLength;
    input.addEventListener("input", () => {
      state.vehicle = { ...state.vehicle, [name]: input.value };
    }, { signal });
    wrap.append(input);
    nodes[`field_${name}`] = input;
    return wrap;
  }

  function emptyAdd() {
    return {
      nickname: "",
      year: "",
      make: "",
      model: "",
      engine_code: "",
      fuel_type: "petrol",
      vin: "",
    };
  }

  function addInput(labelText, name, options = {}) {
    const wrap = el("label", "veh-field");
    wrap.append(el("span", "veh-field-label", labelText));
    const input = document.createElement("input");
    input.type = options.type || "text";
    input.name = name;
    input.autocomplete = "off";
    input.inputMode = options.inputMode || "text";
    if (options.placeholder) input.placeholder = options.placeholder;
    if (options.maxLength) input.maxLength = options.maxLength;
    input.addEventListener("input", () => updateAdd(name, input.value), { signal });
    wrap.append(input);
    nodes[`add_${name}`] = input;
    return wrap;
  }

  function fuelField() {
    const wrap = el("label", "veh-field");
    wrap.append(el("span", "veh-field-label", "Fuel type"));
    const select = document.createElement("select");
    select.name = "fuel_type";
    [
      ["petrol", "Petrol"],
      ["diesel", "Diesel"],
      ["hybrid", "Hybrid"],
      ["electric", "Electric"],
      ["other", "Other"],
    ].forEach(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      select.append(option);
    });
    select.value = state.add.fuel_type || "petrol";
    select.addEventListener("change", () => updateAdd("fuel_type", select.value), { signal });
    nodes.add_fuel_type = select;
    wrap.append(select);
    return wrap;
  }

  /** Readable label for a new vehicle: identity first, nickname as fallback. */
  function addName(add) {
    const identity = [add.year, add.make, add.model]
      .map((value) => String(value || "").trim())
      .filter(Boolean)
      .join(" ");
    return identity || String(add.nickname || "").trim() || "New vehicle";
  }

  function updateAdd(name, value) {
    state.add = { ...state.add, [name]: value };
    renderAddSaveState();
  }

  function renderAddInputs() {
    ["nickname", "year", "make", "model", "engine_code", "vin"].forEach((name) => {
      const input = nodes[`add_${name}`];
      if (!input) return;
      input.value = state.add[name] === null || state.add[name] === undefined ? "" : String(state.add[name]);
    });
    if (nodes.add_fuel_type) nodes.add_fuel_type.value = state.add.fuel_type || "petrol";
  }

  /**
   * The create button is primary once there is something to save, and a VIN
   * decode only counts after the review step; typed details always count.
   */
  function renderAddSaveState() {
    if (!nodes.addSave) return;
    const add = state.add;
    const typed = Boolean(
      String(add.nickname || "").trim() ||
        String(add.year || "").trim() ||
        String(add.make || "").trim() ||
        String(add.model || "").trim(),
    );
    const reviewed = Boolean(state.addSuggestion && state.addSuggestion.applied);
    nodes.addSave.disabled = state.addBusy || !(typed || reviewed);
    nodes.addSave.classList.toggle("veh-primary", typed || reviewed);
    nodes.addSave.classList.toggle("veh-secondary", !(typed || reviewed));
  }

  /* ------------------------------------------------------------- build ---- */

  function build() {
    root.textContent = "";
    root.classList.add("vehicle-workspace");

    const header = el("div", "veh-header");
    header.append(el("h2", "veh-title", "Vehicle & Logs"));
    nodes.message = el("p", "veh-message", "");
    nodes.message.setAttribute("role", "status");
    nodes.message.setAttribute("aria-live", "polite");
    header.append(nodes.message);
    root.append(header);

    /* Add vehicle ------------------------------------------------------- */
    // The big target sits directly under the title, so it is visible without
    // scrolling on a phone or a shop tablet.
    nodes.addBar = el("div", "veh-actions veh-add-bar");
    nodes.addButton = button("+ Add Vehicle", "veh-primary veh-add-button", () => setAddOpen(!state.addOpen));
    nodes.addButton.setAttribute("aria-expanded", "false");
    nodes.addButton.setAttribute("aria-controls", "veh-add-panel");
    nodes.addButton.style.minHeight = "56px";
    nodes.addButton.style.width = "100%";
    nodes.addButton.style.fontSize = "1.05rem";
    nodes.addBar.append(nodes.addButton);
    root.append(nodes.addBar);

    nodes.addPanel = el("section", "veh-card veh-add-panel");
    nodes.addPanel.id = "veh-add-panel";
    nodes.addPanel.hidden = true;
    nodes.addPanel.append(el("h3", "veh-card-title", "Add vehicle"));
    nodes.addPanel.append(
      el(
        "p",
        "veh-hint",
        "Type the details yourself. A VIN is optional: a VIN decode is a suggestion, not proof of what the car supports.",
      ),
    );

    const addGrid = el("div", "veh-grid");
    addGrid.append(
      addInput("Nickname", "nickname", { placeholder: "Daily driver" }),
      addInput("Year", "year", { inputMode: "numeric", maxLength: 4 }),
      addInput("Make", "make", { placeholder: "Honda" }),
      addInput("Model", "model", { placeholder: "CR-V" }),
      addInput("Engine code", "engine_code", { placeholder: "B20B" }),
      fuelField(),
    );
    nodes.addPanel.append(addGrid);

    const addVinRow = el("div", "veh-row veh-vin-row");
    const addVinField = addInput("VIN (optional)", "vin", { maxLength: 17, placeholder: "17 characters" });
    addVinField.classList.add("veh-vin-field");
    addVinRow.append(addVinField);
    nodes.addDecode = button("Look up with NHTSA vPIC", "veh-secondary", () => decodeAddVin());
    addVinRow.append(nodes.addDecode);
    nodes.addPanel.append(addVinRow);

    nodes.addReview = el("div", "veh-suggestion");
    nodes.addReview.hidden = true;
    nodes.addPanel.append(nodes.addReview);

    const addActions = el("div", "veh-actions");
    nodes.addSave = button("Create vehicle", "veh-secondary", () => saveAdd());
    nodes.addSave.disabled = true;
    nodes.addCancel = button("Cancel", "veh-secondary", () => setAddOpen(false));
    addActions.append(nodes.addSave, nodes.addCancel);
    nodes.addPanel.append(addActions);
    nodes.addPanel.append(
      el(
        "p",
        "veh-note",
        "A VIN match does not establish ECU or calibration compatibility. Each vehicle keeps its own adapters, signals, manuals, logs and tune revisions.",
      ),
    );
    root.append(nodes.addPanel);

    /* Switcher ---------------------------------------------------------- */
    const switchCard = el("section", "veh-card");
    switchCard.append(el("h3", "veh-card-title", "Vehicle"));
    const switchRow = el("div", "veh-row");
    const switchLabel = el("label", "veh-field");
    switchLabel.append(el("span", "veh-field-label", "Switch vehicle"));
    nodes.switcher = document.createElement("select");
    nodes.switcher.name = "device";
    nodes.switcher.addEventListener("change", () => {
      const next = nodes.switcher.value;
      if (!next || next === state.deviceId) return;
      if (typeof onSwitchDevice === "function") onSwitchDevice(Number(next));
    }, { signal });
    switchLabel.append(nodes.switcher);
    switchRow.append(switchLabel);
    switchCard.append(switchRow);
    root.append(switchCard);

    /* Identification ---------------------------------------------------- */
    const idCard = el("section", "veh-card");
    idCard.append(el("h3", "veh-card-title", "Identification"));
    idCard.append(el("p", "veh-hint", "Type the details yourself. A VIN decode is a suggestion, not proof of what the car supports."));
    const grid = el("div", "veh-grid");
    grid.append(
      field("Year", "year", { inputMode: "numeric", maxLength: 4 }),
      field("Make", "make", { placeholder: "Honda" }),
      field("Model", "model", { placeholder: "CR-V" }),
      field("Engine code", "engine_code", { placeholder: "B20B" }),
    );
    idCard.append(grid);

    const vinRow = el("div", "veh-row veh-vin-row");
    const vinField = field("VIN", "vin", { maxLength: 17, placeholder: "17 characters, optional" });
    vinField.classList.add("veh-vin-field");
    vinRow.append(vinField);
    nodes.vinToggle = button("Show full VIN", "veh-secondary", () => {
      state.showFullVin = !state.showFullVin;
      renderVin();
    });
    vinRow.append(nodes.vinToggle);
    idCard.append(vinRow);

    const actions = el("div", "veh-actions");
    nodes.save = button("Save vehicle", "veh-primary", () => saveVehicle());
    nodes.decode = button("Decode VIN with NHTSA vPIC", "veh-secondary", () => decodeVin());
    actions.append(nodes.save, nodes.decode);
    idCard.append(actions);

    nodes.suggestion = el("div", "veh-suggestion");
    nodes.suggestion.hidden = true;
    idCard.append(nodes.suggestion);
    idCard.append(el("p", "veh-note", "A VIN decode never proves that an OEM PID, a trim-specific part or a procedure is supported. Confirm the profile before using manufacturer-specific data."));
    root.append(idCard);

    /* Recordings -------------------------------------------------------- */
    const logCard = el("section", "veh-card");
    logCard.append(el("h3", "veh-card-title", "Recordings & replay"));
    logCard.append(el("p", "veh-hint", "Replay replaces the live view. Recorded gaps stay gaps: nothing is filled in."));
    nodes.replayBadge = el("p", "veh-badge", "Not replaying");
    nodes.replayBadge.setAttribute("role", "status");
    nodes.replayBadge.setAttribute("aria-live", "polite");
    logCard.append(nodes.replayBadge);
    nodes.replayControls = el("div", "veh-row veh-replay-controls");
    nodes.replayControls.hidden = true;
    logCard.append(nodes.replayControls);
    nodes.recordings = el("div", "veh-recordings");
    logCard.append(nodes.recordings);
    root.append(logCard);

    mounted = true;
  }

  /* ------------------------------------------------------------ render ---- */

  function renderSwitcher() {
    if (!nodes.switcher) return;
    nodes.switcher.textContent = "";
    const list = state.devices.length ? state.devices : [{ id: state.deviceId, name: "This vehicle" }];
    list.forEach((device) => {
      const option = document.createElement("option");
      option.value = String(device.id);
      const name = String(device.name || `Vehicle ${device.id}`);
      const label = [device.year, device.make, device.model].filter(Boolean).join(" ");
      // The name usually already holds the identity: do not print it twice.
      option.textContent = label && !name.includes(label) ? `${name} — ${label}` : name;
      if (String(device.id) === state.deviceId) option.selected = true;
      nodes.switcher.append(option);
    });
  }

  function renderVin() {
    const input = nodes.field_vin;
    if (!input) return;
    const vin = String(state.vehicle.vin || "");
    input.value = state.showFullVin ? vin : redactVin(vin);
    input.readOnly = !state.showFullVin;
    if (nodes.vinToggle) {
      nodes.vinToggle.textContent = state.showFullVin ? "Hide VIN" : "Show full VIN";
      nodes.vinToggle.setAttribute("aria-pressed", state.showFullVin ? "true" : "false");
    }
  }

  function renderVehicle() {
    ["year", "make", "model", "engine_code"].forEach((name) => {
      const input = nodes[`field_${name}`];
      if (!input) return;
      const value = state.vehicle[name];
      input.value = value === null || value === undefined ? "" : String(value);
    });
    renderVin();
  }

  function renderSuggestion() {
    if (!nodes.suggestion) return;
    nodes.suggestion.textContent = "";
    const suggestion = state.suggestion;
    if (!suggestion) {
      nodes.suggestion.hidden = true;
      return;
    }
    nodes.suggestion.hidden = false;
    nodes.suggestion.append(el("p", "veh-suggestion-title", "vPIC suggestion"));
    const list = el("dl", "veh-suggestion-list");
    [
      ["Year", suggestion.year],
      ["Make", suggestion.make],
      ["Model", suggestion.model],
      ["Engine", suggestion.engine],
    ].forEach(([label, value]) => {
      if (!value) return;
      list.append(el("dt", null, label), el("dd", null, value));
    });
    nodes.suggestion.append(list);
    if (suggestion.note) nodes.suggestion.append(el("p", "veh-note", suggestion.note));
    nodes.suggestion.append(
      button("Use these values", "veh-primary", () => {
        state.vehicle = {
          ...state.vehicle,
          year: suggestion.year || state.vehicle.year,
          make: suggestion.make || state.vehicle.make,
          model: suggestion.model || state.vehicle.model,
          engine_code: suggestion.engine || state.vehicle.engine_code,
        };
        renderVehicle();
        setMessage("Suggestion copied into the form. Save to keep it.", "info");
      }),
    );
  }

  function renderReplay() {
    const status = state.replay || {};
    if (nodes.replayBadge) {
      nodes.replayBadge.textContent = replayLabel(status);
      nodes.replayBadge.dataset.active = status.active ? "true" : "false";
    }
    if (!nodes.replayControls) return;
    nodes.replayControls.textContent = "";
    nodes.replayControls.hidden = !status.active;
    if (!status.active) return;
    nodes.replayControls.append(
      button(status.paused ? "Resume" : "Pause", "veh-secondary", () => controlReplay(status.paused ? "resume" : "pause")),
      button("Stop replay", "veh-danger", () => controlReplay("stop")),
    );
  }

  function renderRecordings() {
    if (!nodes.recordings) return;
    nodes.recordings.textContent = "";
    if (!state.recordings.length) {
      nodes.recordings.append(el("p", "veh-empty", "No recordings yet. Use the record button in the status strip."));
      return;
    }
    state.recordings.forEach((recording) => {
      const row = el("article", "veh-recording");
      const head = el("div", "veh-recording-head");
      head.append(el("strong", null, stamp(recording.started_at)));
      head.append(el("span", "veh-recording-meta", `${seconds(recording.duration_s)} · ${Number(recording.sample_count || 0)} samples`));
      row.append(head);
      if (recording.notes) row.append(el("p", "veh-recording-notes", redactText(recording.notes)));
      const actions = el("div", "veh-row veh-recording-actions");
      actions.append(button("Replay", "veh-secondary", () => startReplay(recording.id)));
      actions.append(button("Delete", "veh-danger", () => deleteRecording(recording)));
      row.append(actions);
      nodes.recordings.append(row);
    });
  }

  function renderAddReview() {
    if (!nodes.addReview) return;
    nodes.addReview.textContent = "";
    const suggestion = state.addSuggestion;
    if (!suggestion) {
      nodes.addReview.hidden = true;
      return;
    }
    nodes.addReview.hidden = false;
    nodes.addReview.append(el("p", "veh-suggestion-title", "Check these values"));
    const list = el("dl", "veh-suggestion-list");
    [
      ["Year", suggestion.year],
      ["Make", suggestion.make],
      ["Model", suggestion.model],
      ["Engine", suggestion.engine],
    ].forEach(([label, value]) => {
      if (!value) return;
      list.append(el("dt", null, label), el("dd", null, value));
    });
    nodes.addReview.append(list);
    if (suggestion.note) nodes.addReview.append(el("p", "veh-note", suggestion.note));
    nodes.addReview.append(
      el(
        "p",
        "veh-note",
        "A VIN match does not prove ECU or calibration compatibility. Review the values, then create the vehicle.",
      ),
    );
    const row = el("div", "veh-row");
    row.append(
      button("Use these values", "veh-primary", () => applyAddSuggestion()),
      button("Discard", "veh-secondary", () => discardAddSuggestion()),
    );
    nodes.addReview.append(row);
  }

  function renderAddPanel() {
    if (!nodes.addPanel) return;
    nodes.addPanel.hidden = !state.addOpen;
    if (nodes.addButton) {
      nodes.addButton.setAttribute("aria-expanded", state.addOpen ? "true" : "false");
      nodes.addButton.textContent = state.addOpen ? "Close add vehicle" : "+ Add Vehicle";
    }
    renderAddSaveState();
  }

  function renderAll() {
    renderSwitcher();
    renderVehicle();
    renderSuggestion();
    renderReplay();
    renderRecordings();
    renderAddPanel();
    renderAddReview();
    renderAddSaveState();
  }

  /* ------------------------------------------------------------ actions ---- */

  async function loadDevices() {
    try {
      const devices = await request("/api/devices");
      if (!mounted) return;
      state.devices = Array.isArray(devices) ? devices : [];
    } catch (error) {
      if (!mounted) return;
      state.devices = [];
    }
    if (!mounted) return;
    renderSwitcher();
  }

  async function loadVehicle() {
    try {
      const vehicle = await request(`/api/devices/${state.deviceId}/vehicle`);
      if (!mounted) return;
      state.vehicle = vehicle && typeof vehicle === "object" ? vehicle : {};
    } catch (error) {
      if (!mounted) return;
      state.vehicle = {};
      report(error, "The vehicle profile could not be loaded.");
    }
    if (!mounted) return;
    renderVehicle();
  }

  async function loadRecordings() {
    try {
      const payload = await request(`/api/devices/${state.deviceId}/telemetry/recordings`);
      if (!mounted) return;
      state.recordings = (payload && payload.recordings) || [];
    } catch (error) {
      if (!mounted) return;
      state.recordings = [];
    }
    if (!mounted) return;
    renderRecordings();
  }

  async function loadReplay() {
    try {
      const replay = await request(`/api/devices/${state.deviceId}/telemetry/replay`);
      if (!mounted) return;
      state.replay = replay;
    } catch (error) {
      if (!mounted) return;
      state.replay = null;
    }
    if (!mounted) return;
    renderReplay();
    scheduleReplayPoll();
  }

  function scheduleReplayPoll() {
    if (replayTimer) {
      clearTimeout(replayTimer);
      replayTimer = null;
    }
    if (!mounted) return;
    // Only a running replay is polled. An idle workspace does not keep a timer
    // alive: nothing here needs to ask the server again until a replay starts.
    if (!(state.replay && state.replay.active)) return;
    replayTimer = setTimeout(async () => {
      replayTimer = null;
      if (!mounted) return;
      await loadReplay();
    }, 2000);
  }

  async function saveVehicle() {
    if (state.busy) return;
    state.busy = true;
    nodes.save.disabled = true;
    try {
      const body = {
        year: state.vehicle.year === "" || state.vehicle.year === undefined ? null : Number(state.vehicle.year) || null,
        make: state.vehicle.make || null,
        model: state.vehicle.model || null,
        engine_code: state.vehicle.engine_code || null,
        vin: String(state.vehicle.vin || "").trim().toUpperCase() || null,
      };
      const saved = await request(`/api/devices/${state.deviceId}/vehicle`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      state.vehicle = saved && typeof saved === "object" ? saved : state.vehicle;
      renderVehicle();
      setMessage("Vehicle saved.", "ok");
    } catch (error) {
      report(error, "The vehicle could not be saved.");
    } finally {
      state.busy = false;
      nodes.save.disabled = false;
    }
  }

  async function decodeVin() {
    const vin = String(state.vehicle.vin || "").trim().toUpperCase();
    if (vin.length !== 17) {
      setMessage("A VIN has 17 characters. Type it first, or keep the manual details.", "warn");
      return;
    }
    if (state.busy) return;
    state.busy = true;
    nodes.decode.disabled = true;
    setMessage("Asking NHTSA vPIC…", "info");
    try {
      const payload = await request("/api/vin/decode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ vin }),
      });
      if (!payload || !payload.ok || !payload.decoded) {
        state.suggestion = null;
        renderSuggestion();
        setMessage((payload && payload.note) || "The VIN could not be decoded. Manual entry still works.", "warn");
        return;
      }
      state.suggestion = decodeSuggestion(payload.decoded);
      renderSuggestion();
      setMessage(payload.note || "Decoded. Check the values before you save them.", "info");
    } catch (error) {
      state.suggestion = null;
      renderSuggestion();
      report(error, "The VIN lookup failed. Manual entry still works.");
    } finally {
      state.busy = false;
      nodes.decode.disabled = false;
    }
  }

  function setAddOpen(open) {
    state.addOpen = Boolean(open);
    if (!state.addOpen) {
      state.addSuggestion = null;
      renderAddReview();
    }
    renderAddPanel();
    if (state.addOpen && nodes.add_nickname) nodes.add_nickname.focus();
  }

  function applyAddSuggestion() {
    const suggestion = state.addSuggestion;
    if (!suggestion) return;
    // Only fill what the user has not typed: a decode never overwrites a
    // hand-entered detail.
    const next = { ...state.add };
    if (!String(next.year || "").trim() && suggestion.year) next.year = suggestion.year;
    if (!String(next.make || "").trim() && suggestion.make) next.make = suggestion.make;
    if (!String(next.model || "").trim() && suggestion.model) next.model = suggestion.model;
    if (!String(next.engine_code || "").trim() && suggestion.engine) next.engine_code = suggestion.engine;
    state.add = next;
    state.addSuggestion = { ...suggestion, applied: true };
    state.addOpen = true;
    renderAddInputs();
    renderAddReview();
    renderAddPanel();
    setMessage("Values copied into the form. Check them, then create the vehicle.", "info");
  }

  function discardAddSuggestion() {
    state.addSuggestion = null;
    renderAddReview();
    renderAddPanel();
    setMessage("Suggestion discarded. Manual entry still works.", "info");
  }

  async function decodeAddVin() {
    const vin = String(state.add.vin || "").trim().toUpperCase();
    if (vin.length !== 17) {
      setMessage("A VIN has 17 characters. Type it first, or keep the manual details.", "warn");
      return;
    }
    if (state.addBusy) return;
    state.addBusy = true;
    if (nodes.addDecode) nodes.addDecode.disabled = true;
    setMessage("Asking NHTSA vPIC…", "info");
    try {
      const payload = await request("/api/vin/decode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ vin }),
      });
      if (!payload || !payload.ok || !payload.decoded) {
        state.addSuggestion = null;
        renderAddReview();
        renderAddPanel();
        setMessage((payload && payload.note) || "The VIN could not be decoded. Manual entry still works.", "warn");
        return;
      }
      state.addSuggestion = decodeSuggestion(payload.decoded);
      state.addSuggestion.note = payload.note || state.addSuggestion.note;
      renderAddReview();
      setMessage(payload.note || "Review the decoded values before you create the vehicle.", "info");
    } catch (error) {
      state.addSuggestion = null;
      renderAddReview();
      report(error, "The VIN lookup failed. Manual entry still works.");
    } finally {
      state.addBusy = false;
      if (nodes.addDecode) nodes.addDecode.disabled = false;
    }
  }

  async function saveAdd() {
    if (state.addBusy) return;
    const add = state.add;
    const name = addName(add);
    state.addBusy = true;
    if (nodes.addSave) nodes.addSave.disabled = true;
    setMessage("Creating the vehicle…", "info");
    try {
      const body = {
        name,
        kind: "vehicle",
        nickname: String(add.nickname || "").trim() || null,
        year: String(add.year || "").trim() ? Number(add.year) || null : null,
        make: String(add.make || "").trim() || null,
        model: String(add.model || "").trim() || null,
        engine_code: String(add.engine_code || "").trim() || null,
        fuel_type: add.fuel_type || "petrol",
      };
      const created = await request("/api/devices", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!created || !created.id) throw new Error("The vehicle was created without an id.");
      state.devices = [...state.devices.filter((device) => Number(device.id) !== Number(created.id)), created];
      renderSwitcher();
      state.add = emptyAdd();
      state.addSuggestion = null;
      renderAddInputs();
      renderAddReview();
      setAddOpen(false);
      setMessage(`${created.nickname || created.name} added. Its logs, manuals and maps stay separate.`, "ok");
      if (typeof onSwitchDevice === "function") onSwitchDevice(Number(created.id));
    } catch (error) {
      report(error, "The vehicle could not be created.");
      renderAddSaveState();
    } finally {
      state.addBusy = false;
      renderAddSaveState();
    }
  }

  async function startReplay(sessionId) {
    try {
      state.replay = await request(`/api/devices/${state.deviceId}/telemetry/replay`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: Number(sessionId), speed_multiplier: 1 }),
      });
      renderReplay();
      scheduleReplayPoll();
      setMessage("Replay started. The live view is replaced until you stop it.", "info");
    } catch (error) {
      report(error, "That recording could not be replayed.");
    }
  }

  async function deleteRecording(recording) {
    if (!recording || state.busy) return;
    const when = stamp(recording.started_at);
    const count = Number(recording.sample_count || 0);
    const ask = `Delete the recording from ${when}? ${count} samples are removed and cannot be restored.`;
    if (typeof window !== "undefined" && typeof window.confirm === "function" && !window.confirm(ask)) return;
    state.busy = true;
    let stopped = false;
    try {
      const active = state.replay && state.replay.active && Number(state.replay.session_id) === Number(recording.id);
      if (active) {
        // A replay reads its samples from the row that is about to vanish.
        state.replay = await request(`/api/devices/${state.deviceId}/telemetry/replay/control`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "stop" }),
        });
        renderReplay();
        scheduleReplayPoll();
        stopped = true;
      }
      await request(`/api/devices/${state.deviceId}/telemetry/recordings/${recording.id}`, { method: "DELETE" });
      await loadRecordings();
      await loadReplay();
      setMessage(
        stopped
          ? `Deleted the recording from ${when}. Replay stopped first.`
          : `Deleted the recording from ${when}.`,
        "ok",
      );
    } catch (error) {
      // Keep the server's own words: "recording not found" is useful news.
      setMessage((error && error.message) || "That recording could not be deleted.", "fault");
      if (typeof onError === "function") onError(error);
    } finally {
      state.busy = false;
    }
  }

  async function controlReplay(action) {
    try {
      state.replay = await request(`/api/devices/${state.deviceId}/telemetry/replay/control`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }),
      });
      renderReplay();
      scheduleReplayPoll();
      if (action === "stop") setMessage("Replay stopped.", "info");
    } catch (error) {
      report(error, "The replay control did not answer.");
    }
  }

  /* --------------------------------------------------------------- api ---- */

  async function refresh() {
    if (!mounted) return;
    await Promise.all([loadDevices(), loadVehicle(), loadRecordings(), loadReplay()]);
  }

  function destroy() {
    mounted = false;
    controller.abort();
    if (replayTimer) {
      clearTimeout(replayTimer);
      replayTimer = null;
    }
    root.textContent = "";
    root.classList.remove("vehicle-workspace");
  }

  build();
  refresh();

  return { refresh, destroy, element: root };
}
