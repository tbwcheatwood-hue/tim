/**
 * Telemetry and Interface Module (T.I.M.) — Bay workspace.
 *
 * Glove-first live view: pinned PID cards with sparklines, a searchable PID
 * picker (pin / unpin, supported vs unsupported), and a four-slot graph grid
 * with drag-and-drop or tap-to-add. The module never opens a socket: the page
 * controller pushes each fresh payload in through `update(payload)`.
 *
 * Pure helpers at the top are exported so they can be tested without a DOM.
 * Everything stateful lives inside `createBay()`, and `destroy()` removes every
 * listener, timer and animation frame it created.
 */

/* ------------------------------------------------------------- helpers ---- */

const STATE_LABELS = {
  live: { text: "Live", tone: "ok" },
  stale: { text: "Stale", tone: "warn" },
  paused: { text: "Paused", tone: "warn" },
  unsupported: { text: "Unsupported", tone: "muted" },
  replay: { text: "Replay", tone: "info" },
  demo: { text: "Demo", tone: "info" },
};

const TONE_CLASS = {
  ok: "bay-tone-ok",
  warn: "bay-tone-warn",
  fault: "bay-tone-fault",
  info: "bay-tone-info",
  muted: "bay-tone-muted",
};

/** Text and colour tone for one freshness state: {text, tone}. */
export function stateLabel(state) {
  const key = String(state || "").toLowerCase();
  const found = STATE_LABELS[key] || { text: "Unknown", tone: "muted" };
  return { text: found.text, tone: found.tone };
}

/** Counts for the toolbar summary and for the page's status line. */
export function summarise(payload) {
  const pids = Array.isArray(payload && payload.pids) ? payload.pids : [];
  const graphs = Array.isArray(payload && payload.graphs) ? payload.graphs : [];
  const summary = {
    total: pids.length,
    pinned: 0,
    live: 0,
    stale: 0,
    paused: 0,
    unsupported: 0,
    empty: 0,
    graphs: 0,
    graphSeries: 0,
    source: (payload && payload.source) || "none",
    adapter: (payload && payload.adapter && payload.adapter.state) || "disconnected",
  };
  for (const pid of pids) {
    if (pid.pinned) summary.pinned += 1;
    const state = String(pid.state || "").toLowerCase();
    if (state === "live" || state === "demo" || state === "replay") {
      if (pid.value === null || pid.value === undefined) summary.empty += 1;
      else summary.live += 1;
    } else if (state === "stale") summary.stale += 1;
    else if (state === "paused") summary.paused += 1;
    else if (state === "unsupported") summary.unsupported += 1;
  }
  graphs.forEach((slot) => {
    const series = Array.isArray(slot) ? slot.filter(Boolean) : [];
    if (series.length) summary.graphs += 1;
    summary.graphSeries += series.length;
  });
  return summary;
}

function isNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

/** Formats a reading; a missing value is an em dash, never a zero. */
export function formatValue(pid) {
  if (!pid || pid.value === null || pid.value === undefined || pid.value === "") return "—";
  const raw = Number(pid.value);
  if (!Number.isFinite(raw)) return "—";
  const digits = Number.isInteger(pid.digits) ? Math.max(0, Math.min(3, pid.digits)) : 0;
  return raw.toFixed(digits);
}

/** "just now" / "12 s ago" / "3 min ago" for the last-sample line. */
export function relativeTime(stamp, now = Date.now()) {
  if (!stamp) return "no sample";
  const parsed = typeof stamp === "number" ? stamp : Date.parse(stamp);
  if (!Number.isFinite(parsed)) return "no sample";
  const seconds = Math.max(0, Math.round((now - parsed) / 1000));
  if (seconds < 2) return "just now";
  if (seconds < 90) return `${seconds} s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 90) return `${minutes} min ago`;
  return `${Math.round(minutes / 60)} h ago`;
}

const GRAPH_COLORS = ["#8bc34a", "#b388ff", "#4fc3f7", "#ffb300"];

function emptySlots(payload) {
  const slots = [[], [], [], []];
  const given = Array.isArray(payload && payload.graphs) ? payload.graphs : [];
  for (let index = 0; index < 4; index += 1) {
    const row = Array.isArray(given[index]) ? given[index] : [];
    slots[index] = row.filter((pid) => typeof pid === "string" && pid).slice(0, 4);
  }
  return slots;
}

function pidMap(payload) {
  const map = new Map();
  for (const pid of (payload && payload.pids) || []) {
    map.set(pid.key, pid);
  }
  return map;
}

/** Signature of the rendered structure: a change means a rebuild is needed. */
function structureSignature(payload) {
  const pinned = ((payload && payload.pids) || [])
    .filter((pid) => pid.pinned)
    .map((pid) => pid.key)
    .sort()
    .join(",");
  const graphs = emptySlots(payload)
    .map((slot) => slot.join("+"))
    .join("|");
  return `${pinned}::${graphs}`;
}

/* ----------------------------------------------------------- the module ---- */

/**
 * Builds the Bay workspace inside `root`.
 * options: {root, deviceId, fetchJson, onError, onOpenHud}
 */
export function createBay(options = {}) {
  const root = options.root;
  const deviceId = options.deviceId;
  const onError = typeof options.onError === "function" ? options.onError : () => {};
  const onOpenHud = typeof options.onOpenHud === "function" ? options.onOpenHud : null;

  if (!root) {
    return {
      update() {},
      render() {},
      destroy() {},
      openHud() {},
    };
  }

  const fetchJson = typeof options.fetchJson === "function"
    ? options.fetchJson
    : async (path, init) => {
        const response = await fetch(path, init);
        const text = await response.text();
        return { ok: response.ok, status: response.status, data: text ? JSON.parse(text) : null };
      };

  const state = {
    payload: null,
    signature: "",
    history: new Map(), // pid -> [{t, v}]
    slots: [[], [], [], []],
    isolated: null,
    pickerOpen: false,
    search: "",
    showUnsupported: false,
    visible: true,
    now: Date.now(),
    pending: new Set(),
  };

  const cards = new Map(); // pid key -> DOM handles
  let raf = null;
  let frameTimer = null;
  let observer = null;
  // The picker list is rebuilt at most once a second: at 8 Hz a full rebuild
  // would fight the search box and the scroll position.
  let lastPickerRender = 0;

  /* ------------------------------------------------------------ build ---- */

  const wrap = document.createElement("div");
  wrap.className = "bay-workspace";

  const toolbar = document.createElement("div");
  toolbar.className = "bay-toolbar";

  const pickerButton = document.createElement("button");
  pickerButton.type = "button";
  pickerButton.className = "bay-btn bay-picker-toggle";
  pickerButton.textContent = "PIDs";
  pickerButton.setAttribute("aria-expanded", "false");
  pickerButton.setAttribute("aria-controls", "bay-picker");

  const toolbarNote = document.createElement("span");
  toolbarNote.className = "bay-toolbar-note";
  toolbarNote.setAttribute("role", "status");

  toolbar.append(pickerButton, toolbarNote);

  const cardsHost = document.createElement("div");
  cardsHost.className = "bay-cards";
  cardsHost.setAttribute("role", "list");

  const emptyNote = document.createElement("p");
  emptyNote.className = "bay-empty";
  emptyNote.textContent = "No PID is pinned yet. Open PIDs and pin the signals you watch.";

  const picker = document.createElement("section");
  picker.className = "bay-picker";
  picker.id = "bay-picker";
  picker.hidden = true;
  picker.setAttribute("aria-label", "PID picker");

  const pickerHead = document.createElement("div");
  pickerHead.className = "bay-picker-head";

  const searchInput = document.createElement("input");
  searchInput.type = "search";
  searchInput.className = "bay-search";
  searchInput.placeholder = "Find a PID or unit";
  searchInput.setAttribute("aria-label", "Search PIDs");

  const unsupportedToggle = document.createElement("button");
  unsupportedToggle.type = "button";
  unsupportedToggle.className = "bay-btn bay-unsupported-toggle";
  unsupportedToggle.textContent = "Show unsupported";
  unsupportedToggle.setAttribute("aria-pressed", "false");

  pickerHead.append(searchInput, unsupportedToggle);

  const pickerList = document.createElement("div");
  pickerList.className = "bay-picker-list";
  picker.append(pickerHead, pickerList);

  const graphsHost = document.createElement("section");
  graphsHost.className = "bay-graphs";
  graphsHost.setAttribute("aria-label", "Graph slots");

  const graphSlots = [];
  for (let index = 0; index < 4; index += 1) {
    const slot = document.createElement("div");
    slot.className = "bay-slot";
    slot.dataset.slot = String(index);
    slot.tabIndex = 0;
    slot.setAttribute("role", "group");
    slot.setAttribute("aria-label", `Graph ${index + 1}`);

    const head = document.createElement("div");
    head.className = "bay-slot-head";

    const title = document.createElement("span");
    title.className = "bay-slot-title";
    title.textContent = `Graph ${index + 1}`;

    const isolate = document.createElement("button");
    isolate.type = "button";
    isolate.className = "bay-btn bay-slot-isolate";
    isolate.dataset.action = "isolate";
    isolate.dataset.slot = String(index);
    isolate.textContent = "Isolate";
    isolate.setAttribute("aria-pressed", "false");

    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "bay-btn bay-slot-clear";
    clear.dataset.action = "clear";
    clear.dataset.slot = String(index);
    clear.textContent = "Clear";

    head.append(title, isolate, clear);

    const canvas = document.createElement("canvas");
    canvas.className = "bay-slot-canvas";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `Graph ${index + 1} is empty`);

    const legend = document.createElement("div");
    legend.className = "bay-legend";

    const hint = document.createElement("p");
    hint.className = "bay-slot-hint";
    hint.textContent = "Drag a pinned card here, or use Add to graph in the PID list.";

    slot.append(head, canvas, legend, hint);
    graphsHost.append(slot);
    graphSlots.push({ slot, canvas, legend, hint, title, isolate });
  }

  wrap.append(toolbar, cardsHost, emptyNote, picker, graphsHost);
  root.append(wrap);

  /* -------------------------------------------------------- rendering ---- */

  function makeBadge(stateName) {
    const badge = document.createElement("span");
    const label = stateLabel(stateName);
    badge.className = `bay-badge ${TONE_CLASS[label.tone] || TONE_CLASS.muted}`;
    badge.textContent = label.text;
    badge.setAttribute("aria-live", "polite");
    return badge;
  }

  function buildCard(pid) {
    const article = document.createElement("article");
    article.className = "bay-card";
    article.dataset.pid = pid.key;
    article.setAttribute("role", "button");
    article.tabIndex = 0;
    article.draggable = true;
    article.setAttribute("aria-pressed", pid.paused ? "true" : "false");
    article.setAttribute("aria-label", `${pid.label}. Tap to pause or resume polling.`);

    const top = document.createElement("div");
    top.className = "bay-card-top";

    const title = document.createElement("span");
    title.className = "bay-card-title";
    title.textContent = pid.label || pid.key;

    const badge = makeBadge(pid.state);
    top.append(title, badge);

    const value = document.createElement("div");
    value.className = "bay-card-value";
    value.textContent = formatValue(pid);

    const unit = document.createElement("span");
    unit.className = "bay-card-unit";
    unit.textContent = pid.unit || "";

    const valueRow = document.createElement("div");
    valueRow.className = "bay-card-valuerow";
    valueRow.append(value, unit);

    const canvas = document.createElement("canvas");
    canvas.className = "bay-spark";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", `${pid.label} trend`);

    const stats = document.createElement("dl");
    stats.className = "bay-card-stats";
    const cells = {};
    for (const key of ["min", "max", "last"]) {
      const label = document.createElement("dt");
      label.textContent = key === "last" ? "Latest" : key === "min" ? "Min" : "Max";
      const cell = document.createElement("dd");
      cell.textContent = "—";
      stats.append(label, cell);
      cells[key] = cell;
    }

    const foot = document.createElement("div");
    foot.className = "bay-card-foot";

    const age = document.createElement("span");
    age.className = "bay-card-age";

    const actions = document.createElement("span");
    actions.className = "bay-card-actions";

    const pinButton = document.createElement("button");
    pinButton.type = "button";
    pinButton.className = "bay-btn bay-card-pin";
    pinButton.dataset.action = "unpin";
    pinButton.dataset.pid = pid.key;
    pinButton.textContent = "Unpin";

    actions.append(pinButton);
    foot.append(age, actions);

    article.append(top, valueRow, canvas, stats, foot);
    return { article, badge, value, unit, canvas, cells, age, pinButton };
  }

  function rebuildCards(payload) {
    cards.clear();
    cardsHost.replaceChildren();
    const pinned = (payload.pids || []).filter((pid) => pid.pinned);
    for (const pid of pinned) {
      if (String(pid.state) === "unsupported") continue;
      const built = buildCard(pid);
      cardsHost.append(built.article);
      cards.set(pid.key, built);
    }
    emptyNote.hidden = pinned.length > 0;
    // Say what to do next: connect an adapter, or pin a signal.
    emptyNote.textContent =
      state.payload && state.payload.source === "none"
        ? "No adapter connected. Use the adapter button in the status strip to open an ELM327."
        : "No PID is pinned yet. Open PIDs and pin the signals you watch.";
  }

  function updateCard(pid) {
    const card = cards.get(pid.key);
    if (!card) return;
    card.value.textContent = formatValue(pid);
    card.unit.textContent = pid.unit || "";
    const label = stateLabel(pid.state);
    card.badge.className = `bay-badge ${TONE_CLASS[label.tone] || TONE_CLASS.muted}`;
    card.badge.textContent = label.text;
    card.article.setAttribute("aria-pressed", pid.paused ? "true" : "false");
    card.article.classList.toggle("is-paused", Boolean(pid.paused));
    card.cells.min.textContent = isNumber(pid.min) ? formatValue({ value: pid.min, digits: pid.digits }) : "—";
    card.cells.max.textContent = isNumber(pid.max) ? formatValue({ value: pid.max, digits: pid.digits }) : "—";
    card.cells.last.textContent = isNumber(pid.value) ? formatValue(pid) : "—";
    card.age.textContent = relativeTime(pid.last_ts, state.now);
    card.canvas.setAttribute(
      "aria-label",
      `${pid.label}: ${formatValue(pid)} ${pid.unit || ""} (${label.text})`,
    );
  }

  function renderPicker(payload) {
    if (!state.pickerOpen) return;
    lastPickerRender = Date.now();
    const query = state.search.trim().toLowerCase();
    const groups = new Map();
    for (const pid of payload.pids || []) {
      const unsupported = String(pid.state) === "unsupported" || pid.supported === false;
      if (unsupported && !state.showUnsupported) continue;
      if (query) {
        const hay = `${pid.label} ${pid.key} ${pid.unit || ""}`.toLowerCase();
        if (!hay.includes(query)) continue;
      }
      const group = pid.group || "other";
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(pid);
    }
    pickerList.replaceChildren();
    if (!groups.size) {
      const note = document.createElement("p");
      note.className = "bay-empty";
      note.textContent = "No PID matches that search.";
      pickerList.append(note);
      return;
    }
    for (const [group, rows] of groups) {
      const heading = document.createElement("h3");
      heading.className = "bay-picker-group";
      heading.textContent = group;
      pickerList.append(heading);
      for (const pid of rows) {
        pickerList.append(pickerRow(pid));
      }
    }
  }

  function pickerRow(pid) {
    const row = document.createElement("div");
    row.className = "bay-picker-row";
    const unsupported = String(pid.state) === "unsupported" || pid.supported === false;
    if (unsupported) row.classList.add("is-unsupported");

    const name = document.createElement("span");
    name.className = "bay-picker-name";
    name.textContent = `${pid.label || pid.key}${pid.unit ? ` · ${pid.unit}` : ""}`;

    const badge = makeBadge(unsupported ? "unsupported" : pid.state);
    const actions = document.createElement("span");
    actions.className = "bay-picker-actions";

    if (!unsupported) {
      const pin = document.createElement("button");
      pin.type = "button";
      pin.className = "bay-btn bay-picker-pin";
      pin.dataset.action = pid.pinned ? "unpin" : "pin";
      pin.dataset.pid = pid.key;
      pin.setAttribute("aria-pressed", pid.pinned ? "true" : "false");
      pin.textContent = pid.pinned ? "Unpin" : "Pin";

      const graph = document.createElement("button");
      graph.type = "button";
      graph.className = "bay-btn bay-picker-graph";
      graph.dataset.action = "graph";
      graph.dataset.pid = pid.key;
      graph.textContent = "Add to graph";

      actions.append(pin, graph);
    }

    row.append(name, badge, actions);
    return row;
  }

  function renderSlots() {
    for (let index = 0; index < 4; index += 1) {
      const view = graphSlots[index];
      const pids = state.slots[index] || [];
      view.slot.classList.toggle("is-empty", pids.length === 0);
      view.slot.classList.toggle("is-isolated", state.isolated === index);
      view.isolate.setAttribute("aria-pressed", state.isolated === index ? "true" : "false");
      view.isolate.textContent = state.isolated === index ? "Restore" : "Isolate";
      view.hint.hidden = pids.length > 0;
      view.legend.replaceChildren();
      pids.forEach((key, seriesIndex) => {
        const pid = (state.payload && pidMap(state.payload).get(key)) || { key, label: key };
        const chip = document.createElement("span");
        chip.className = "bay-chip";
        chip.dataset.series = String(seriesIndex);
        const swatch = document.createElement("i");
        swatch.className = "bay-chip-swatch";
        swatch.style.background = GRAPH_COLORS[seriesIndex];
        const text = document.createElement("span");
        text.textContent = `${pid.label || key} ${pid.unit || ""}`.trim();
        const read = document.createElement("strong");
        read.textContent = formatValue(pid);
        chip.append(swatch, text, read);
        view.legend.append(chip);
      });
      const names = pids
        .map((key) => {
          const pid = (state.payload && pidMap(state.payload).get(key)) || { label: key };
          return pid.label || key;
        })
        .join(", ");
      view.canvas.setAttribute("aria-label", names ? `Graph ${index + 1}: ${names}` : `Graph ${index + 1} is empty`);
    }
    graphsHost.classList.toggle("is-isolated", state.isolated !== null);
  }

  function render(payload) {
    if (!payload) return;
    state.payload = payload;
    state.slots = emptySlots(payload);
    state.signature = structureSignature(payload);
    const summary = summarise(payload);
    toolbarNote.textContent = `${summary.live} live · ${summary.paused} paused · ${summary.stale} stale · ${summary.unsupported} unsupported`;
    // Four empty boxes are clutter: the grid appears once there is something
    // to plot, or once a card could be dragged into it.
    graphsHost.hidden = summary.pinned === 0 && summary.graphSeries === 0;
    graphsHost.style.display = graphsHost.hidden ? "none" : "";
    pickerButton.setAttribute("aria-expanded", state.pickerOpen ? "true" : "false");
    picker.hidden = !state.pickerOpen;
    pickerButton.textContent = state.pickerOpen ? "Close PID list" : "PIDs";
    unsupportedToggle.setAttribute("aria-pressed", state.showUnsupported ? "true" : "false");
    rebuildCards(payload);
    for (const pid of payload.pids || []) {
      if (pid.pinned) updateCard(pid);
    }
    renderPicker(payload);
    renderSlots();
    scheduleDraw();
  }

  function appendHistory(payload, at) {
    const pids = pidMap(payload);
    const wanted = new Set();
    for (const pid of payload.pids || []) {
      if (pid.pinned) wanted.add(pid.key);
    }
    state.slots.forEach((slot) => slot.forEach((key) => wanted.add(key)));
    for (const key of wanted) {
      const pid = pids.get(key);
      if (!pid) continue;
      const list = state.history.get(key) || [];
      if (isNumber(pid.value)) list.push({ t: at, v: Number(pid.value) });
      else list.push({ t: at, v: null });
      while (list.length > 120) list.shift();
      state.history.set(key, list);
    }
  }

  function update(payload) {
    if (!payload) return;
    const at = Date.now();
    state.now = at;
    appendHistory(payload, at);
    const signature = structureSignature(payload);
    if (!state.payload || signature !== state.signature) {
      render(payload);
      return;
    }
    state.payload = payload;
    state.slots = emptySlots(payload);
    const summary = summarise(payload);
    toolbarNote.textContent = `${summary.live} live · ${summary.paused} paused · ${summary.stale} stale · ${summary.unsupported} unsupported`;
    // Four empty boxes are clutter: the grid appears once there is something
    // to plot, or once a card could be dragged into it.
    graphsHost.hidden = summary.pinned === 0 && summary.graphSeries === 0;
    graphsHost.style.display = graphsHost.hidden ? "none" : "";
    for (const pid of payload.pids || []) {
      if (pid.pinned) updateCard(pid);
    }
    if (state.pickerOpen && at - lastPickerRender > 1000) {
      lastPickerRender = at;
      renderPicker(payload);
    }
    renderSlots();
    scheduleDraw();
  }

  /* ------------------------------------------------------------ drawing ---- */

  function sizeCanvas(canvas) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(1, Math.round(canvas.clientWidth));
    const height = Math.max(1, Math.round(canvas.clientHeight));
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, width, height };
  }

  function drawSpark(canvas, points, digits) {
    if (!canvas || !canvas.clientWidth) return;
    const { ctx, width, height } = sizeCanvas(canvas);
    ctx.clearRect(0, 0, width, height);
    const values = points.map((point) => point.v).filter((value) => isNumber(value));
    if (values.length < 2) return;
    let min = Math.min(...values);
    let max = Math.max(...values);
    const pad = (max - min) * 0.12 || Math.max(0.5, Math.abs(max) * 0.05);
    min -= pad;
    max += pad;
    const span = max - min || 1;
    const stepX = width / Math.max(1, points.length - 1);
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = "rgba(139,195,74,0.95)";
    ctx.beginPath();
    let open = false;
    points.forEach((point, index) => {
      const x = index * stepX;
      if (!isNumber(point.v)) {
        open = false;
        return;
      }
      const y = height - ((point.v - min) / span) * height;
      if (!open) {
        ctx.moveTo(x, y);
        open = true;
      } else {
        ctx.lineTo(x, y);
      }
    });
    ctx.stroke();
    const last = values[values.length - 1];
    ctx.fillStyle = "rgba(139,195,74,0.18)";
    ctx.fillRect(0, 0, width, height);
    void digits;
    void last;
  }

  function drawSlot(index) {
    const view = graphSlots[index];
    const canvas = view.canvas;
    if (!canvas || !canvas.clientWidth) return;
    const { ctx, width, height } = sizeCanvas(canvas);
    ctx.clearRect(0, 0, width, height);
    const series = (state.slots[index] || []).map((key) => ({
      key,
      points: state.history.get(key) || [],
    }));
    const all = series.flatMap((item) => item.points.map((point) => point.v)).filter((value) => isNumber(value));
    if (!all.length) return;
    let min = Math.min(...all);
    let max = Math.max(...all);
    const pad = (max - min) * 0.1 || Math.max(0.5, Math.abs(max) * 0.05);
    min -= pad;
    max += pad;
    const span = max - min || 1;
    ctx.strokeStyle = "rgba(154,163,173,0.35)";
    ctx.lineWidth = 1;
    for (let line = 1; line < 4; line += 1) {
      const y = (height / 4) * line;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }
    series.forEach((item, seriesIndex) => {
      if (item.points.length < 2) return;
      ctx.strokeStyle = GRAPH_COLORS[seriesIndex];
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      const stepX = width / Math.max(1, item.points.length - 1);
      let open = false;
      item.points.forEach((point, pointIndex) => {
        if (!isNumber(point.v)) {
          open = false;
          return;
        }
        const x = pointIndex * stepX;
        const y = height - ((point.v - min) / span) * height;
        if (!open) {
          ctx.moveTo(x, y);
          open = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
    });
  }

  function draw() {
    raf = null;
    if (!state.visible || document.hidden || !state.payload) return;
    for (const [key, card] of cards) {
      drawSpark(card.canvas, state.history.get(key) || [], 0);
    }
    for (let index = 0; index < 4; index += 1) drawSlot(index);
  }

  function scheduleDraw() {
    if (raf !== null) return;
    raf = window.requestAnimationFrame(draw);
  }

  /* ---------------------------------------------------------- actions ---- */

  async function postPid(key, body) {
    if (!deviceId || state.pending.has(key)) return;
    state.pending.add(key);
    try {
      const result = await fetchJson(`/api/devices/${deviceId}/pids/${encodeURIComponent(key)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      if (result && result.ok && result.data) update(result.data);
      else if (result && result.status) onError(`PID update failed (${result.status})`);
    } catch (error) {
      onError("PID update failed");
    } finally {
      state.pending.delete(key);
    }
  }

  async function setGraph(slotIndex, pids) {
    const row = Array.isArray(pids) ? pids.slice(0, 4) : [];
    const previous = state.slots[slotIndex] || [];
    const removed = previous.filter((key) => !row.includes(key));
    for (const key of removed) {
      await postPid(key, { graph_slot: null });
    }
    for (const key of row) {
      await postPid(key, { graph_slot: slotIndex });
    }
  }

  function addToGraph(key) {
    const unsupportedPid = (state.payload && pidMap(state.payload).get(key)) || null;
    if (unsupportedPid && (unsupportedPid.supported === false || unsupportedPid.state === "unsupported")) {
      onError("That PID is not supported by this vehicle.");
      return;
    }
    let target = state.slots.findIndex((slot) => slot.length > 0 && slot.length < 4 && !slot.includes(key));
    if (target === -1) target = state.slots.findIndex((slot) => slot.length === 0);
    if (target === -1) {
      onError("Every graph is full. Clear a slot first.");
      return;
    }
    setGraph(target, [...state.slots[target], key]);
  }

  function findCardPid(target) {
    const card = target.closest && target.closest(".bay-card");
    return card ? card.dataset.pid : null;
  }

  function onClick(event) {
    const actionEl = event.target.closest("[data-action]");
    if (actionEl) {
      const action = actionEl.dataset.action;
      const pid = actionEl.dataset.pid;
      if (action === "pin") postPid(pid, { pinned: true });
      else if (action === "unpin") postPid(pid, { pinned: false });
      else if (action === "graph") addToGraph(pid);
      else if (action === "isolate") {
        const slot = Number(actionEl.dataset.slot);
        state.isolated = state.isolated === slot ? null : slot;
        renderSlots();
      } else if (action === "clear") {
        const slot = Number(actionEl.dataset.slot);
        setGraph(slot, []);
      }
      return;
    }
    const card = event.target.closest(".bay-card");
    if (card) {
      const pid = (pidMap(state.payload) || new Map()).get(card.dataset.pid) || {};
      postPid(card.dataset.pid, { paused: !pid.paused });
    }
  }

  function onKeyDown(event) {
    if (event.key !== "Enter" && event.key !== " ") return;
    const card = event.target.closest && event.target.closest(".bay-card");
    if (!card || event.target !== card) return;
    event.preventDefault();
    const pid = (pidMap(state.payload) || new Map()).get(card.dataset.pid) || {};
    postPid(card.dataset.pid, { paused: !pid.paused });
  }

  function onPickerToggle() {
    state.pickerOpen = !state.pickerOpen;
    render(state.payload || { pids: [], graphs: [] });
  }

  function onSearch(event) {
    state.search = event.target.value || "";
    renderPicker(state.payload || { pids: [] });
  }

  function onUnsupportedToggle() {
    state.showUnsupported = !state.showUnsupported;
    unsupportedToggle.setAttribute("aria-pressed", state.showUnsupported ? "true" : "false");
    unsupportedToggle.textContent = state.showUnsupported ? "Hide unsupported" : "Show unsupported";
    renderPicker(state.payload || { pids: [] });
  }

  function onDragStart(event) {
    const card = event.target.closest && event.target.closest(".bay-card");
    if (!card) return;
    event.dataTransfer.setData("text/plain", card.dataset.pid);
    event.dataTransfer.effectAllowed = "copy";
    card.classList.add("is-dragging");
  }

  function onDragEnd(event) {
    const card = event.target.closest && event.target.closest(".bay-card");
    if (card) card.classList.remove("is-dragging");
  }

  function onDragOver(event) {
    const slot = event.target.closest && event.target.closest(".bay-slot");
    if (!slot) return;
    event.preventDefault();
    slot.classList.add("is-target");
  }

  function onDragLeave(event) {
    const slot = event.target.closest && event.target.closest(".bay-slot");
    if (slot && !slot.contains(event.relatedTarget)) slot.classList.remove("is-target");
  }

  function onDrop(event) {
    const slot = event.target.closest && event.target.closest(".bay-slot");
    if (!slot) return;
    event.preventDefault();
    slot.classList.remove("is-target");
    const pid = event.dataTransfer.getData("text/plain");
    if (!pid) return;
    const index = Number(slot.dataset.slot);
    const current = state.slots[index] || [];
    if (current.includes(pid)) return;
    if (current.length >= 4) {
      onError(`Graph ${index + 1} already holds four signals.`);
      return;
    }
    setGraph(index, [...current, pid]);
  }

  wrap.addEventListener("click", onClick);
  wrap.addEventListener("keydown", onKeyDown);
  wrap.addEventListener("dragstart", onDragStart);
  wrap.addEventListener("dragend", onDragEnd);
  pickerButton.addEventListener("click", onPickerToggle);
  searchInput.addEventListener("input", onSearch);
  unsupportedToggle.addEventListener("click", onUnsupportedToggle);
  graphsHost.addEventListener("dragover", onDragOver);
  graphsHost.addEventListener("dragleave", onDragLeave);
  graphsHost.addEventListener("drop", onDrop);

  if ("IntersectionObserver" in window) {
    observer = new IntersectionObserver((entries) => {
      for (const entry of entries) state.visible = entry.isIntersecting;
      if (state.visible) scheduleDraw();
    }, { threshold: 0.05 });
    observer.observe(wrap);
  }

  // Relative ages tick without a sample, so a paused card never looks live.
  frameTimer = window.setInterval(() => {
    if (!state.payload || document.hidden) return;
    state.now = Date.now();
    for (const pid of state.payload.pids || []) {
      if (pid.pinned) updateCard(pid);
    }
  }, 1000);

  function destroy() {
    wrap.removeEventListener("click", onClick);
    wrap.removeEventListener("keydown", onKeyDown);
    wrap.removeEventListener("dragstart", onDragStart);
    wrap.removeEventListener("dragend", onDragEnd);
    pickerButton.removeEventListener("click", onPickerToggle);
    searchInput.removeEventListener("input", onSearch);
    unsupportedToggle.removeEventListener("click", onUnsupportedToggle);
    graphsHost.removeEventListener("dragover", onDragOver);
    graphsHost.removeEventListener("dragleave", onDragLeave);
    graphsHost.removeEventListener("drop", onDrop);
    if (observer) observer.disconnect();
    if (frameTimer !== null) window.clearInterval(frameTimer);
    frameTimer = null;
    if (raf !== null) window.cancelAnimationFrame(raf);
    raf = null;
    cards.clear();
    state.history.clear();
    wrap.remove();
  }

  return { update, render, destroy, element: wrap };
}
