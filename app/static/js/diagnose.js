/**
 * Telemetry and Interface Module (T.I.M.) — Diagnose workspace.
 *
 * One screen for what the ECU actually reported: stored / pending / permanent
 * codes, the freeze frame that belongs to a code, I/M readiness, and Mode 06
 * on-board monitor results. The module never guesses a repair: every label is
 * either the ECU's own state or an explicit "not supported / not verified".
 *
 * The page controller pushes a payload in through `update(payload)`; the module
 * can also refresh itself from `/api/devices/{id}/diagnostics`.
 *
 * Pure helpers at the top are exported so they can be tested without a DOM.
 */

/* ------------------------------------------------------------- helpers ---- */

const TONE_CLASS = {
  ok: "diag-tone-ok",
  warn: "diag-tone-warn",
  fault: "diag-tone-fault",
  muted: "diag-tone-muted",
  info: "diag-tone-info",
};

const READINESS_LABELS = {
  ready: { text: "Ready", tone: "ok" },
  not_ready: { text: "Not ready", tone: "warn" },
  not_supported: { text: "Not supported", tone: "muted" },
};

const MODE06_LABELS = {
  pass: { text: "Pass", tone: "ok" },
  fail: { text: "Fail", tone: "fault" },
  incomplete: { text: "Incomplete", tone: "muted" },
  unknown: { text: "Unknown", tone: "muted" },
};

/**
 * Chip text and colour for one DTC row.
 *
 * A stored code is only "active" when the ECU says the MIL is on; a stored
 * code without the MIL is still a confirmed history code, not a live fault.
 */
export function codeTone(row) {
  const label = String((row && row.state_label) || "").toLowerCase();
  const inMil = Boolean(row && row.in_mil);
  if (label.includes("permanent")) return { text: "Permanent", tone: "muted" };
  if (label.includes("pending")) return { text: "Pending", tone: "warn" };
  if (label.includes("stored") || label.includes("confirmed")) {
    return inMil
      ? { text: "Active fault (MIL on)", tone: "fault" }
      : { text: "Stored (confirmed)", tone: "warn" };
  }
  return { text: (row && row.state_label) || "Reported", tone: "muted" };
}

/** Chip text and colour for one readiness monitor. */
export function readinessTone(state) {
  const key = String(state || "").toLowerCase();
  return READINESS_LABELS[key] || { text: "Unknown", tone: "muted" };
}

/**
 * Chip text and colour for one Mode 06 row.
 * An untrusted decode never gets a pass/fail colour.
 */
export function mode06Tone(row) {
  if (!row || row.trustworthy === false) return { text: "Unknown", tone: "muted" };
  const key = String(row.result || "").toLowerCase();
  return MODE06_LABELS[key] || { text: "Unknown", tone: "muted" };
}

/** Question for Ask T.I.M. built from the codes and the stated limitations. */
export function buildAskQuestion(payload) {
  const codes = payload && payload.codes ? payload.codes : {};
  const stored = (codes.stored || []).map((row) => row.code);
  const pending = (codes.pending || []).map((row) => row.code);
  const permanent = (codes.permanent || []).map((row) => row.code);
  const parts = [];
  if (stored.length) parts.push(`${stored.join(", ")} stored`);
  if (pending.length) parts.push(`${pending.join(", ")} pending`);
  if (permanent.length) parts.push(`${permanent.join(", ")} permanent`);
  const readiness = payload && payload.readiness ? payload.readiness : null;
  if (readiness && Array.isArray(readiness.monitors)) {
    const notReady = readiness.monitors.filter((row) => row.state === "not_ready").map((row) => row.label);
    if (notReady.length) parts.push(`${notReady.join(", ")} not ready`);
  }
  const limits = (payload && Array.isArray(payload.limitations) ? payload.limitations : []).slice(0, 2);
  const head = parts.length ? parts.join("; ") : "No codes reported";
  const tail = limits.length ? ` Limits: ${limits.join(" ")}` : "";
  return `${head}. What should I check first, and what this scan tool cannot tell me?${tail}`;
}

/** Counts shown in the summary line. */
export function summarise(payload) {
  const codes = (payload && payload.codes) || {};
  const counts = (payload && payload.counts) || {};
  const readiness = (payload && payload.readiness) || {};
  return {
    stored: (codes.stored || []).length || counts.stored || 0,
    pending: (codes.pending || []).length || counts.pending || 0,
    permanent: (codes.permanent || []).length || counts.permanent || 0,
    active: counts.active || 0,
    mil: payload && payload.mil === true ? true : payload && payload.mil === false ? false : null,
    ready: readiness.ready_count || 0,
    notReady: readiness.not_ready_count || 0,
    notSupported: readiness.not_supported_count || 0,
    mode06: (payload && Array.isArray(payload.mode06) ? payload.mode06.length : 0),
    frames: (payload && Array.isArray(payload.freeze_frames) ? payload.freeze_frames.length : 0),
    source: (payload && payload.source && payload.source.kind) || "none",
    // Nothing was read when no session was open: zero codes is not a result.
    codesRead: Boolean(payload && payload.source && payload.source.kind && payload.source.kind !== "none"),
  };
}

/**
 * The summary line, as separate pieces.
 *
 * Exported so the wording can be checked without a DOM. A session that never
 * read the codes says "Codes not read", not "0 stored · 0 pending".
 */
export function summaryBits(payload) {
  const counts = summarise(payload);
  const bits = [counts.mil === null ? "MIL unknown" : counts.mil ? "MIL on" : "MIL off"];
  if (counts.codesRead) {
    bits.push(`${counts.stored} stored`, `${counts.pending} pending`, `${counts.permanent} permanent`);
  } else {
    bits.push("Codes not read");
  }
  bits.push(`${counts.ready} ready / ${counts.notReady} not ready / ${counts.notSupported} not supported`);
  bits.push(`${counts.mode06} Mode 06 rows`);
  bits.push(counts.source === "none" ? "No session" : `Source: ${counts.source}`);
  return bits;
}

export function codesEmptyText(payload) {
  return summarise(payload).codesRead ? "None reported" : "Not read: no session was open.";
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function chip(text, tone) {
  const node = el("span", `diag-chip ${TONE_CLASS[tone] || TONE_CLASS.muted}`, text);
  return node;
}

function formatNumber(value, digits) {
  if (value === null || value === undefined || value === "") return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  const places = Number.isFinite(Number(digits)) ? Number(digits) : 1;
  return number.toFixed(places);
}

function formatLimit(value, unit) {
  if (value === null || value === undefined) return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return `${number}${unit ? ` ${unit}` : ""}`;
}

function secondsAgo(offset) {
  // The ECU reports the offset as a signed number; "before capture" is the
  // magnitude either way.
  const value = Math.abs(Number(offset));
  if (!Number.isFinite(value)) return "";
  if (value < 90) return `${Math.round(value)} s before capture`;
  return `${Math.round(value / 60)} min before capture`;
}

/* ------------------------------------------------------------- factory ---- */

export function createDiagnose({ root, deviceId, fetchJson, onError, onStartTree, onAsk } = {}) {
  if (!root) {
    return {
      update() {},
      refresh() {},
      destroy() {},
      element: null,
    };
  }

  const state = {
    payload: null,
    signature: "",
    selectedCode: null,
    timer: null,
    busy: false,
  };

  const wrap = el("div", "diagnose-workspace");
  const toolbar = el("div", "diag-toolbar");
  const summary = el("p", "diag-summary");
  summary.setAttribute("aria-live", "polite");
  const actions = el("div", "diag-actions");
  const treeButton = el("button", "diag-action", "Start Guided Tree");
  treeButton.type = "button";
  treeButton.dataset.action = "tree";
  const askButton = el("button", "diag-action diag-action-secondary", "Ask T.I.M.");
  askButton.type = "button";
  askButton.dataset.action = "ask";
  actions.append(treeButton, askButton);
  toolbar.append(summary, actions);

  const chips = el("nav", "diag-chips");
  chips.setAttribute("aria-label", "Diagnose sections");
  const sections = el("div", "diag-sections");
  const sectionDefs = [
    ["codes", "Codes"],
    ["freeze", "Freeze frame"],
    ["readiness", "Readiness"],
    ["mode06", "Mode 06"],
  ];
  const sectionNodes = {};
  const chipNodes = {};
  for (const [id, label] of sectionDefs) {
    const chipButton = el("button", "diag-chip-link", label);
    chipButton.type = "button";
    chipButton.dataset.section = id;
    chips.append(chipButton);
    chipNodes[id] = chipButton;
    const section = el("section", "diag-section");
    section.id = `diag-${id}`;
    section.dataset.section = id;
    const heading = el("h2", "diag-heading", label);
    const body = el("div", "diag-body");
    section.append(heading, body);
    sections.append(section);
    sectionNodes[id] = { section, body };
  }

  const limits = el("ul", "diag-limits");
  limits.setAttribute("aria-label", "What this scan could not read");

  wrap.append(toolbar, chips, sections, limits);
  root.append(wrap);

  /* ---------------------------------------------------------- render ---- */

  function renderSummary(payload) {
    summary.textContent = summaryBits(payload).join(" · ");
    const hasStored = (payload && payload.codes && (payload.codes.stored || []).length > 0) || false;
    treeButton.disabled = !hasStored;
    treeButton.title = hasStored
      ? "Open the stored guided test plan for the selected code"
      : "No stored code to guide a tree. Read codes first.";
  }

  function renderCodes(payload) {
    const body = sectionNodes.codes.body;
    body.replaceChildren();
    const codes = (payload && payload.codes) || {};
    const groups = [
      ["stored", "Stored / confirmed", "The ECU confirmed these. A stored code is history until the MIL and the live data agree."],
      ["pending", "Pending", "Seen once, not confirmed yet. They can clear themselves if the next drive passes."],
      ["permanent", "Permanent", "Cannot be cleared by a scan tool. The ECU erases them after its own monitor passes."],
    ];
    for (const [key, title, note] of groups) {
      const rows = Array.isArray(codes[key]) ? codes[key] : [];
      const group = el("div", "diag-group");
      const head = el("div", "diag-group-head");
      head.append(el("h3", "diag-group-title", title), el("span", "diag-count", String(rows.length)));
      group.append(head, el("p", "diag-note", note));
      if (!rows.length) {
        group.append(el("p", "diag-empty", codesEmptyText(payload)));
      } else {
        const list = el("ul", "diag-code-list");
        for (const row of rows) {
          const item = el("li", "diag-code");
          item.dataset.code = row.code || "";
          const button = el("button", "diag-code-main");
          button.type = "button";
          button.dataset.code = row.code || "";
          button.setAttribute("aria-pressed", state.selectedCode === row.code ? "true" : "false");
          const code = el("span", "diag-code-id", row.code || "—");
          const text = el("span", "diag-code-text");
          text.append(el("strong", "diag-code-title", row.title || "Unknown code"));
          if (row.summary) text.append(el("span", "diag-code-summary", row.summary));
          const tone = codeTone(row);
          button.append(code, text, chip(tone.text, tone.tone));
          item.append(button);
          list.append(item);
        }
        group.append(list);
      }
      body.append(group);
    }
  }

  function renderFreeze(payload) {
    const body = sectionNodes.freeze.body;
    body.replaceChildren();
    const frames = (payload && Array.isArray(payload.freeze_frames)) ? payload.freeze_frames : [];
    if (!frames.length) {
      body.append(el("p", "diag-empty", "No freeze frame stored for this vehicle"));
      return;
    }
    for (const frame of frames) {
      const card = el("article", "diag-frame");
      const head = el("div", "diag-frame-head");
      head.append(el("span", "diag-frame-code", frame.code || "—"));
      head.append(el("span", "diag-frame-when", "Captured when the code set"));
      card.append(head);
      if (frame.captured_at_offset_s !== null && frame.captured_at_offset_s !== undefined) {
        card.append(el("p", "diag-note", secondsAgo(frame.captured_at_offset_s)));
      }
      const values = Array.isArray(frame.values) ? frame.values : [];
      if (!values.length) {
        card.append(el("p", "diag-empty", "The ECU stored no readable values in this frame"));
      } else {
        const grid = el("dl", "diag-frame-grid");
        for (const value of values) {
          const row = el("div", "diag-frame-row");
          row.append(el("dt", "diag-frame-label", value.label || value.pid || "Value"));
          const reading = el("dd", "diag-frame-value");
          reading.append(el("span", "diag-frame-number", formatNumber(value.value, value.digits)));
          if (value.unit) reading.append(el("span", "diag-frame-unit", value.unit));
          row.append(reading);
          grid.append(row);
        }
        card.append(grid);
      }
      for (const note of frame.notes || []) {
        card.append(el("p", "diag-note", note));
      }
      body.append(card);
    }
  }

  function renderReadiness(payload) {
    const body = sectionNodes.readiness.body;
    body.replaceChildren();
    const readiness = (payload && payload.readiness) || {};
    const monitors = Array.isArray(readiness.monitors) ? readiness.monitors : [];
    if (!monitors.length) {
      body.append(el("p", "diag-empty", "This vehicle did not report readiness monitors"));
    } else {
      const grid = el("div", "diag-monitors");
      for (const monitor of monitors) {
        const tone = readinessTone(monitor.state);
        const cell = el("div", `diag-monitor ${TONE_CLASS[tone.tone] || ""}`);
        cell.append(el("span", "diag-monitor-label", monitor.label || monitor.id || "Monitor"));
        cell.append(chip(tone.text, tone.tone));
        grid.append(cell);
      }
      body.append(grid);
    }
    if (readiness.summary) body.append(el("p", "diag-note", readiness.summary));
    if (readiness.disclaimer) body.append(el("p", "diag-disclaimer", readiness.disclaimer));
    if (readiness.standard_unknown) {
      body.append(el("p", "diag-note", "The ignition type was not reported, so monitor names use the spark-ignition set."));
    }
  }

  function renderMode06(payload) {
    const body = sectionNodes.mode06.body;
    body.replaceChildren();
    const rows = (payload && Array.isArray(payload.mode06)) ? payload.mode06 : [];
    if (!rows.length) {
      body.append(el("p", "diag-empty", "No Mode 06 results were read from this vehicle"));
      return;
    }
    const scroller = el("div", "diag-table-scroll");
    const table = el("table", "diag-table");
    const thead = el("thead");
    const headRow = el("tr");
    for (const label of ["Monitor / TID", "Value", "Min limit", "Max limit", "Result"]) {
      headRow.append(el("th", "", label));
    }
    thead.append(headRow);
    const tbody = el("tbody");
    for (const row of rows) {
      const tr = el("tr");
      if (row.trustworthy === false) tr.classList.add("diag-row-untrusted");
      const name = el("td", "diag-cell-name");
      name.append(el("span", "diag-cell-title", row.name || `OBDMID ${row.obdmid || "?"}`));
      name.append(el("span", "diag-cell-sub", `MID ${row.obdmid || "?"} · TID ${row.tid || "?"}`));
      if (row.trustworthy === false) name.append(el("span", "diag-cell-warn", "Decoding not verified"));
      tr.append(name);
      const value = el("td", "diag-cell-value");
      value.append(el("span", "diag-cell-number", formatNumber(row.value, 2)));
      if (row.unit) value.append(el("span", "diag-cell-unit", row.unit));
      tr.append(value);
      tr.append(el("td", "", formatLimit(row.min_limit, row.unit)));
      tr.append(el("td", "", formatLimit(row.max_limit, row.unit)));
      const tone = mode06Tone(row);
      const result = el("td", "diag-cell-result");
      result.append(chip(tone.text, tone.tone));
      if (row.near_limit) result.append(chip("Near limit", "warn"));
      tr.append(result);
      tbody.append(tr);
    }
    table.append(thead, tbody);
    scroller.append(table);
    body.append(scroller);
    body.append(el("p", "diag-scroll-hint", "Scroll sideways for the limits"));
    body.append(
      el(
        "p",
        "diag-note",
        "A pass means the ECU's own test result is inside the limit it reported. It is not a prediction about a part.",
      ),
    );
  }

  function renderLimits(payload) {
    limits.replaceChildren();
    const rows = (payload && Array.isArray(payload.limitations)) ? payload.limitations : [];
    const source = payload && payload.source ? payload.source : {};
    const adapter = source.adapter || {};
    const sourceLine = source.kind === "none"
      ? "No adapter session is open: nothing was read from a vehicle."
      : `Source: ${source.kind || "unknown"}${adapter.name ? ` · ${adapter.name}` : ""}${adapter.protocol ? ` · ${adapter.protocol}` : ""}`;
    limits.append(el("li", "diag-limit", sourceLine));
    for (const row of rows) limits.append(el("li", "diag-limit", row));
  }

  function signatureOf(payload) {
    try {
      return JSON.stringify({
        codes: payload && payload.codes,
        mil: payload && payload.mil,
        readiness: payload && payload.readiness,
        frames: payload && payload.freeze_frames,
        mode06: payload && payload.mode06,
        limits: payload && payload.limitations,
        source: payload && payload.source,
      });
    } catch (error) {
      return String(Math.random());
    }
  }

  function update(payload) {
    if (!payload || typeof payload !== "object") return;
    state.payload = payload;
    renderSummary(payload);
    const signature = signatureOf(payload);
    if (signature === state.signature) return;
    state.signature = signature;
    if (!state.selectedCode) {
      const first = payload.codes && (payload.codes.stored || [])[0];
      state.selectedCode = first ? first.code : null;
    }
    renderCodes(payload);
    renderFreeze(payload);
    renderReadiness(payload);
    renderMode06(payload);
    renderLimits(payload);
  }

  async function refresh() {
    if (state.busy || typeof fetchJson !== "function") return;
    state.busy = true;
    try {
      const payload = await fetchJson(`/api/devices/${deviceId}/diagnostics`);
      if (payload) update(payload);
    } catch (error) {
      if (typeof onError === "function") onError(error);
    } finally {
      state.busy = false;
    }
  }

  /* --------------------------------------------------------- events ---- */

  function onChipClick(event) {
    const button = event.target.closest("button[data-section]");
    if (!button) return;
    const target = sectionNodes[button.dataset.section];
    if (!target) return;
    target.section.scrollIntoView({ behavior: "smooth", block: "start" });
    for (const [id, node] of Object.entries(chipNodes)) {
      node.setAttribute("aria-current", id === button.dataset.section ? "true" : "false");
    }
  }

  function onCodeClick(event) {
    const button = event.target.closest("button[data-code]");
    if (!button) return;
    state.selectedCode = button.dataset.code || null;
    for (const node of wrap.querySelectorAll("button[data-code]")) {
      node.setAttribute("aria-pressed", node.dataset.code === state.selectedCode ? "true" : "false");
    }
  }

  function onAction(event) {
    const button = event.target.closest("button[data-action]");
    if (!button || button.disabled) return;
    if (button.dataset.action === "tree") {
      const code = state.selectedCode || (state.payload && state.payload.codes && (state.payload.codes.stored || [])[0]?.code);
      if (!code) return;
      if (typeof onStartTree === "function") onStartTree(code);
      return;
    }
    if (button.dataset.action === "ask") {
      if (typeof onAsk === "function") onAsk({ question: buildAskQuestion(state.payload) });
    }
  }

  function startTimer() {
    stopTimer();
    state.timer = window.setInterval(() => {
      if (document.hidden) return;
      refresh();
    }, 30000);
  }

  function stopTimer() {
    if (state.timer !== null) window.clearInterval(state.timer);
    state.timer = null;
  }

  function onVisibility() {
    if (document.hidden) {
      stopTimer();
    } else {
      startTimer();
      refresh();
    }
  }

  chips.addEventListener("click", onChipClick);
  wrap.addEventListener("click", onCodeClick);
  toolbar.addEventListener("click", onAction);
  document.addEventListener("visibilitychange", onVisibility);
  startTimer();
  refresh();

  function destroy() {
    stopTimer();
    chips.removeEventListener("click", onChipClick);
    wrap.removeEventListener("click", onCodeClick);
    toolbar.removeEventListener("click", onAction);
    document.removeEventListener("visibilitychange", onVisibility);
    wrap.remove();
  }

  return { update, refresh, destroy, element: wrap };
}
