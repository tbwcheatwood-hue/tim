/**
 * Telemetry and Interface Module (T.I.M.) — Fuel Map Lab.
 *
 * A review bench for a fuel table: import a baseline map and its calibration
 * definition, import a CSV log from the same vehicle, analyse the log against
 * the table, generate a draft revision with the deterministic engine on the
 * server, then accept, reject and undo single cells before exporting a diff.
 *
 * The baseline is never edited here. The draft is a separate revision with a
 * full evidence trail. Nothing in this module writes to a vehicle: every call
 * is a read or a local file import, and the copy says so.
 *
 * Pure helpers at the top are exported so they can be tested without a DOM.
 */

/* ------------------------------------------------------------- helpers ---- */

/** A number for display, or an em dash when the cell has no value. */
export function formatValue(value, digits = 2) {
  const number = Number(value);
  if (value === null || value === undefined || !Number.isFinite(number)) return "—";
  return number.toFixed(digits);
}

/**
 * Colour and label for one cell's recorded sample count.
 * ok = enough samples to propose a change, low = some data but too thin,
 * none = no log coverage at all.
 */
export function coverageTone(count, minSamples = 12) {
  const samples = Number(count) || 0;
  const floor = Number(minSamples) || 0;
  if (samples <= 0) return { tone: "none", label: "0 samples" };
  if (samples < floor) return { tone: "low", label: `${samples} samples` };
  return { tone: "ok", label: `${samples} samples` };
}

/** Signed percentage change between two cell values. */
export function deltaLabel(oldValue, newValue) {
  const before = Number(oldValue);
  const after = Number(newValue);
  if (!Number.isFinite(before) || !Number.isFinite(after) || before === 0) return "—";
  const pct = ((after - before) / Math.abs(before)) * 100;
  if (Math.abs(pct) < 0.05) return "0.0%";
  const sign = pct > 0 ? "+" : "−";
  return `${sign}${Math.abs(pct).toFixed(1)}%`;
}

function signedDelta(oldValue, newValue) {
  const before = Number(oldValue);
  const after = Number(newValue);
  if (!Number.isFinite(before) || !Number.isFinite(after) || before === 0) return 0;
  return ((after - before) / Math.abs(before)) * 100;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function button(label, className, onClick) {
  const node = el("button", className, label);
  node.type = "button";
  if (onClick) node.addEventListener("click", onClick);
  return node;
}

function rowsOf(cells) {
  return Array.isArray(cells) && Array.isArray(cells[0]) ? cells.length : 0;
}

function colsOf(cells) {
  return Array.isArray(cells) && Array.isArray(cells[0]) ? cells[0].length : 0;
}

function rangeOf(cells) {
  let min = Infinity;
  let max = -Infinity;
  for (const row of cells || []) {
    for (const value of row || []) {
      const number = Number(value);
      if (!Number.isFinite(number)) continue;
      if (number < min) min = number;
      if (number > max) max = number;
    }
  }
  if (!Number.isFinite(min) || !Number.isFinite(max)) return { min: 0, max: 1 };
  if (max - min < 1e-6) return { min: min - 1, max: max + 1 };
  return { min, max };
}

function heatColor(value, min, max) {
  const span = max - min;
  const ratio = span > 0 ? Math.max(0, Math.min(1, (Number(value) - min) / span)) : 0.5;
  // Slate for lean, amber for rich: colour is a second signal, never the only one.
  const hue = 205 - ratio * 170;
  const light = 24 + ratio * 22;
  return `hsl(${hue.toFixed(0)} 46% ${light.toFixed(0)}%)`;
}

const MAP_FORMAT_DOC = [
  "{",
  '  "format": "tim-fuel-map/1",',
  '  "calibration_id": "37820-P2A-A01",',
  '  "ecu": "P2A",',
  '  "units": "ms",',
  '  "value": "injector pulse width",',
  '  "rpm_bins": [800, 1200, 1600, 2000, 2400, 2800, 3200, 3600],',
  '  "load_bins": [10, 20, 30, 40, 50, 60, 70, 80],',
  '  "cells": [[12.1, 12.0, "..."], ["..."]],',
  '  "limits": { "min": 1.0, "max": 24.0, "max_delta_pct": 5, "min_samples": 12 }',
  "}",
  "",
  "cells has one row per load bin and one column per rpm bin.",
  "The file is read once and then kept as an immutable baseline.",
].join("\n");

const LOG_FORMAT_DOC = [
  "rpm,load_pct,stft_pct,ltft_pct",
  "1850,42,-3.1,4.4",
  "1860,44,-2.8,4.1",
  "",
  "One header row. rpm and load_pct place each sample in a table cell.",
  "stft_pct and ltft_pct are the fuel trims used as evidence.",
  "Extra columns are kept but not used by the analysis.",
].join("\n");

const DISCLAIMER =
  "This draft is a review document, not a tune. A qualified tuner must check it against the " +
  "calibration and the vehicle before anything is written. Nothing here is written to the ECU, " +
  "and a draft is not a substitute for a tuner. Do not infer a map from OBD-II fuel trims alone.";

/* -------------------------------------------------------------- module ---- */

export function createFuelMap({ root, deviceId, fetchJson, onError } = {}) {
  if (!root || typeof root.appendChild !== "function") {
    return { refresh: async () => {}, destroy: () => {}, element: null };
  }

  const state = {
    deviceId: String(deviceId || ""),
    maps: [],
    map: null,
    logs: [],
    revisions: [],
    analysis: null,
    revision: null,
    exportDoc: null,
    view: "grid",
    busy: false,
    message: "",
    tone: "info",
    name: "",
  };
  let destroyed = false;
  let mounted = false;
  const nodes = {};
  const cleanup = [];

  function on(node, type, handler) {
    if (!node) return;
    node.addEventListener(type, handler);
    cleanup.push(() => node.removeEventListener(type, handler));
  }

  function report(error, fallback) {
    const text = fallback || (error && error.message ? error.message : String(error || "Something went wrong"));
    state.message = text;
    state.tone = "warn";
    if (onError) onError(error);
    paintMessage();
  }

  async function api(path, options) {
    try {
      return await fetchJson(path, options || {});
    } catch (error) {
      report(error);
      return null;
    }
  }

  /* ------------------------------------------------------------ mounts ---- */

  function build() {
    if (mounted) return;
    mounted = true;
    const wrap = el("section", "fm-shell");
    wrap.setAttribute("aria-label", "Fuel Map Lab");

    const head = el("header", "fm-head");
    head.append(el("h2", "fm-title", "Fuel map lab"));
    head.append(
      el(
        "p",
        "fm-sub",
        "Import a baseline table and a log from this vehicle, review the proposed cells, then export a diff for a tuner.",
      ),
    );
    const guards = el("ul", "fm-guards");
    ["No ECU writes", "Not a substitute for a tuner", "Do not infer a map from OBD-II trims alone"].forEach((text) => {
      guards.append(el("li", null, text));
    });
    head.append(guards);
    wrap.append(head);

    nodes.message = el("p", "fm-message");
    nodes.message.setAttribute("role", "status");
    nodes.message.setAttribute("aria-live", "polite");
    wrap.append(nodes.message);

    nodes.stepList = el("ol", "fm-steps");
    ["Import", "Analyze", "Generate Draft", "Review Changes", "Export"].forEach((label, index) => {
      const item = el("li", "fm-step");
      item.dataset.step = String(index);
      item.append(el("span", "fm-step-index", String(index + 1)));
      item.append(el("span", "fm-step-label", label));
      item.append(el("span", "fm-step-state", ""));
      nodes.stepList.append(item);
    });
    wrap.append(nodes.stepList);

    wrap.append(buildImport());
    wrap.append(buildAnalyze());
    wrap.append(buildReview());
    wrap.append(buildExport());
    root.append(wrap);
    nodes.wrap = wrap;

    paint();
  }

  function buildImport() {
    const section = el("section", "fm-card fm-import");
    section.setAttribute("aria-labelledby", "fm-import-title");
    const title = el("h3", "fm-card-title", "1 · Import");
    title.id = "fm-import-title";
    section.append(title);

    const row = el("div", "fm-row");
    nodes.mapFile = el("input");
    nodes.mapFile.type = "file";
    nodes.mapFile.accept = ".json,application/json";
    nodes.mapFile.id = "fm-map-file";
    const mapLabel = el("label", "fm-file", "Baseline map (.json)");
    mapLabel.htmlFor = "fm-map-file";
    row.append(mapLabel, nodes.mapFile);

    nodes.nameInput = el("input");
    nodes.nameInput.type = "text";
    nodes.nameInput.placeholder = "Name, e.g. Stock 37820-P2A-A01";
    nodes.nameInput.className = "fm-text";
    nodes.nameInput.setAttribute("aria-label", "Map name");
    on(nodes.nameInput, "input", () => {
      state.name = nodes.nameInput.value;
    });
    row.append(nodes.nameInput);
    nodes.importMap = button("Import map", "fm-btn fm-primary", () => importMap());
    row.append(nodes.importMap);
    section.append(row);

    const logRow = el("div", "fm-row");
    nodes.logFile = el("input");
    nodes.logFile.type = "file";
    nodes.logFile.accept = ".csv,text/csv";
    nodes.logFile.id = "fm-log-file";
    const logLabel = el("label", "fm-file", "Log (.csv)");
    logLabel.htmlFor = "fm-log-file";
    logRow.append(logLabel, nodes.logFile);
    nodes.importLog = button("Import log", "fm-btn", () => importLog());
    logRow.append(nodes.importLog);
    section.append(logRow);

    section.append(
      el(
        "p",
        "fm-hint",
        "A log is only usable when it comes from the vehicle that owns this map. Samples outside the table are ignored.",
      ),
    );

    const docs = el("details", "fm-doc");
    docs.append(el("summary", null, "Map file format"));
    docs.append(el("pre", "fm-pre", MAP_FORMAT_DOC));
    section.append(docs);

    const logDocs = el("details", "fm-doc");
    logDocs.append(el("summary", null, "Log CSV format"));
    logDocs.append(el("pre", "fm-pre", LOG_FORMAT_DOC));
    section.append(logDocs);

    const listTitle = el("h4", "fm-subtitle", "Maps for this vehicle");
    section.append(listTitle);
    nodes.mapList = el("div", "fm-map-list");
    section.append(nodes.mapList);
    return section;
  }

  function buildAnalyze() {
    const section = el("section", "fm-card fm-analyze");
    const title = el("h3", "fm-card-title", "2 · Analyze");
    section.append(title);
    nodes.mapMeta = el("div", "fm-meta");
    section.append(nodes.mapMeta);
    nodes.blocked = el("p", "fm-blocked");
    nodes.blocked.hidden = true;
    section.append(nodes.blocked);
    section.append(
      el(
        "p",
        "fm-hint",
        "The analysis reads the log, counts samples per cell and checks the calibration id. Cells without enough " +
          "samples, disagreeing sensors or missing limits stay unchanged.",
      ),
    );
    const row = el("div", "fm-row");
    nodes.analyse = button("Analyze log", "fm-btn fm-primary", () => analyse());
    nodes.draft = button("Generate draft", "fm-btn", () => makeDraft());
    row.append(nodes.analyse, nodes.draft);
    section.append(row);
    nodes.analysisSummary = el("div", "fm-summary");
    section.append(nodes.analysisSummary);
    nodes.analysisList = el("div", "fm-cell-list");
    section.append(nodes.analysisList);
    nodes.aiNote = el("p", "fm-ai-note");
    section.append(nodes.aiNote);
    nodes.tableView = buildTableArea();
    section.append(nodes.tableView.wrap);
    return section;
  }

  function buildTableArea() {
    const wrap = el("div", "fm-table-area");
    const tools = el("div", "fm-row fm-tools");
    nodes.viewGrid = button("Numeric grid", "fm-btn fm-toggle", () => setView("grid"));
    nodes.viewHeat = button("Heatmap", "fm-btn fm-toggle", () => setView("heat"));
    tools.append(nodes.viewGrid, nodes.viewHeat);
    nodes.coverageNote = el("span", "fm-coverage-note", "");
    tools.append(nodes.coverageNote);
    wrap.append(tools);

    nodes.grid = el("div", "fm-grid-view");
    nodes.heat = el("div", "fm-heat-view");
    nodes.heat.hidden = true;
    wrap.append(nodes.grid, nodes.heat);

    const legend = el("div", "fm-legend");
    legend.append(el("span", "fm-legend-label", "Lean"));
    const bar = el("span", "fm-legend-bar");
    legend.append(bar, el("span", "fm-legend-label", "Rich"));
    legend.append(el("span", "fm-legend-sep", "·"));
    legend.append(el("span", "fm-badge fm-badge-ok", "Enough samples"));
    legend.append(el("span", "fm-badge fm-badge-low", "Thin"));
    legend.append(el("span", "fm-badge fm-badge-none", "No data"));
    legend.append(el("span", "fm-badge fm-badge-held", "Held"));
    wrap.append(legend);

    const compareTitle = el("h4", "fm-subtitle", "Baseline · Draft · Delta");
    wrap.append(compareTitle);
    nodes.compare = el("div", "fm-compare");
    nodes.compare.append(el("p", "fm-hint", "A draft appears here after Generate draft."));
    wrap.append(nodes.compare);
    return { wrap };
  }

  function buildReview() {
    const section = el("section", "fm-card fm-review");
    section.append(el("h3", "fm-card-title", "3 · Review changes"));
    nodes.reviewSummary = el("div", "fm-summary");
    section.append(nodes.reviewSummary);
    nodes.reviewList = el("div", "fm-review-list");
    section.append(nodes.reviewList);
    const row = el("div", "fm-row");
    nodes.saveLabel = el("input");
    nodes.saveLabel.type = "text";
    nodes.saveLabel.className = "fm-text";
    nodes.saveLabel.placeholder = "Revision name, e.g. Cruise trim pass 1";
    nodes.saveLabel.setAttribute("aria-label", "Revision name");
    nodes.saveBtn = button("Save revision", "fm-btn fm-primary", () => saveRevision());
    row.append(nodes.saveLabel, nodes.saveBtn);
    section.append(row);
    return section;
  }

  function buildExport() {
    const section = el("section", "fm-card fm-export");
    section.append(el("h3", "fm-card-title", "4 · Export"));
    nodes.exportInfo = el("div", "fm-summary");
    section.append(nodes.exportInfo);
    const row = el("div", "fm-row");
    nodes.exportBtn = button("Build export", "fm-btn fm-primary", () => buildExportDoc());
    nodes.downloadBtn = button("Download JSON", "fm-btn", () => download());
    nodes.downloadBtn.disabled = true;
    row.append(nodes.exportBtn, nodes.downloadBtn);
    section.append(row);
    nodes.csvOut = el("pre", "fm-pre fm-csv");
    section.append(nodes.csvOut);
    section.append(el("p", "fm-disclaimer", DISCLAIMER));
    return section;
  }

  /* ------------------------------------------------------------- paint ---- */

  function paintMessage() {
    if (!nodes.message) return;
    nodes.message.textContent = state.message;
    nodes.message.dataset.tone = state.tone;
  }

  function stepStates() {
    const hasMap = Boolean(state.map);
    const hasAnalysis = Boolean(state.analysis);
    const blocked = Boolean(state.analysis && state.analysis.blocked_reason);
    const hasRevision = Boolean(state.revision);
    const hasExport = Boolean(state.exportDoc);
    return [
      { done: hasMap, locked: false, reason: "" },
      { done: hasAnalysis && !blocked, locked: !hasMap, reason: hasMap ? "" : "Import a map first" },
      {
        done: hasRevision,
        locked: !hasAnalysis || blocked,
        reason: !hasAnalysis ? "Analyze the log first" : blocked ? "The analysis is blocked" : "",
      },
      { done: Boolean(hasRevision && state.revision.state === "saved"), locked: !hasRevision, reason: hasRevision ? "" : "Generate a draft first" },
      { done: hasExport, locked: !hasRevision, reason: hasRevision ? "" : "Generate a draft first" },
    ];
  }

  function paintSteps() {
    const states = stepStates();
    const currentIndex = states.findIndex((step) => !step.done);
    if (!nodes.stepList) return;
    [...nodes.stepList.children].forEach((item, index) => {
      const step = states[index];
      item.classList.toggle("is-done", step.done);
      item.classList.toggle("is-current", index === currentIndex && !step.done);
      item.classList.toggle("is-locked", step.locked);
      const stateNode = item.querySelector(".fm-step-state");
      if (stateNode) {
        stateNode.textContent = step.locked ? step.reason : step.done ? "Done" : "Current";
      }
    });
  }

  function paintMapList() {
    if (!nodes.mapList) return;
    nodes.mapList.replaceChildren();
    if (!state.maps.length) {
      nodes.mapList.append(el("p", "fm-hint", "No map imported for this vehicle yet."));
      return;
    }
    state.maps.forEach((map) => {
      const active = state.map && Number(state.map.id) === Number(map.id);
      const card = button(
        `${map.name} · ${map.calibration_id}`,
        `fm-map${active ? " is-active" : ""}`,
        () => selectMap(map.id),
      );
      card.append(el("span", "fm-map-meta", `${map.rows} × ${map.cols} cells · ${map.units} · ${map.logs} logs`));
      nodes.mapList.append(card);
    });
  }

  function paintMeta() {
    if (!nodes.mapMeta) return;
    nodes.mapMeta.replaceChildren();
    if (!state.map) {
      nodes.mapMeta.append(el("p", "fm-hint", "Select a map to see its calibration and checksum."));
      return;
    }
    const map = state.map;
    const rows = [
      ["Calibration", map.calibration_id || "not stated"],
      ["ECU", map.ecu || "not stated"],
      ["Units", map.units || "not stated"],
      ["Table", `${rowsOf(map.cells)} load rows × ${colsOf(map.cells)} rpm columns`],
      ["Checksum", String(map.sha256 || "").slice(0, 16) || "not recorded"],
    ];
    rows.forEach(([label, value]) => {
      const item = el("div", "fm-meta-item");
      item.append(el("span", "fm-meta-label", label));
      item.append(el("span", "fm-meta-value", value));
      nodes.mapMeta.append(item);
    });
    const note = el("p", "fm-hint", "The baseline is immutable. Every draft is a separate revision.");
    nodes.mapMeta.append(note);
  }

  function coverageMatrix() {
    if (state.analysis && Array.isArray(state.analysis.coverage)) return state.analysis.coverage;
    const rows = state.map ? rowsOf(state.map.cells) : 0;
    const cols = state.map ? colsOf(state.map.cells) : 0;
    return Array.from({ length: rows }, () => Array.from({ length: cols }, () => 0));
  }

  function minSamples() {
    const limits = (state.map && state.map.limits) || {};
    return Number(limits.min_samples) || 12;
  }

  function paintTable() {
    if (!nodes.grid || !nodes.heat) return;
    nodes.viewGrid.setAttribute("aria-pressed", state.view === "grid" ? "true" : "false");
    nodes.viewHeat.setAttribute("aria-pressed", state.view === "heat" ? "true" : "false");
    nodes.grid.hidden = state.view !== "grid";
    nodes.heat.hidden = state.view !== "heat";
    if (!state.map) {
      nodes.coverageNote.textContent = "";
      return;
    }
    const coverage = coverageMatrix();
    const total = coverage.flat().reduce((sum, value) => sum + (Number(value) || 0), 0);
    const cellsWithData = coverage.flat().filter((value) => Number(value) > 0).length;
    nodes.coverageNote.textContent = `${total} samples in ${cellsWithData} of ${coverage.flat().length} cells`;

    paintGrid(coverage);
    paintHeat(coverage);
  }

  function paintGrid(coverage) {
    const map = state.map;
    const table = el("table", "fm-table");
    const caption = el("caption", null, "Baseline table, rpm across, load down");
    table.append(caption);
    const head = el("thead");
    const headRow = el("tr");
    headRow.append(el("th", null, "Load \\ RPM"));
    map.rpm_bins.forEach((rpm) => headRow.append(el("th", null, String(rpm))));
    head.append(headRow);
    table.append(head);
    const body = el("tbody");
    map.load_bins.forEach((load, rowIndex) => {
      const tr = el("tr");
      tr.append(el("th", "fm-row-head", String(load)));
      (map.cells[rowIndex] || []).forEach((value, colIndex) => {
        const td = el("td", "fm-cell");
        td.append(el("span", "fm-cell-value", formatValue(value, 2)));
        const count = coverage[rowIndex] ? coverage[rowIndex][colIndex] || 0 : 0;
        const tone = coverageTone(count, minSamples());
        const badge = el("span", `fm-badge fm-badge-${tone.tone}`, String(count));
        badge.title = `${tone.label} in this cell`;
        td.append(badge);
        tr.append(td);
      });
      body.append(tr);
    });
    table.append(body);
    nodes.grid.replaceChildren(table);
  }

  function paintHeat(coverage) {
    const map = state.map;
    const { min, max } = rangeOf(map.cells);
    const grid = el("div", "fm-heat");
    grid.style.gridTemplateColumns = `4.5rem repeat(${colsOf(map.cells)}, minmax(0, 1fr))`;
    grid.append(el("span", "fm-heat-corner", "Load \\ RPM"));
    map.rpm_bins.forEach((rpm) => grid.append(el("span", "fm-heat-head", String(rpm))));
    map.load_bins.forEach((load, rowIndex) => {
      grid.append(el("span", "fm-heat-row", String(load)));
      (map.cells[rowIndex] || []).forEach((value, colIndex) => {
        const count = coverage[rowIndex] ? coverage[rowIndex][colIndex] || 0 : 0;
        const tone = coverageTone(count, minSamples());
        const cell = el("span", "fm-heat-cell");
        cell.style.background = heatColor(value, min, max);
        cell.append(el("span", "fm-heat-value", formatValue(value, 1)));
        if (tone.tone !== "ok") {
          const badge = el("span", `fm-badge fm-badge-${tone.tone}`, String(count));
          badge.title = tone.label;
          cell.append(badge);
        }
        cell.title = `${formatValue(value, 2)} ${map.units} · ${tone.label}`;
        grid.append(cell);
      });
    });
    nodes.heat.replaceChildren(grid);
  }

  function paintSummary(node, pairs) {
    if (!node) return;
    node.replaceChildren();
    pairs.forEach(([label, value, tone]) => {
      const item = el("span", `fm-pill${tone ? ` fm-pill-${tone}` : ""}`);
      item.append(el("span", "fm-pill-label", label));
      item.append(el("span", "fm-pill-value", String(value)));
      node.append(item);
    });
  }

  function paintAnalysis() {
    const analysis = state.analysis;
    if (!nodes.blocked) return;
    if (analysis && analysis.blocked_reason) {
      nodes.blocked.hidden = false;
      nodes.blocked.dataset.tone = "blocked";
      nodes.blocked.textContent = `Edits are blocked: ${analysis.blocked_reason}`;
    } else if (!state.map) {
      nodes.blocked.hidden = false;
      nodes.blocked.dataset.tone = "muted";
      nodes.blocked.textContent = "Select or import a map to begin.";
    } else if (!state.logs.length) {
      nodes.blocked.hidden = false;
      nodes.blocked.dataset.tone = "warn";
      nodes.blocked.textContent = "No log imported yet. Import a CSV log from this vehicle to analyse coverage.";
    } else {
      nodes.blocked.hidden = true;
      nodes.blocked.textContent = "";
    }

    if (!analysis) {
      paintSummary(nodes.analysisSummary, [
        ["Logs", state.logs.length],
        ["Maps", state.maps.length],
      ]);
      nodes.analysisList.replaceChildren();
      nodes.aiNote.textContent = "";
      return;
    }

    const summary = analysis.summary || {};
    paintSummary(nodes.analysisSummary, [
      ["Cells", summary.cells ?? 0],
      ["Editable", summary.editable ?? 0, "ok"],
      ["Held", summary.held ?? 0, "warn"],
      ["Samples", summary.samples ?? 0],
    ]);

    nodes.analysisList.replaceChildren();
    const changed = (analysis.cells || []).filter((cell) => cell.state === "proposed");
    const held = (analysis.cells || []).filter((cell) => cell.state !== "proposed");
    const proposedTitle = el("h4", "fm-subtitle", `Proposed cells (${changed.length})`);
    nodes.analysisList.append(proposedTitle);
    if (!changed.length) {
      nodes.analysisList.append(el("p", "fm-hint", "No cell has enough consistent evidence for a proposal."));
    }
    changed.slice(0, 40).forEach((cell) => {
      const row = el("div", "fm-cell-row");
      row.append(el("span", "fm-cell-where", `${cell.rpm} rpm · ${cell.load} load`));
      row.append(el("span", "fm-cell-move", `${formatValue(cell.baseline, 2)} → ${formatValue(cell.proposed, 2)} ${state.map.units}`));
      row.append(el("span", "fm-cell-delta", deltaLabel(cell.baseline, cell.proposed)));
      row.append(el("span", "fm-cell-why", cell.reason || ""));
      nodes.analysisList.append(row);
    });

    const heldTitle = el("h4", "fm-subtitle", `Held cells (${held.length})`);
    nodes.analysisList.append(heldTitle);
    if (!held.length) nodes.analysisList.append(el("p", "fm-hint", "Every cell with data was editable."));
    held.slice(0, 12).forEach((cell) => {
      const row = el("div", "fm-cell-row fm-cell-row-held");
      row.append(el("span", "fm-cell-where", `${cell.rpm} rpm · ${cell.load} load`));
      row.append(el("span", "fm-cell-delta", "Held"));
      row.append(el("span", "fm-cell-why", cell.reason || "Not enough evidence"));
      nodes.analysisList.append(row);
    });

    nodes.aiNote.textContent = analysis.ai_note
      ? `Model note (advisory, not applied): ${analysis.ai_note}`
      : "Model note: none. Every number above comes from the deterministic analysis.";
    paintCompare();
  }

  function paintCompare() {
    if (!nodes.compare) return;
    nodes.compare.replaceChildren();
    if (!state.revision) {
      nodes.compare.append(el("p", "fm-hint", "A draft appears here after Generate draft."));
      return;
    }
    const revision = state.revision;
    const variants = [
      ["Baseline", revision.baseline || []],
      ["Draft", revision.cells || []],
    ];
    variants.forEach(([label, cells]) => {
      const column = el("div", "fm-compare-col");
      column.append(el("h5", "fm-compare-title", label));
      column.append(miniTable(cells, false));
      nodes.compare.append(column);
    });
    const deltaCol = el("div", "fm-compare-col");
    deltaCol.append(el("h5", "fm-compare-title", "Delta"));
    deltaCol.append(miniTable(revision.delta || [], true));
    nodes.compare.append(deltaCol);
  }

  function miniTable(cells, isDelta) {
    if (!Array.isArray(cells) || !cells.length) return el("p", "fm-hint", "—");
    const table = el("table", "fm-table fm-table-mini");
    const body = el("tbody");
    cells.forEach((row) => {
      const tr = el("tr");
      (row || []).forEach((value) => {
        const td = el("td", "fm-mini-cell");
        if (isDelta) {
          const delta = Number(value);
          td.textContent = Number.isFinite(delta) ? deltaLabel(100, 100 + delta) : "—";
          td.dataset.tone = !Number.isFinite(delta) || Math.abs(delta) < 0.05 ? "flat" : delta > 0 ? "up" : "down";
        } else {
          td.textContent = formatValue(value, 1);
        }
        tr.append(td);
      });
      body.append(tr);
    });
    table.append(body);
    return table;
  }

  /** Which imported logs informed this revision. A log is evidence, not a tune. */
  function appendSources(revision) {
    const sources = (revision.analysis && revision.analysis.sources) || [];
    if (!Array.isArray(sources) || !sources.length) return;
    const first = sources[0] || {};
    const rows = Number(first.rows || 0).toLocaleString();
    const when = first.created_at ? new Date(first.created_at).toLocaleDateString() : "";
    const head = `Built from ${first.filename || "log"} (${rows} rows${when ? `, imported ${when}` : ""})`;
    const line = sources.length > 1 ? `${head} and ${sources.length - 1} more.` : `${head}.`;
    nodes.reviewList.append(el("p", "fm-hint", line));
    nodes.reviewList.append(el("p", "fm-hint", "A log is a measurement, not a tune."));
  }

  function paintReview() {
    if (!nodes.reviewList) return;
    const revision = state.revision;
    if (!revision) {
      nodes.reviewSummary.replaceChildren();
      nodes.reviewList.replaceChildren();
      nodes.reviewList.append(el("p", "fm-hint", "Generate a draft to review single cells."));
      nodes.saveBtn.disabled = true;
      return;
    }
    nodes.saveBtn.disabled = false;
    const decisions = revision.decisions || {};
    const changes = (revision.changes || []).filter((row) => typeof row.r === "number");
    const counts = { accepted: 0, rejected: 0, pending: 0 };
    changes.forEach((row) => {
      const decision = decisions[`${row.r}-${row.c}`];
      const status = decision && decision.status ? decision.status : "pending";
      // The server calls an unanswered proposal "proposed"; the summary calls
      // it pending so the four numbers always add up.
      const bucket = status === "proposed" ? "pending" : status;
      counts[bucket] = (counts[bucket] || 0) + 1;
    });
    paintSummary(nodes.reviewSummary, [
      ["Changed cells", changes.length],
      ["Accepted", counts.accepted, "ok"],
      ["Rejected", counts.rejected, "warn"],
      ["Pending", counts.pending],
      ["Revision", `${revision.label || "draft"} (${revision.state})`],
    ]);

    nodes.reviewList.replaceChildren();
    appendSources(revision);
    if (!changes.length) {
      nodes.reviewList.append(el("p", "fm-hint", "This draft has no changed cells to review."));
      return;
    }
    changes.forEach((row) => {
      const key = `${row.r}-${row.c}`;
      const decision = decisions[key];
      const status = decision && decision.status ? decision.status : "pending";
      const card = el("article", "fm-review-row");
      card.dataset.status = status;
      const head = el("div", "fm-review-head");
      head.append(el("span", "fm-review-where", `${row.rpm} rpm · load ${row.load}`));
      head.append(el("span", "fm-review-move", `${formatValue(row.old, 2)} → ${formatValue(row.new, 2)} ${state.map ? state.map.units : ""}`));
      head.append(el("span", `fm-review-delta fm-delta-${signedDelta(row.old, row.new) >= 0 ? "up" : "down"}`, deltaLabel(row.old, row.new)));
      head.append(el("span", `fm-badge fm-badge-${status === "accepted" ? "ok" : status === "rejected" ? "warn" : "none"}`, status));
      card.append(head);

      const evidence = row.evidence || {};
      const evidenceLine = el("p", "fm-evidence");
      const bits = [];
      if (evidence.samples !== undefined) bits.push(`${evidence.samples} samples`);
      if (evidence.stft_mean !== undefined) bits.push(`STFT ${formatValue(evidence.stft_mean, 1)}%`);
      if (evidence.ltft_mean !== undefined) bits.push(`LTFT ${formatValue(evidence.ltft_mean, 1)}%`);
      if (evidence.agreement) bits.push(`sensors ${evidence.agreement}`);
      if (evidence.window) bits.push(evidence.window);
      evidenceLine.textContent = bits.join(" · ") || "No evidence recorded";
      card.append(evidenceLine);
      if (row.why || (decision && decision.reason)) {
        card.append(el("p", "fm-why", row.why || decision.reason));
      }

      // A saved revision is a record. The server refuses further edits, so the
      // buttons say the same thing here instead of failing on click.
      const frozen = revision.state === "saved";
      const actions = el("div", "fm-row fm-review-actions");
      const accept = button("Accept", "fm-btn fm-accept", () => decide(row.r, row.c, "accept"));
      const reject = button("Reject", "fm-btn fm-reject", () => decide(row.r, row.c, "reject"));
      const undo = button("Undo", "fm-btn", () => decide(row.r, row.c, "undo"));
      // Undo is available once the reviewer has answered that cell; the server
      // keeps the previous state and restores it.
      undo.disabled = frozen || status === "pending" || status === "proposed";
      accept.disabled = frozen;
      reject.disabled = frozen;
      actions.append(accept, reject, undo);
      if (frozen) {
        actions.append(el("span", "fm-hint", "Saved revision — import the map again for a new draft."));
      }
      card.append(actions);
      nodes.reviewList.append(card);
    });
  }

  function paintExport() {
    if (!nodes.exportInfo) return;
    nodes.downloadBtn.disabled = !state.exportDoc;
    nodes.exportInfo.replaceChildren();
    if (!state.exportDoc) {
      nodes.exportInfo.append(el("p", "fm-hint", "Build the export to review the diff before sharing it."));
      nodes.csvOut.textContent = "";
      return;
    }
    const doc = state.exportDoc;
    paintSummary(nodes.exportInfo, [
      ["Changed cells", (doc.changes || []).length],
      ["Calibration", doc.calibration_id || "not stated"],
      ["Baseline checksum", String(doc.baseline_sha256 || "").slice(0, 12) || "not recorded"],
    ]);
    nodes.csvOut.textContent = doc.csv || "";
  }

  function paint() {
    if (!mounted) return;
    paintMessage();
    paintSteps();
    paintMapList();
    paintMeta();
    paintAnalysis();
    paintTable();
    paintReview();
    paintExport();
    if (nodes.importLog) nodes.importLog.disabled = !state.map;
    if (nodes.analyse) nodes.analyse.disabled = !state.map;
    if (nodes.draft) nodes.draft.disabled = !state.analysis || Boolean(state.analysis.blocked_reason);
  }

  /* ------------------------------------------------------------ actions ---- */

  function stepTo(name) {
    state.message = name;
    state.tone = "info";
  }

  async function refresh() {
    if (destroyed || !state.deviceId) return;
    const payload = await api(`/api/devices/${state.deviceId}/maps`);
    if (!payload || destroyed) return;
    state.maps = Array.isArray(payload.maps) ? payload.maps : [];
    if (state.map) {
      const still = state.maps.find((map) => Number(map.id) === Number(state.map.id));
      if (!still) clearMap();
    }
    paint();
  }

  async function selectMap(mapId) {
    const payload = await api(`/api/maps/${mapId}`);
    if (!payload || destroyed) return;
    state.map = payload.map || null;
    state.logs = Array.isArray(payload.logs) ? payload.logs : [];
    state.revisions = Array.isArray(payload.revisions) ? payload.revisions : [];
    state.analysis = null;
    state.revision = null;
    state.exportDoc = null;
    stepTo(`Loaded ${state.map ? state.map.name : "map"}.`);
    paint();
  }

  function clearMap() {
    state.map = null;
    state.logs = [];
    state.revisions = [];
    state.analysis = null;
    state.revision = null;
    state.exportDoc = null;
  }

  async function importMap() {
    if (!state.mapFile || !state.mapFile.files || !state.mapFile.files.length) {
      report(null, "Choose a map JSON file first.");
      return;
    }
    const form = new FormData();
    form.append("file", state.mapFile.files[0]);
    form.append("name", (state.name || "").trim() || state.mapFile.files[0].name.replace(/\.json$/i, ""));
    const payload = await api(`/api/devices/${state.deviceId}/maps`, { method: "POST", body: form });
    if (!payload || !payload.map) return;
    state.map = payload.map;
    state.logs = [];
    state.analysis = null;
    state.revision = null;
    state.exportDoc = null;
    state.mapFile.value = "";
    stepTo("Baseline imported. The original file is kept unchanged.");
    await refresh();
    await selectMap(payload.map.id);
  }

  async function importLog() {
    if (!state.map) return;
    if (!state.logFile || !state.logFile.files || !state.logFile.files.length) {
      report(null, "Choose a CSV log first.");
      return;
    }
    const form = new FormData();
    form.append("file", state.logFile.files[0]);
    const payload = await api(`/api/maps/${state.map.id}/logs`, { method: "POST", body: form });
    if (!payload) return;
    state.logFile.value = "";
    state.analysis = null;
    stepTo(`Log imported: ${payload.log ? payload.log.rows : 0} rows.`);
    await selectMap(state.map.id);
  }

  async function analyse() {
    if (!state.map) return;
    const payload = await api(`/api/maps/${state.map.id}/analyse`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    if (!payload) return;
    state.analysis = payload.analysis || null;
    state.revision = null;
    state.exportDoc = null;
    stepTo(state.analysis && state.analysis.blocked_reason
      ? "Analysis blocked. No cell can be edited."
      : "Analysis done. Review the proposed and held cells.");
    paint();
  }

  async function makeDraft() {
    if (!state.map || !state.analysis || state.analysis.blocked_reason) return;
    const payload = await api(`/api/maps/${state.map.id}/draft`, { method: "POST" });
    if (!payload || !payload.revision) return;
    state.revision = payload.revision;
    state.exportDoc = null;
    stepTo("Draft created. Accept or reject single cells.");
    paint();
  }

  async function decide(r, c, action) {
    if (!state.revision) return;
    const payload = await api(`/api/revisions/${state.revision.id}/cells`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ r, c, action }),
    });
    if (!payload || !payload.revision) return;
    state.revision = payload.revision;
    state.exportDoc = null;
    stepTo(`Cell ${r},${c}: ${action}.`);
    paint();
  }

  async function saveRevision() {
    if (!state.revision) return;
    const label = (nodes.saveLabel.value || "").trim();
    if (!label) {
      report(null, "Give the revision a name before saving it.");
      return;
    }
    const payload = await api(`/api/revisions/${state.revision.id}/save`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label }),
    });
    if (!payload || !payload.revision) return;
    state.revision = payload.revision;
    nodes.saveLabel.value = "";
    stepTo(`Revision saved as ${payload.revision.label}.`);
    paint();
  }

  async function buildExportDoc() {
    if (!state.revision) return;
    const payload = await api(`/api/revisions/${state.revision.id}/export`);
    if (!payload || !payload.export) return;
    state.exportDoc = payload.export;
    stepTo("Export ready. It carries the diff, the evidence and the baseline checksum.");
    paint();
  }

  function download() {
    if (!state.exportDoc) return;
    try {
      const blob = new Blob([JSON.stringify(state.exportDoc, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `tim-fuel-review-${state.exportDoc.revision || "draft"}.json`;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      report(error, "The export could not be downloaded.");
    }
  }

  function setView(view) {
    state.view = view === "heat" ? "heat" : "grid";
    paintTable();
  }

  /* --------------------------------------------------------------- boot ---- */

  build();
  refresh();

  function destroy() {
    destroyed = true;
    cleanup.splice(0).forEach((off) => off());
    if (nodes.wrap && nodes.wrap.parentNode) nodes.wrap.remove();
    state.map = null;
    state.revision = null;
    state.exportDoc = null;
  }

  return { refresh, destroy, element: root };
}
