/**
 * Telemetry and Interface Module (T.I.M.) — Observed Engine Map.
 *
 * A read-only view of the RPM / load cells the car has actually been recorded
 * in, and of one recorded signal in those cells. It reads measurements; it
 * never shows a stored table and it never edits a calibration. The Fuel Map Lab
 * next to it is the only place that touches imported draft data.
 *
 * Pure helpers at the top are exported so they can be tested without a DOM.
 */

/* ------------------------------------------------------------- helpers ---- */

/**
 * How much recorded data a cell holds.
 * none: no sample at all. thin: 1 sample, or under 5% of the busiest cell.
 * covered: enough samples to read as a normal cell.
 */
export function coverageLevel(count, total) {
  const samples = Number(count);
  if (!Number.isFinite(samples) || samples <= 0) {
    return { tone: "none", label: "no data" };
  }
  const reference = Number(total) || 0;
  const floor = Math.max(3, Math.round(reference * 0.05));
  if (samples < floor) return { tone: "thin", label: `${samples} samples` };
  return { tone: "covered", label: `${samples} samples` };
}

/** "4.2–5.1 ms" for a real range, never a zero for a missing one. */
export function cellRangeLabel(min, max, unit) {
  const low = Number(min);
  const high = Number(max);
  if (min === null || min === undefined || !Number.isFinite(low)) return "no data";
  const suffix = unit ? ` ${unit}` : "";
  if (max === null || max === undefined || !Number.isFinite(high)) {
    return `${low.toFixed(1)}${suffix}`;
  }
  if (Math.abs(high - low) < 1e-9) return `${low.toFixed(1)}${suffix}`;
  return `${low.toFixed(1)}–${high.toFixed(1)}${suffix}`;
}

/** The signal picker: only entries the server marked as recorded. */
export function signalChoices(map) {
  const list = Array.isArray(map && map.signals) ? map.signals : [];
  const choices = [];
  const seen = new Set();
  list.forEach((item) => {
    if (!item || typeof item !== "object") return;
    const key = String(item.key || "").trim();
    if (!key || seen.has(key)) return;
    seen.add(key);
    choices.push({
      key,
      label: String(item.label || key),
      unit: String(item.unit || ""),
      samples: Number(item.samples) || 0,
    });
  });
  return choices;
}

/* -------------------------------------------------------------- module ---- */

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function button(label, className, handler) {
  const node = el("button", className || "om-btn", label);
  node.type = "button";
  node.addEventListener("click", handler);
  return node;
}

function stamp(value) {
  if (!value) return "not recorded";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function createObservedMap({ root, deviceId, fetchJson, onError } = {}) {
  if (!root || typeof root.appendChild !== "function") {
    return { refresh: async () => {}, destroy: () => {}, element: null };
  }

  const state = {
    deviceId: String(deviceId || ""),
    map: null,
    signal: "",
    view: "heat",
    days: "",
    sources: { live: true, replay: true, import: true },
    busy: false,
    message: "",
    tone: "info",
  };
  let mounted = false;
  let destroyed = false;
  const nodes = {};
  const cleanup = [];

  function on(node, type, handler) {
    if (!node) return;
    node.addEventListener(type, handler);
    cleanup.push(() => node.removeEventListener(type, handler));
  }

  function setMessage(text, tone) {
    state.message = text || "";
    state.tone = tone || "info";
    if (!nodes.message) return;
    nodes.message.textContent = state.message;
    nodes.message.dataset.tone = state.tone;
    nodes.message.hidden = !state.message;
  }

  function report(error) {
    const text = error && error.message ? error.message : String(error || "Could not load the observed map");
    setMessage(text, "warn");
    if (onError) onError(error);
  }

  /* ------------------------------------------------------------- build ---- */

  function build() {
    if (mounted) return;
    mounted = true;

    const shell = el("section", "om-shell");
    shell.setAttribute("aria-label", "Observed engine map");

    const head = el("header", "om-head");
    head.append(el("h2", "om-title", "Observed engine map"));
    head.append(
      el(
        "p",
        "om-sub",
        "Where this vehicle has actually been recorded, cell by cell. It reads measurements from " +
          "live, replay and imported sessions. It is not a stored fuel table, and it does not edit a calibration.",
      ),
    );
    head.append(
      el(
        "p",
        "om-note",
        "Separate from the Fuel Map Lab: that lab reviews imported calibration drafts. This map only shows measured data.",
      ),
    );
    shell.append(head);

    nodes.message = el("p", "om-message");
    nodes.message.setAttribute("role", "status");
    nodes.message.setAttribute("aria-live", "polite");
    nodes.message.hidden = true;
    shell.append(nodes.message);

    const controls = el("div", "om-controls");

    const picker = el("label", "om-picker");
    picker.htmlFor = "om-signal";
    picker.append(el("span", "om-picker-label", "Signal"));
    nodes.select = el("select", "om-select");
    nodes.select.id = "om-signal";
    on(nodes.select, "change", () => {
      state.signal = nodes.select.value;
      refresh();
    });
    picker.append(nodes.select);
    controls.append(picker);

    const windowPicker = el("label", "om-picker om-window");
    windowPicker.htmlFor = "om-days";
    windowPicker.append(el("span", "om-picker-label", "Time window"));
    nodes.days = el("select", "om-select");
    nodes.days.id = "om-days";
    [
      ["", "All time"],
      ["7", "Last 7 days"],
      ["30", "Last 30 days"],
      ["90", "Last 90 days"],
    ].forEach(([value, label]) => {
      const option = el("option", null, label);
      option.value = value;
      nodes.days.append(option);
    });
    nodes.days.value = state.days;
    on(nodes.days, "change", () => {
      state.days = nodes.days.value;
      refresh();
    });
    windowPicker.append(nodes.days);
    controls.append(windowPicker);

    const views = el("div", "om-views");
    nodes.heat = button("Heatmap", "om-btn", () => setView("heat"));
    nodes.heat.setAttribute("aria-pressed", "true");
    nodes.numbers = button("Numbers", "om-btn", () => setView("numbers"));
    nodes.numbers.setAttribute("aria-pressed", "false");
    views.append(nodes.heat, nodes.numbers);
    controls.append(views);

    const downloads = el("div", "om-downloads");
    downloads.append(
      button("Download CSV", "om-btn om-download", () => downloadCsv()),
      button("Download PNG", "om-btn om-download", () => downloadPng()),
    );
    controls.append(downloads);
    shell.append(controls);

    const filters = el("div", "om-filters");
    filters.append(el("span", "om-picker-label", "Sources"));
    nodes.sources = {};
    [
      ["live", "Live"],
      ["replay", "Replay"],
      ["import", "Imported"],
    ].forEach(([key, label]) => {
      const wrap = el("label", "om-check");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = state.sources[key] !== false;
      box.dataset.source = key;
      on(box, "change", () => {
        state.sources[key] = box.checked;
        refresh();
      });
      nodes.sources[key] = box;
      wrap.append(box, el("span", null, label));
      filters.append(wrap);
    });
    shell.append(filters);
    shell.append(
      el(
        "p",
        "om-filter-note",
        "The window and sources only filter what this map shows. No stored data is changed or deleted.",
      ),
    );

    nodes.meta = el("p", "om-meta");
    shell.append(nodes.meta);

    nodes.coverage = el("p", "om-coverage");
    shell.append(nodes.coverage);

    nodes.legend = el("ul", "om-legend");
    [
      ["none", "No data"],
      ["thin", "Thin data"],
      ["covered", "Covered"],
    ].forEach(([tone, label]) => {
      const item = el("li", `om-legend-item om-tone-${tone}`, label);
      item.dataset.tone = tone;
      nodes.legend.append(item);
    });
    shell.append(nodes.legend);

    nodes.grid = el("div", "om-grid-wrap");
    shell.append(nodes.grid);

    nodes.foot = el("p", "om-foot");
    shell.append(nodes.foot);

    root.append(shell);
    nodes.shell = shell;
    paintLabels();
  }

  function setView(view) {
    state.view = view === "numbers" ? "numbers" : "heat";
    if (nodes.heat) nodes.heat.setAttribute("aria-pressed", state.view === "heat" ? "true" : "false");
    if (nodes.numbers) nodes.numbers.setAttribute("aria-pressed", state.view === "numbers" ? "true" : "false");
    if (nodes.shell) nodes.shell.dataset.view = state.view;
  }

  function paintLabels() {
    if (nodes.heat) nodes.heat.classList.toggle("active", state.view === "heat");
    if (nodes.numbers) nodes.numbers.classList.toggle("active", state.view === "numbers");
    if (nodes.shell) nodes.shell.dataset.view = state.view;
  }

  /* ------------------------------------------------------------- paint ---- */

  function paint() {
    if (!mounted) return;
    paintLabels();
    const map = state.map;

    if (!map) {
      if (nodes.meta) nodes.meta.textContent = "No recorded data yet for this vehicle.";
      if (nodes.coverage) nodes.coverage.textContent = "";
      if (nodes.grid) nodes.grid.replaceChildren(el("p", "om-hint", "Record a session, replay one, or import a capture."));
      if (nodes.foot) nodes.foot.textContent = "";
      if (nodes.select) nodes.select.replaceChildren();
      return;
    }

    paintSignals(map);
    paintMeta(map);
    paintCoverage(map);
    paintGrid(map);

    const unit = map.unit ? ` · ${map.unit}` : "";
    if (nodes.foot) {
      nodes.foot.textContent =
        `${map.samples || 0} samples${unit} from ${map.rpm_bins ? map.rpm_bins.length : 0} rpm columns ` +
        `and ${map.load_bins ? map.load_bins.length : 0} load rows. Empty cells stay empty; a missing ` +
        `reading is never drawn as zero.`;
    }
  }

  function paintSignals(map) {
    if (!nodes.select) return;
    const choices = signalChoices(map);
    if (!choices.length) {
      nodes.select.replaceChildren(el("option", null, "No recorded signals"));
      nodes.select.disabled = true;
      return;
    }
    nodes.select.disabled = false;
    const current = state.signal || map.signal || choices[0].key;
    nodes.select.replaceChildren();
    choices.forEach((choice) => {
      const option = el("option", null, `${choice.label} (${choice.samples})`);
      option.value = choice.key;
      if (choice.key === current) option.selected = true;
      nodes.select.append(option);
    });
    state.signal = current;
  }

  function paintMeta(map) {
    if (!nodes.meta) return;
    const sources = map.sources || {};
    const parts = [
      `${map.samples || 0} samples`,
      map.unit ? `unit ${map.unit}` : null,
      `live ${Number(sources.live) || 0}`,
      `replay ${Number(sources.replay) || 0}`,
      `import ${Number(sources.import) || 0}`,
      `from ${stamp(map.window && map.window.from)}`,
      `to ${stamp(map.window && map.window.to)}`,
    ].filter(Boolean);
    nodes.meta.textContent = parts.join(" · ");
  }

  function paintCoverage(map) {
    if (!nodes.coverage) return;
    const cov = map.coverage || {};
    const cells = Number(cov.cells) || 0;
    const total = Number(cov.total) || 0;
    const pct = Number(cov.pct);
    if (!total) {
      nodes.coverage.textContent = "";
      return;
    }
    nodes.coverage.textContent = `${cells} of ${total} cells have data (${Number.isFinite(pct) ? pct.toFixed(1) : "0.0"}%)`;
  }

  function paintGrid(map) {
    if (!nodes.grid) return;
    const rpms = Array.isArray(map.rpm_bins) ? map.rpm_bins : [];
    const loads = Array.isArray(map.load_bins) ? map.load_bins : [];
    const cells = Array.isArray(map.cells) ? map.cells : [];
    if (!rpms.length || !loads.length) {
      nodes.grid.replaceChildren(el("p", "om-hint", "The bins for this vehicle are not known yet."));
      return;
    }
    const busiest = cells.reduce((best, row) => {
      (row || []).forEach((cell) => {
        const value = Number(cell && cell.n);
        if (Number.isFinite(value) && value > best) best = value;
      });
      return best;
    }, 0);

    const table = el("table", "om-table");
    table.setAttribute("aria-label", `Observed ${map.signal || "rpm"} coverage, rpm across, load down`);
    // Name the signal the user picked, and do not repeat "engine speed" when
    // engine speed is already the axis it is measured against.
    const caption = el(
      "caption",
      "om-caption",
      String(map.signal || "") === "rpm"
        ? "RPM and load coverage"
        : `${map.signal_label || map.signal || "Signal"} across RPM and load`,
    );
    table.append(caption);

    const thead = el("thead");
    const headRow = el("tr");
    headRow.append(el("th", "om-corner", "Load \\ RPM"));
    rpms.forEach((rpm) => {
      const th = el("th", "om-rpm", String(Math.round(Number(rpm))));
      th.scope = "col";
      headRow.append(th);
    });
    thead.append(headRow);
    table.append(thead);

    const tbody = el("tbody");
    loads.forEach((load, rowIndex) => {
      const tr = el("tr");
      const rowHead = el("th", "om-load", String(Math.round(Number(load))));
      rowHead.scope = "row";
      tr.append(rowHead);
      rpms.forEach((rpm, columnIndex) => {
        const cell = (cells[rowIndex] || [])[columnIndex] || null;
        const count = Number(cell && cell.n);
        const level = coverageLevel(count, busiest);
        const td = el("td", `om-cell om-tone-${level.tone}`);
        td.dataset.tone = level.tone;

        if (!Number.isFinite(count) || count <= 0 || !cell) {
          td.textContent = state.view === "numbers" ? "—" : "";
          td.setAttribute("aria-label", `${Math.round(Number(rpm))} rpm, ${Math.round(Number(load))} load: no data`);
          td.title = "No data";
          tr.append(td);
          return;
        }

        if (state.view === "numbers") {
          const countLine = el("span", "om-count", String(count));
          const meanLine = el("span", "om-mean", cellRangeLabel(cell.min, cell.max, map.unit));
          td.append(countLine, meanLine);
        } else {
          td.append(el("span", "om-count", String(count)));
        }
        const meanText =
          cell.mean === null || cell.mean === undefined ? "no mean" : `${Number(cell.mean).toFixed(1)}${map.unit ? ` ${map.unit}` : ""}`;
        td.setAttribute(
          "aria-label",
          `${Math.round(Number(rpm))} rpm, ${Math.round(Number(load))} load: ${level.label}, ` +
            `mean ${meanText}, range ${cellRangeLabel(cell.min, cell.max, map.unit)}`,
        );
        td.title = `${level.label} · mean ${meanText} · range ${cellRangeLabel(cell.min, cell.max, map.unit)}`;
        tr.append(td);
      });
      tbody.append(tr);
    });
    table.append(tbody);
    nodes.grid.replaceChildren(table);
  }

  /* ----------------------------------------------------------- filters ---- */

  function chosenSources() {
    return ["live", "replay", "import"].filter((key) => state.sources[key]);
  }

  function windowSlug() {
    return state.days ? `${state.days}d` : "all";
  }

  function fileBase() {
    const signal = String(state.signal || (state.map && state.map.signal) || "rpm");
    return `observed-map-${signal}-${windowSlug()}`;
  }

  function download(name, blob) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.rel = "noopener";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
  }

  function downloadCsv() {
    const map = state.map;
    if (!map) {
      setMessage("There is no map to download yet.", "warn");
      return;
    }
    const rpms = Array.isArray(map.rpm_bins) ? map.rpm_bins : [];
    const loads = Array.isArray(map.load_bins) ? map.load_bins : [];
    const cells = Array.isArray(map.cells) ? map.cells : [];
    const lines = [["Load \\ RPM", ...rpms.map((rpm) => String(Math.round(Number(rpm))))].join(",")];
    loads.forEach((load, rowIndex) => {
      const row = [String(Math.round(Number(load)))];
      rpms.forEach((rpm, columnIndex) => {
        const cell = (cells[rowIndex] || [])[columnIndex] || null;
        const mean = cell && cell.mean !== null && cell.mean !== undefined ? Number(cell.mean) : null;
        row.push(mean === null || !Number.isFinite(mean) ? "" : mean.toFixed(2));
      });
      lines.push(row.join(","));
    });
    download(`${fileBase()}.csv`, new Blob([lines.join("\n") + "\n"], { type: "text/csv" }));
    setMessage("CSV downloaded. Empty cells are blank, not zero.", "ok");
  }

  function drawCell(context, x, y, width, height, tone, text) {
    const colours = { none: "#1a212a", thin: "#7a5a1c", covered: "#2f6f52" };
    context.fillStyle = colours[tone] || colours.none;
    context.fillRect(x, y, width, height);
    context.strokeStyle = "#263140";
    context.strokeRect(x, y, width, height);
    if (!text) return;
    context.fillStyle = "#e8eef5";
    context.font = "12px sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(text, x + width / 2, y + height / 2);
  }

  function downloadPng() {
    const map = state.map;
    if (!map) {
      setMessage("There is no map to download yet.", "warn");
      return;
    }
    const rpms = Array.isArray(map.rpm_bins) ? map.rpm_bins : [];
    const loads = Array.isArray(map.load_bins) ? map.load_bins : [];
    const cells = Array.isArray(map.cells) ? map.cells : [];
    if (!rpms.length || !loads.length) {
      setMessage("The bins for this vehicle are not known yet.", "warn");
      return;
    }
    const cell = 64;
    const left = 70;
    const top = 70;
    const canvas = document.createElement("canvas");
    canvas.width = left + rpms.length * cell + 12;
    canvas.height = top + loads.length * cell + 40;
    const context = canvas.getContext("2d");
    if (!context) {
      setMessage("This browser cannot draw the map to an image.", "warn");
      return;
    }
    context.fillStyle = "#0d1116";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = "#e8eef5";
    context.font = "bold 16px sans-serif";
    context.textAlign = "left";
    context.textBaseline = "top";
    const title =
      String(map.signal || "") === "rpm"
        ? "RPM and load coverage"
        : `${map.signal_label || map.signal || "Signal"} across RPM and load`;
    context.fillText(title, 10, 8);
    context.font = "12px sans-serif";
    context.fillStyle = "#9aa8b6";
    const window = state.days ? `last ${state.days} days` : "all time";
    context.fillText(`${map.samples || 0} samples · ${window} · ${chosenSources().join(", ") || "no source"}`, 10, 30);
    const busiest = cells.reduce((best, row) => {
      (row || []).forEach((entry) => {
        const value = Number(entry && entry.n);
        if (Number.isFinite(value) && value > best) best = value;
      });
      return best;
    }, 0);
    context.fillStyle = "#9aa8b6";
    rpms.forEach((rpm, columnIndex) => {
      context.fillText(String(Math.round(Number(rpm))), left + columnIndex * cell + 12, top - 22);
    });
    loads.forEach((load, rowIndex) => {
      context.fillText(String(Math.round(Number(load))), 10, top + rowIndex * cell + cell / 2 - 6);
      rpms.forEach((rpm, columnIndex) => {
        const entry = (cells[rowIndex] || [])[columnIndex] || null;
        const count = Number(entry && entry.n);
        const level = coverageLevel(count, busiest);
        drawCell(
          context,
          left + columnIndex * cell,
          top + rowIndex * cell,
          cell,
          cell,
          level.tone,
          Number.isFinite(count) && count > 0 ? String(count) : "",
        );
      });
    });
    canvas.toBlob((blob) => {
      if (!blob) {
        setMessage("This browser could not build the image.", "warn");
        return;
      }
      download(`${fileBase()}.png`, blob);
      setMessage("PNG downloaded.", "ok");
    }, "image/png");
  }

  /* ----------------------------------------------------------- network ---- */

  function query() {
    const parts = [];
    if (state.signal) parts.push(`signal=${encodeURIComponent(state.signal)}`);
    if (state.days) parts.push(`days=${encodeURIComponent(state.days)}`);
    const chosen = chosenSources();
    if (chosen.length && chosen.length < 3) parts.push(`sources=${chosen.join(",")}`);
    return parts.length ? `?${parts.join("&")}` : "";
  }

  function emptyMap() {
    const bins = state.map || {};
    const rpms = Array.isArray(bins.rpm_bins) ? bins.rpm_bins : [];
    const loads = Array.isArray(bins.load_bins) ? bins.load_bins : [];
    return {
      device_id: state.deviceId,
      signal: state.signal || "rpm",
      signal_label: (bins.signal_label && state.signal === bins.signal && bins.signal_label) || "",
      unit: bins.unit || "",
      signals: Array.isArray(bins.signals) ? bins.signals : [],
      rpm_bins: rpms,
      load_bins: loads,
      cells: loads.map(() => rpms.map(() => null)),
      samples: 0,
      sources: { live: 0, replay: 0, import: 0 },
      window: { from: null, to: null },
      coverage: { cells: 0, total: loads.length * rpms.length, pct: 0 },
    };
  }

  async function refresh() {
    if (destroyed) return;
    if (!state.deviceId) return;
    build();
    if (state.busy) return;
    const chosen = chosenSources();
    if (!chosen.length) {
      state.map = emptyMap();
      setMessage("No source is selected, so the map is empty.", "info");
      paint();
      return;
    }
    state.busy = true;
    setMessage("Loading the recorded coverage…", "info");
    try {
      const payload = await fetchJson(`/api/devices/${state.deviceId}/observed-map${query()}`);
      if (destroyed) return;
      state.map = payload || null;
      if (payload && payload.signal) state.signal = payload.signal;
      setMessage("", "info");
      paint();
    } catch (error) {
      if (!destroyed) report(error);
    } finally {
      state.busy = false;
    }
  }

  function destroy() {
    destroyed = true;
    cleanup.splice(0).forEach((remove) => {
      try {
        remove();
      } catch (error) {
        /* a removed node cannot throw, but never let cleanup break the page */
      }
    });
    if (nodes.shell && nodes.shell.parentNode) nodes.shell.parentNode.removeChild(nodes.shell);
    Object.keys(nodes).forEach((key) => {
      delete nodes[key];
    });
    mounted = false;
  }

  return { refresh, destroy, element: root };
}
