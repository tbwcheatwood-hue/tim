/**
 * Telemetry and Interface Module (T.I.M.) — module overview for Diagnose.
 *
 * Shows which control units answered, which refused, which timed out and which
 * were never asked, with the source of every answer (generic OBD-II or the
 * Honda-enhanced provider). A module that did not answer is never shown as
 * clean: only an answered module with zero codes may say that it reported no
 * codes.
 *
 * Read-only: this panel can ask for a scan and read the last one. It has no
 * clear, test, reset or write control, and the server has no route for one.
 */

/* ------------------------------------------------------------- helpers ---- */

/** Plain words and a tone for one module state. */
export function stateLabel(state) {
  switch (String(state || "").trim().toLowerCase()) {
    case "answered":
      return { text: "Answered", tone: "ok" };
    case "refused":
      return { text: "Refused", tone: "warn" };
    case "timeout":
      return { text: "Timed out", tone: "warn" };
    case "not_queried":
      return { text: "Not queried", tone: "muted" };
    case "unsupported":
      return { text: "Not supported", tone: "muted" };
    default:
      return { text: "Unknown", tone: "muted" };
  }
}

/** Name and tone for the provider that produced one result. */
export function providerBadge(source) {
  if (String(source || "").trim() === "honda-enhanced") {
    return { text: "Honda-enhanced", tone: "honda" };
  }
  return { text: "Generic OBD-II", tone: "generic" };
}

/**
 * Count of one code list. `null` means "not read", which is different from an
 * empty list: a module that did not answer has no count at all.
 */
export function codeListLabel(list) {
  if (list === null || list === undefined) return "Not read";
  const codes = Array.isArray(list) ? list : [];
  if (!codes.length) return "No codes";
  return codes.length === 1 ? "1 code" : `${codes.length} codes`;
}

/** Total codes across the three reported lists, or null when not read. */
export function moduleCodeTotal(module) {
  if (!module || module.state !== "answered") return null;
  const dtcs = module.dtcs || {};
  let total = 0;
  let seen = false;
  ["stored", "pending", "permanent"].forEach((key) => {
    const list = dtcs[key];
    if (Array.isArray(list)) {
      total += list.length;
      seen = true;
    }
  });
  return seen ? total : 0;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function stamp(value) {
  if (!value) return "Never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Unknown time";
  return date.toLocaleString();
}

/**
 * Compare one scan with the next older one, using the code lists.
 *
 * The route also returns new_codes and gone_codes, but those names are the
 * other way round: its "new" list holds the codes a scan no longer reports.
 * This panel builds its own difference from `codes` so each label is true.
 */
export function codeDiff(scan, older) {
  const codes = Array.isArray(scan && scan.codes) ? scan.codes.map(String) : [];
  if (!older) return { added: [], absent: [] };
  const before = Array.isArray(older.codes) ? older.codes.map(String) : [];
  return {
    added: codes.filter((code) => !before.includes(code)),
    absent: before.filter((code) => !codes.includes(code)),
  };
}

/* ------------------------------------------------------------- module ---- */

export function createModuleScan({ root, deviceId, fetchJson, onError } = {}) {
  if (!root || typeof root.appendChild !== "function") {
    return { refresh: async () => {}, destroy: () => {}, element: null };
  }

  const state = { scan: null, history: [], busy: false, message: "", tone: "info" };
  const cleanup = [];
  let destroyed = false;
  const nodes = {};

  function on(node, type, handler) {
    if (!node) return;
    node.addEventListener(type, handler);
    cleanup.push(() => node.removeEventListener(type, handler));
  }

  function button(label, className, handler) {
    const node = el("button", className || "ms-btn", label);
    node.type = "button";
    on(node, "click", handler);
    return node;
  }

  function chip(text, tone, title) {
    const node = el("span", `ms-chip ms-${tone || "muted"}`, text);
    if (title) node.title = title;
    return node;
  }

  function build() {
    root.replaceChildren();
    const shell = el("section", "ms-shell");
    shell.setAttribute("aria-label", "Module overview");

    const head = el("header", "ms-head");
    const titles = el("div");
    titles.append(el("h2", "ms-title", "Modules"));
    titles.append(
      el(
        "p",
        "ms-lede",
        "Which control units answered this vehicle, which did not, and where each result came from. Results belong to this profile only.",
      ),
    );
    head.append(titles);

    const actions = el("div", "ms-actions");
    nodes.scanButton = button("Scan modules", "ms-btn ms-primary", () => scan());
    nodes.scanButton.setAttribute("aria-describedby", "ms-note-readonly");
    actions.append(nodes.scanButton);
    head.append(actions);
    shell.append(head);

    const guards = el("ul", "ms-guards");
    ["Read-only: no clearing, tests or writes", "Every answer keeps its source", "A silent module is not a clean module"].forEach(
      (text) => guards.append(el("li", "ms-guard", text)),
    );
    shell.append(guards);

    nodes.status = el("p", "ms-status");
    nodes.status.setAttribute("role", "status");
    nodes.status.setAttribute("aria-live", "polite");
    nodes.status.id = "ms-note-readonly";
    shell.append(nodes.status);

    nodes.provider = el("div", "ms-provider");
    shell.append(nodes.provider);

    nodes.summary = el("div", "ms-summary");
    shell.append(nodes.summary);

    // Scan history: the stored scans, newest first. It is read-only and
    // folded away by default so the current result stays the first thing seen.
    nodes.history = el("details", "ms-history");
    const historyHead = el("summary", "ms-history-head", "Scan history");
    historyHead.title = "Earlier scans stored for this profile";
    nodes.history.append(historyHead);
    nodes.historyList = el("div", "ms-history-list");
    nodes.history.append(nodes.historyList);
    shell.append(nodes.history);

    nodes.list = el("div", "ms-modules");
    shell.append(nodes.list);

    nodes.notes = el("ul", "ms-notes");
    shell.append(nodes.notes);

    root.append(shell);
    nodes.shell = shell;
  }

  function paintProvider() {
    nodes.provider.replaceChildren();
    const scan = state.scan;
    if (!scan) return;
    const provider = scan.provider || {};
    const badge = providerBadge(provider.source);
    const row = el("div", "ms-provider-row");
    const label = provider.label || provider.id || "Unknown provider";
    row.append(el("span", "ms-provider-name", label));
    // Only add the source badge when it says something the name does not:
    // "Generic OBD-II · Generic OBD-II" reads like two providers.
    if (String(badge.text || "").trim().toLowerCase() !== String(label).trim().toLowerCase()) {
      row.append(chip(badge.text, badge.tone, "Where these results came from"));
    }
    const providerState = String(provider.state || "unknown");
    row.append(
      chip(
        providerState === "ready" ? "Ready" : providerState === "failed" ? "Failed" : "Not installed",
        providerState === "ready" ? "ok" : "warn",
      ),
    );
    nodes.provider.append(row);
    if (provider.reason) {
      nodes.provider.append(el("p", "ms-provider-reason", provider.reason));
    }
    nodes.provider.append(el("p", "ms-provider-stamp", `Last scan: ${stamp(scan.generated_at)}`));
  }

  function paintSummary() {
    nodes.summary.replaceChildren();
    const scan = state.scan;
    if (!scan) return;
    const summary = scan.summary || {};
    const items = [
      ["Modules", summary.modules, "muted"],
      ["Answered", summary.answered, "ok"],
      ["Refused", summary.refused, "warn"],
      ["Timed out", summary.timeout, "warn"],
      ["Not queried", summary.not_queried, "muted"],
      ["Codes reported", summary.faults_reported, summary.faults_reported ? "warn" : "muted"],
      // Modules that did not answer have no code result at all. Without this
      // counter a scan that read nothing still showed "0 codes reported".
      ["Codes not read", summary.faults_unknown, summary.faults_unknown ? "muted" : "muted"],
    ];
    items.forEach(([label, value, tone]) => {
      const box = el("div", `ms-count ms-${tone}`);
      box.append(el("span", "ms-count-value", Number.isFinite(Number(value)) ? Number(value) : 0));
      box.append(el("span", "ms-count-label", label));
      nodes.summary.append(box);
    });
  }

  function historyRow(scan, older) {
    const row = el("article", "ms-history-row");
    const answered = Number(scan.answered) || 0;
    const notQueried = Number(scan.not_queried) || 0;
    const total = answered + notQueried;
    const codes = Array.isArray(scan.codes) ? scan.codes.length : 0;

    const line = el("div", "ms-history-line");
    line.append(el("strong", "ms-history-time", stamp(scan.created_at)));
    line.append(el("span", "ms-muted", String(scan.provider_id || "unknown provider")));
    line.append(
      el(
        "span",
        "ms-history-count",
        total
          ? `${answered} of ${total} answered`
          : "No module was asked",
      ),
    );
    line.append(
      el(
        "span",
        "ms-history-count",
        notQueried
          ? `${notQueried} not read`
          : "No module was missed",
      ),
    );
    line.append(el("span", "ms-history-count", `${codes} code${codes === 1 ? "" : "s"} reported`));
    row.append(line);

    if (!older) {
      row.append(el("p", "ms-history-diff ms-muted", "The first stored scan for this profile, so there is nothing to compare it with."));
      return row;
    }
    const diff = codeDiff(scan, older);
    if (diff.added.length) {
      row.append(el("p", "ms-history-diff", `New since the previous scan: ${diff.added.join(", ")}`));
    }
    if (diff.absent.length) {
      row.append(el("p", "ms-history-diff", `No longer reported: ${diff.absent.join(", ")}`));
    }
    if (!diff.added.length && !diff.absent.length) {
      row.append(el("p", "ms-history-diff ms-muted", "The same codes as the previous scan."));
    }
    return row;
  }

  function paintHistory() {
    if (!nodes.historyList) return;
    nodes.historyList.replaceChildren();
    const rows = Array.isArray(state.history) ? state.history : [];
    if (!rows.length) {
      nodes.historyList.append(el("p", "ms-empty", "No scan stored yet."));
      return;
    }
    rows.forEach((scan, index) => nodes.historyList.append(historyRow(scan, rows[index + 1] || null)));
    if (rows.length > 1) {
      nodes.historyList.append(
        el("p", "ms-history-note ms-muted", "Only the scans stored for this profile are listed. Nothing here is sent to the vehicle."),
      );
    }
  }

  async function loadHistory() {
    if (!deviceId) return;
    try {
      const payload = await fetchJson(`/api/devices/${deviceId}/modules/scans?limit=10`);
      state.history = payload && Array.isArray(payload.scans) ? payload.scans : [];
      if (nodes.history) nodes.history.hidden = false;
    } catch (error) {
      // The history is a convenience: a failed fetch must not break the panel.
      state.history = [];
      if (nodes.history) nodes.history.hidden = true;
    }
    paintHistory();
  }

  function codeGroup(title, list, moduleAnswered) {
    const group = el("section", "ms-code-group");
    group.append(el("h4", "ms-code-title", title));
    if (!moduleAnswered) {
      group.append(el("p", "ms-muted", "Not read: this module did not answer."));
      return group;
    }
    if (!Array.isArray(list)) {
      group.append(el("p", "ms-muted", "The scan did not report this list."));
      return group;
    }
    if (!list.length) {
      group.append(el("p", "ms-muted", "None reported."));
      return group;
    }
    const table = el("table", "ms-code-table");
    const head = el("tr");
    head.append(el("th", null, "Code"));
    head.append(el("th", null, "Description"));
    head.append(el("th", null, "Status"));
    table.append(head);
    list.forEach((code) => {
      const row = el("tr");
      row.append(el("td", "ms-code", code.code || "—"));
      row.append(el("td", null, code.description || "No description reported"));
      row.append(el("td", null, code.status || "—"));
      table.append(row);
    });
    group.append(table);
    return group;
  }

  function readinessBlock(readiness) {
    const block = el("section", "ms-code-group");
    block.append(el("h4", "ms-code-title", "Readiness monitors"));
    if (!readiness) {
      block.append(el("p", "ms-muted", "This module did not report readiness."));
      return block;
    }
    const monitors = Array.isArray(readiness.monitors) ? readiness.monitors : [];
    if (!monitors.length) {
      block.append(el("p", "ms-muted", "No monitor was reported."));
      return block;
    }
    const list = el("ul", "ms-monitors");
    monitors.forEach((monitor) => {
      const item = el("li");
      const supported = monitor.status !== "unsupported";
      item.append(chip(supported ? String(monitor.status || "unknown") : "Not supported", supported ? "muted" : "muted"));
      item.append(el("span", null, monitor.name || "Unnamed monitor"));
      list.append(item);
    });
    block.append(list);
    block.append(
      el(
        "p",
        "ms-muted",
        readiness.ready
          ? "The module reports its readiness monitors complete. This is not a prediction that the car passes an inspection."
          : "The module reports readiness monitors that are not complete. A monitor that is not supported is never shown as ready.",
      ),
    );
    return block;
  }

  function freezeBlock(freeze) {
    const block = el("section", "ms-code-group");
    block.append(el("h4", "ms-code-title", "Freeze frame"));
    if (!Array.isArray(freeze) || !freeze.length) {
      block.append(el("p", "ms-muted", "No freeze frame was stored."));
      return block;
    }
    const table = el("table", "ms-code-table");
    const head = el("tr");
    head.append(el("th", null, "Code"));
    head.append(el("th", null, "Signal"));
    head.append(el("th", null, "Value"));
    table.append(head);
    freeze.forEach((row) => {
      const tr = el("tr");
      tr.append(el("td", "ms-code", row.code || "—"));
      tr.append(el("td", null, row.name || row.pid || "Signal"));
      tr.append(el("td", null, `${row.value === null || row.value === undefined ? "—" : row.value} ${row.unit || ""}`.trim()));
      table.append(tr);
    });
    block.append(table);
    return block;
  }

  function moduleCard(module) {
    const stateInfo = stateLabel(module.state);
    const badge = providerBadge(module.source);
    const card = el("details", "ms-module");
    card.dataset.state = String(module.state || "unknown");
    card.dataset.source = String(module.source || "");

    const summary = el("summary", "ms-module-head");
    summary.append(el("span", "ms-module-name", module.name || module.key || "Unnamed module"));
    summary.append(chip(stateInfo.text, stateInfo.tone));
    summary.append(chip(badge.text, badge.tone, "Source of this result"));
    if (Number.isFinite(Number(module.latency_ms)) && module.latency_ms !== null) {
      summary.append(el("span", "ms-latency", `${Number(module.latency_ms).toFixed(0)} ms`));
    }

    const total = moduleCodeTotal(module);
    if (module.state === "answered") {
      summary.append(
        el(
          "span",
          "ms-codes",
          total === 0 ? "No codes reported by this module" : `${total} code${total === 1 ? "" : "s"} reported`,
        ),
      );
    } else {
      summary.append(el("span", "ms-codes ms-muted", "Codes not read"));
    }
    card.append(summary);

    const body = el("div", "ms-module-body");
    if (module.detail) body.append(el("p", "ms-detail", module.detail));

    if (module.state === "answered") {
      const dtcs = module.dtcs || {};
      body.append(codeGroup("Stored", dtcs.stored, true));
      body.append(codeGroup("Pending", dtcs.pending, true));
      body.append(codeGroup("Permanent", dtcs.permanent, true));
      body.append(readinessBlock(module.readiness));
      body.append(freezeBlock(module.freeze));
    } else {
      body.append(
        el(
          "p",
          "ms-detail",
          `${stateInfo.text}: this module did not return data, so no code list, readiness or freeze frame exists for it.`,
        ),
      );
    }
    card.append(body);
    return card;
  }

  function paint() {
    if (destroyed) return;
    paintProvider();
    paintSummary();
    nodes.list.replaceChildren();
    const scan = state.scan;
    if (!scan || !Array.isArray(scan.modules) || !scan.modules.length) {
      nodes.list.append(el("p", "ms-empty", "No scan yet. Press Scan modules to ask the vehicle which units answer."));
    } else {
      scan.modules.forEach((module) => nodes.list.append(moduleCard(module)));
    }
    nodes.notes.replaceChildren();
    (scan && Array.isArray(scan.notes) ? scan.notes : []).forEach((note) => nodes.notes.append(el("li", "ms-note", note)));
    nodes.scanButton.disabled = state.busy;
    nodes.status.textContent = state.message || "Nothing is written to the vehicle by this screen.";
    nodes.status.dataset.tone = state.tone;
  }

  async function scan() {
    if (!deviceId || state.busy) return;
    state.busy = true;
    state.message = "Scanning modules… the adapter asks each unit in turn.";
    state.tone = "info";
    paint();
    try {
      const payload = await fetchJson(`/api/devices/${deviceId}/modules/scan`, { method: "POST" });
      if (payload) state.scan = payload;
      state.message = payload && payload.modules && payload.modules.length
        ? "Scan finished. Review what answered and what did not."
        : "The scan returned no module. The adapter may not be connected.";
      state.tone = "info";
    } catch (error) {
      state.message = `Scan failed: ${error && error.message ? error.message : String(error)}`;
      state.tone = "warn";
      if (onError) onError(error);
    } finally {
      state.busy = false;
      paint();
      await loadHistory();
    }
  }

  async function refresh() {
    if (!deviceId) return;
    try {
      const payload = await fetchJson(`/api/devices/${deviceId}/modules`);
      if (payload) state.scan = payload;
      if (!state.message) {
        state.message = state.scan && state.scan.generated_at
          ? "Showing the last scan stored for this profile."
          : "No scan has run for this profile yet.";
      }
    } catch (error) {
      state.message = `Could not load the last scan: ${error && error.message ? error.message : String(error)}`;
      state.tone = "warn";
      if (onError) onError(error);
    }
    paint();
    await loadHistory();
  }

  function destroy() {
    destroyed = true;
    cleanup.forEach((off) => off());
    cleanup.length = 0;
    if (nodes.shell && nodes.shell.parentNode === root) root.removeChild(nodes.shell);
    else root.replaceChildren();
    state.scan = null;
    state.history = [];
  }

  build();
  refresh();

  return { refresh, destroy, element: root };
}
