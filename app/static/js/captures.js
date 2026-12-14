/**
 * Telemetry and Interface Module (T.I.M.) — imported Honda captures.
 *
 * A capture is a file the owner recorded elsewhere and chose to import. This
 * panel lists them for one vehicle, shows the module result, the timeline with
 * its real time gaps, compares two captures of the same vehicle, and exports a
 * copy with the VIN redacted. Nothing here touches an adapter.
 */

export function gapLabel(gap, digits = 1) {
  if (!Array.isArray(gap) || gap.length !== 2) return "Time gap";
  const start = Number(gap[0]);
  const end = Number(gap[1]);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "Time gap";
  return `Gap ${start.toFixed(digits)} s to ${end.toFixed(digits)} s`;
}

export function durationLabel(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "No duration";
  if (value < 60) return `${value.toFixed(1)} s`;
  const minutes = Math.floor(value / 60);
  const rest = Math.round(value - minutes * 60);
  return `${minutes} min ${rest} s`;
}

export function moduleStateLabel(state) {
  return {
    answered: "Answered",
    refused: "Refused",
    timeout: "Timed out",
    not_queried: "Not queried",
    unsupported: "Not supported",
  }[state] || "Unknown state";
}

export function createCaptures({ root, deviceId, fetchJson, onError } = {}) {
  if (!root || typeof root.appendChild !== "function") {
    return { refresh: async () => {}, destroy: () => {}, element: null };
  }
  const state = { deviceId: String(deviceId || ""), captures: [], detail: null, compare: null, busy: false, message: "" };
  const cleanup = [];
  let destroyed = false;
  const nodes = {};

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const on = (node, type, handler) => {
    node.addEventListener(type, handler);
    cleanup.push(() => node.removeEventListener(type, handler));
  };
  const button = (text, cls, handler) => {
    const node = el("button", `cap-btn ${cls || ""}`.trim(), text);
    node.type = "button";
    on(node, "click", handler);
    return node;
  };

  function step(text, tone = "info") {
    state.message = text;
    if (nodes.status) {
      nodes.status.textContent = text;
      nodes.status.dataset.tone = tone;
    }
  }

  function build() {
    const shell = el("section", "cap-panel");
    shell.setAttribute("aria-label", "Imported captures");
    const head = el("header", "cap-head");
    head.append(el("h2", "cap-title", "Imported recordings"));
    head.append(
      el(
        "p",
        "cap-lede",
        "Import a scan or drive capture from this vehicle. A file is checked before it is stored; a VIN is redacted on export."
      )
    );
    nodes.status = el("p", "cap-status", "No capture selected.");
    nodes.status.setAttribute("role", "status");
    nodes.status.setAttribute("aria-live", "polite");
    head.append(nodes.status);
    shell.append(head);

    const importRow = el("div", "cap-row");
    nodes.file = document.createElement("input");
    nodes.file.type = "file";
    nodes.file.accept = "application/json,.json";
    nodes.file.id = "cap-file";
    const label = el("label", "cap-file-label", "Capture file (.json)");
    label.setAttribute("for", "cap-file");
    importRow.append(label, nodes.file, button("Import", "cap-import", doImport));
    shell.append(importRow);

    nodes.list = el("div", "cap-list");
    nodes.list.setAttribute("aria-label", "Stored captures");
    shell.append(nodes.list);

    nodes.detailBox = el("div", "cap-detail");
    shell.append(nodes.detailBox);

    nodes.exportBox = el("div", "cap-export");
    shell.append(nodes.exportBox);

    const backupRow = el("div", "cap-row");
    backupRow.append(
      button("Download vehicle backup", "", downloadBundle),
      el(
        "span",
        "cap-hint",
        "Profile, specs, maintenance, maps and every capture with its VIN redacted, in one file."
      )
    );
    shell.append(backupRow);

    shell.append(
      el(
        "p",
        "cap-note",
        "Captures are read-only records. Imported data never becomes live telemetry, and a capture from another vehicle is refused."
      )
    );
    nodes.shell = shell;
    root.append(shell);
  }

  function paintList() {
    nodes.list.replaceChildren();
    if (!state.captures.length) {
      nodes.list.append(el("p", "cap-hint", "No captures for this vehicle yet."));
      return;
    }
    state.captures.forEach((item) => {
      const card = el("article", "cap-card");
      const name = item.label ? item.label : item.filename;
      const title = el("h3", "cap-card-title", `${item.kind === "drive" ? "Drive" : "Scan"} · ${name}`);
      card.append(title);
      const bits = [
        `${item.samples} samples`,
        `${item.modules} modules`,
        `provider ${item.provider && item.provider.id ? item.provider.id : "unknown"}`,
        item.vehicle && item.vehicle.vin ? `VIN ${item.vehicle.vin}` : "no VIN stored",
      ];
      if (item.label) bits.unshift(item.filename);
      card.append(el("p", "cap-meta", bits.join(" · ")));
      if (item.note) card.append(el("p", "cap-note-line", item.note));
      const actions = el("div", "cap-row");
      actions.append(button("Open", "cap-open", () => open(item.id)));
      if (item.kind === "drive") {
        actions.append(button("Replay in bay", "", () => replayCapture(item)));
      }
      actions.append(button("Export copy", "", () => exportCapture(item.id)));
      actions.append(button("Compare with…", "", () => chooseBaseline(item.id)));
      actions.append(button("Edit label", "", () => editLabel(item)));
      actions.append(button("Delete", "cap-danger", () => deleteCapture(item)));
      card.append(actions);
      nodes.list.append(card);
    });
  }

  async function refresh() {
    if (destroyed) return;
    try {
      const payload = await fetchJson(`/api/devices/${state.deviceId}/captures`);
      state.captures = (payload && payload.captures) || [];
      paintList();
    } catch (error) {
      step(error.message || String(error), "warn");
      onError && onError(error);
    }
  }

  async function postCapture(form) {
    // The route answers 409 with a JSON body that says why, so read the body
    // here instead of letting fetchJson turn it into a bare message.
    const response = await fetch(`/api/devices/${state.deviceId}/captures`, { method: "POST", body: form });
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = null;
    }
    return { response, payload };
  }

  async function doImport() {
    if (!nodes.file || !nodes.file.files || !nodes.file.files[0]) {
      step("Choose a capture file first.", "warn");
      return;
    }
    const form = new FormData();
    form.append("file", nodes.file.files[0]);
    try {
      let { response, payload } = await postCapture(form);
      if (response.status === 409 && payload && payload.reason === "vin-no-profile") {
        // A VIN in the file and no VIN on the profile is not proof of a match,
        // so the owner has to say yes once.
        const ask = `${payload.detail}\n\nImport it into this vehicle anyway?`;
        const accepted =
          typeof window === "undefined" || typeof window.confirm !== "function" || window.confirm(ask);
        if (!accepted) {
          step("Import cancelled. The capture was not stored.", "warn");
          return;
        }
        form.append("force", "true");
        ({ response, payload } = await postCapture(form));
      }
      if (!response.ok) {
        const detail = (payload && payload.detail) || `server answered ${response.status}`;
        step(`Import refused: ${detail}`, "warn");
        return;
      }
      nodes.file.value = "";
      const name = payload && payload.capture ? payload.capture.filename : "the capture";
      step(`Imported ${name}.`, "ok");
      await refresh();
    } catch (error) {
      step(`Import refused: ${error.message || String(error)}`, "warn");
    }
  }

  async function editLabel(item) {
    if (typeof window === "undefined" || typeof window.prompt !== "function") return;
    const label = window.prompt("Label for this capture (empty removes it)", item.label || "");
    if (label === null) return;
    const note = window.prompt("Note (empty removes it)", item.note || "");
    if (note === null) return;
    try {
      await fetchJson(`/api/captures/${item.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label, note }),
      });
      step(label ? `Label saved: ${label}.` : "Label removed.", "ok");
      await refresh();
    } catch (error) {
      step(`Label not saved: ${error.message || String(error)}`, "warn");
    }
  }

  async function downloadBundle() {
    try {
      const response = await fetch(`/api/devices/${state.deviceId}/export-bundle`);
      if (!response.ok) throw new Error(`server answered ${response.status}`);
      const blob = await response.blob();
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `tim-vehicle-${state.deviceId}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      step("Vehicle backup downloaded. Every VIN in it is redacted.", "ok");
    } catch (error) {
      step(`Backup not downloaded: ${error.message || String(error)}`, "warn");
    }
  }

  async function replayCapture(item) {
    try {
      await fetchJson(`/api/devices/${state.deviceId}/captures/${item.id}/replay`, { method: "POST" });
      step(`Replaying ${item.label || item.filename} in the bay. The bay view shows the imported samples.`, "ok");
    } catch (error) {
      step(`Replay refused: ${error.message || String(error)}`, "warn");
    }
  }

  async function deleteCapture(item) {
    const name = String(item.filename || "this capture");
    const ask =
      `Delete ${name}? Its samples leave the observed engine map. ` +
      "This cannot be undone.";
    if (typeof window !== "undefined" && typeof window.confirm === "function" && !window.confirm(ask)) return;
    try {
      await fetchJson(`/api/captures/${item.id}`, { method: "DELETE" });
      if (state.detail && state.detail.capture && Number(state.detail.capture.id) === Number(item.id)) {
        state.detail = null;
        nodes.detailBox.replaceChildren();
      }
      state.compare = null;
      nodes.exportBox.replaceChildren();
      step(`Deleted ${name}. Its samples are no longer in the observed map.`, "ok");
      await refresh();
    } catch (error) {
      step(`Delete failed: ${error.message || String(error)}`, "warn");
    }
  }

  async function open(captureId) {
    try {
      const payload = await fetchJson(`/api/captures/${captureId}`);
      state.detail = payload;
      paintDetail();
    } catch (error) {
      step(error.message || String(error), "warn");
    }
  }

  function paintDetail() {
    nodes.detailBox.replaceChildren();
    const detail = state.detail;
    if (!detail) return;
    const capture = detail.capture;
    nodes.detailBox.append(el("h3", "cap-card-title", `${capture.filename}`));
    nodes.detailBox.append(
      el(
        "p",
        "cap-meta",
        `${durationLabel(detail.duration_s)} · ${detail.timeline.length} samples · ${detail.gaps.length} time ${
          detail.gaps.length === 1 ? "gap" : "gaps"
        }`
      )
    );

    if (capture.modules.length) {
      const table = el("table", "cap-table");
      const head = el("tr");
      ["Module", "State", "Source", "Codes", "Readiness"].forEach((name) => {
        const th = el("th", "", name);
        th.scope = "col";
        head.append(th);
      });
      table.append(head);
      capture.modules.forEach((module) => {
        const row = el("tr");
        const codes = module.dtcs || {};
        const count =
          (codes.stored || []).length + (codes.pending || []).length + (codes.permanent || []).length;
        row.append(el("td", "", module.name || module.key));
        row.append(el("td", "", moduleStateLabel(module.state)));
        row.append(el("td", "", module.source || "unknown"));
        row.append(el("td", "", module.state === "answered" ? `${count} codes` : "Codes not read"));
        const readiness = module.readiness;
        row.append(
          el("td", "", readiness && Array.isArray(readiness.monitors) ? `${readiness.monitors.length} monitors` : "Not reported")
        );
        table.append(row);
      });
      nodes.detailBox.append(table);
    } else {
      nodes.detailBox.append(el("p", "cap-hint", "This capture holds no module results."));
    }

    if (detail.gaps.length) {
      const gaps = el("ul", "cap-gaps");
      detail.gaps.slice(0, 12).forEach((gap) => gaps.append(el("li", "", gapLabel(gap))));
      nodes.detailBox.append(gaps);
    }
  }

  function chooseBaseline(captureId) {
    const others = state.captures.filter((item) => item.id !== captureId);
    if (!others.length) {
      step("Import a second capture of this vehicle to compare against.", "warn");
      return;
    }
    if (others.length === 1) {
      runCompare(captureId, others[0].id);
      return;
    }
    // More than one candidate: let the user pick instead of guessing.
    const box = el("div", "cap-row");
    const select = document.createElement("select");
    select.setAttribute("aria-label", "Compare with capture");
    others.forEach((item) => {
      const option = document.createElement("option");
      option.value = String(item.id);
      option.textContent = `${item.kind === "drive" ? "Drive" : "Scan"} · ${item.filename}`;
      select.append(option);
    });
    box.append(select, button("Compare", "", () => runCompare(captureId, Number(select.value))));
    nodes.exportBox.replaceChildren(box);
    step("Choose the capture to compare against.", "info");
  }

  async function runCompare(captureId, baselineId) {
    try {
      const payload = await fetchJson(
        `/api/devices/${state.deviceId}/captures/compare?capture=${captureId}&baseline=${baselineId}`
      );
      state.compare = payload;
      paintCompare();
    } catch (error) {
      step(error.message || String(error), "warn");
    }
  }

  function paintCompare() {
    nodes.exportBox.replaceChildren();
    const compare = state.compare;
    if (!compare) return;
    nodes.exportBox.append(el("h3", "cap-card-title", "Health summary"));
    // Name the two files: "baseline" and "this capture" alone do not say which
    // recording is which once more than one is imported.
    const name = (id) => {
      const found = state.captures.find((item) => item.id === id);
      return found ? found.filename : `capture ${id}`;
    };
    nodes.exportBox.append(
      el("p", "cap-meta", `Baseline: ${name(compare.baseline)} · Compared: ${name(compare.capture)}`),
    );
    const table = el("table", "cap-table");
    const head = el("tr");
    ["Signal", "Baseline", "This capture", "Change"].forEach((name) => {
      const th = el("th", "", name);
      th.scope = "col";
      head.append(th);
    });
    table.append(head);
    compare.signals.slice(0, 12).forEach((row) => {
      const tr = el("tr");
      tr.append(el("td", "", row.signal));
      tr.append(el("td", "", String(row.baseline)));
      tr.append(el("td", "", String(row.current)));
      tr.append(el("td", "", row.delta_pct === null ? `${row.delta}` : `${row.delta} (${row.delta_pct}%)`));
      table.append(tr);
    });
    nodes.exportBox.append(table);
    if (compare.codes_added.length) {
      nodes.exportBox.append(el("p", "cap-warn", `Codes added: ${compare.codes_added.join(", ")}`));
    }
    if (compare.codes_gone.length) {
      nodes.exportBox.append(el("p", "cap-ok", `Codes gone: ${compare.codes_gone.join(", ")}`));
    }
    nodes.exportBox.append(el("p", "cap-note", compare.note));
  }

  async function exportCapture(captureId) {
    try {
      const payload = await fetchJson(`/api/captures/${captureId}/export`);
      const blob = new Blob([JSON.stringify(payload.document, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = payload.filename;
      link.click();
      URL.revokeObjectURL(url);
      step("Exported with the VIN redacted.", "ok");
    } catch (error) {
      step(error.message || String(error), "warn");
    }
  }

  function destroy() {
    destroyed = true;
    cleanup.forEach((fn) => fn());
    cleanup.length = 0;
    if (nodes.shell && nodes.shell.parentNode) nodes.shell.parentNode.removeChild(nodes.shell);
  }

  build();
  refresh();
  return { refresh, destroy, element: root };
}
