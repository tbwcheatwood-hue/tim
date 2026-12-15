/**
 * Telemetry and Interface Module (T.I.M.) — Parts & Diagrams workspace.
 *
 * Manifests and PDFs stay on this machine. A saved figure is a page reference
 * plus a crop rectangle and optional legend links. The PDF is never changed.
 */
import { DiagramViewer } from "/static/js/diagram-viewer.js";

const body = document.body;
const deviceId = body.dataset.deviceId;

const manualList = document.getElementById("manual-list");
const manualForm = document.getElementById("manual-upload");
const manualFile = document.getElementById("manual-file");
const manualNote = document.getElementById("manual-note");
const figureList = document.getElementById("figure-list");
const figureEmpty = document.getElementById("figure-empty");
const viewerTitle = document.getElementById("viewer-title");
const viewerEmpty = document.getElementById("viewer-empty");
const viewerHint = document.getElementById("viewer-hint");
const pageLabel = document.getElementById("page-label");
const pageJump = document.getElementById("page-jump");
const pageSearch = document.getElementById("page-search");
const suggestions = document.getElementById("page-suggestions");
const saveNote = document.getElementById("save-note");
const openPage = document.getElementById("open-page");
const detail = document.getElementById("figure-detail");
const detailTitle = document.getElementById("detail-title");
const legendList = document.getElementById("legend-list");
const legendForm = document.getElementById("legend-form");
const legendSuggestions = document.getElementById("legend-suggestions");
const specList = document.getElementById("spec-list");
const specEmpty = document.getElementById("spec-empty");
const pinLayer = document.getElementById("pin-layer");
const pinForm = document.getElementById("pin-form");
const pinNote = document.getElementById("pin-note");
const annotationList = document.getElementById("annotation-list");

const viewer = new DiagramViewer({
  stage: document.getElementById("diagram-stage"),
  wrap: document.getElementById("diagram-wrap"),
  canvas: document.getElementById("diagram-canvas"),
  cropBox: document.getElementById("crop-box"),
  pinLayer,
  onChange: () => updatePageBar(),
  onCrop: (crop) => {
    pendingCrop = crop;
    saveNote.textContent = "Crop marked. Press Save crop.";
  },
  onPinPlaced: (point, pageIndex) => savePin(point, pageIndex),
  onPinClick: (annotation) => {
    selectedAnnotationId = annotation.id;
    renderAnnotations();
  },
});

let manuals = [];
let figures = [];
let annotations = [];
let selectedAnnotationId = null;
let activeFigure = null;
let activeManualId = null;
let pendingCrop = null;

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || response.statusText || "Request failed");
  }
  return response.json();
}

function note(text, className = "muted", tag = "li") {
  const item = document.createElement(tag);
  item.className = className;
  item.textContent = text;
  return item;
}

function fileUrl(manualId) {
  return `/api/manuals/${manualId}/file`;
}

const PIN_KIND_LABELS = { torque: "Torque", part: "Part", note: "Note" };

async function loadAnnotations() {
  if (!activeFigure) {
    annotations = [];
    selectedAnnotationId = null;
    viewer.setAnnotations([], null);
    renderAnnotations();
    return;
  }
  const figureId = activeFigure.id;
  try {
    const data = await api(`/api/figures/${figureId}/annotations`);
    if (!activeFigure || activeFigure.id !== figureId) return;
    annotations = data.annotations || [];
  } catch (error) {
    annotations = [];
  }
  if (selectedAnnotationId != null && !annotations.some((item) => item.id === selectedAnnotationId)) {
    selectedAnnotationId = null;
  }
  viewer.setAnnotations(annotations, selectedAnnotationId);
  renderAnnotations();
}

function renderAnnotations() {
  annotationList.innerHTML = "";
  if (!activeFigure) {
    annotationList.append(note("Select a saved diagram to see its pins."));
    return;
  }
  if (!annotations.length) {
    annotationList.append(note("No pin yet. Type a torque value, part number, or note, then place it on the page."));
    return;
  }
  annotations.forEach((annotation) => {
    const item = document.createElement("li");
    item.className = "pin-item";
    if (annotation.id === selectedAnnotationId) item.classList.add("selected");
    const pick = document.createElement("button");
    pick.type = "button";
    pick.className = `pin-chip pin-chip-${annotation.kind || "note"}`;
    pick.textContent = `${PIN_KIND_LABELS[annotation.kind] || annotation.kind || "Note"}: ${annotation.text}`;
    pick.addEventListener("click", () => {
      selectedAnnotationId = selectedAnnotationId === annotation.id ? null : annotation.id;
      viewer.setAnnotations(annotations, selectedAnnotationId);
      renderAnnotations();
    });
    const where = document.createElement("span");
    where.className = "muted small";
    where.textContent = ` page ${annotation.page_index + 1}`;
    item.append(pick, where);
    if (annotation.id === selectedAnnotationId) {
      const drop = document.createElement("button");
      drop.type = "button";
      drop.className = "tactile";
      drop.textContent = "Delete pin";
      drop.addEventListener("click", async () => {
        try {
          await api(`/api/annotations/${annotation.id}`, { method: "DELETE" });
          pinNote.textContent = `Removed pin \"${annotation.text}\".`;
          selectedAnnotationId = null;
          await loadAnnotations();
        } catch (error) {
          pinNote.textContent = error.message;
        }
      });
      item.append(drop);
    }
    annotationList.append(item);
  });
}

async function savePin(point, pageIndex) {
  if (!activeFigure) {
    pinNote.textContent = "Select a saved diagram first.";
    return;
  }
  const kind = pinForm.elements.kind.value;
  const text = pinForm.elements.text.value.trim();
  if (!text) {
    pinNote.textContent = "Type the pin text first.";
    return;
  }
  try {
    const created = await api(`/api/figures/${activeFigure.id}/annotations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        page_index: pageIndex,
        x: Math.round(point.x * 10000) / 10000,
        y: Math.round(point.y * 10000) / 10000,
        kind,
        text,
      }),
    });
    annotations = [...annotations, created];
    selectedAnnotationId = created.id;
    pinForm.reset();
    viewer.setAnnotations(annotations, selectedAnnotationId);
    renderAnnotations();
    pinNote.textContent = `Pinned \"${created.text}\" on page ${created.page_index + 1}.`;
  } catch (error) {
    pinNote.textContent = error.message;
  }
}

function manualById(manualId) {
  return manuals.find((manual) => manual.id === Number(manualId)) || null;
}

function updatePageBar() {
  const total = viewer.pageCount;
  pageLabel.textContent = total ? `Page ${viewer.pageIndex + 1} / ${total}` : "Page –";
  pageJump.value = String(viewer.pageIndex + 1);
  const manual = manualById(activeManualId);
  if (manual) {
    openPage.href = `/viewer/${deviceId}?manual_id=${manual.id}&page=${viewer.pageIndex + 1}`;
    openPage.classList.remove("disabled");
  } else {
    openPage.href = "#";
    openPage.classList.add("disabled");
  }
  viewerEmpty.hidden = Boolean(viewer.page);
  viewerHint.hidden = !viewer.page;
}

function renderManuals() {
  manualList.innerHTML = "";
  if (!manuals.length) {
    manualList.append(note("Add a manual when none is attached."));
  }
  manuals.forEach((manual) => {
    const item = document.createElement("li");
    const pick = document.createElement("button");
    pick.type = "button";
    pick.className = "linkish";
    pick.textContent = `${manual.filename} (${manual.page_count} pages)`;
    pick.addEventListener("click", () => selectManual(manual.id));
    item.append(pick);
    if (manual.file_missing) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.dataset.tone = "bad";
      badge.textContent = "File missing";
      const relink = document.createElement("button");
      relink.type = "button";
      relink.className = "tactile";
      relink.textContent = "Relink file";
      relink.addEventListener("click", () => relinkManual(manual));
      item.append(badge, relink);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "tactile";
    remove.textContent = "Remove";
    remove.addEventListener("click", async () => {
      const diagramCount = figures.filter((figure) => figure.manual_id === manual.id).length;
      const extra = diagramCount
        ? `This also deletes ${diagramCount} saved diagram(s) from this manual and removes the source page from its specs.`
        : "Specs that point to this manual keep their values but lose the source page.";
      if (!confirm(`Remove ${manual.filename}? ${extra}`)) return;
      try {
        await api(`/api/manuals/${manual.id}`, { method: "DELETE" });
        if (activeManualId === manual.id) {
          activeManualId = null;
          pendingCrop = null;
          viewer.clear();
          viewerTitle.textContent = "Select a diagram";
          viewerEmpty.hidden = false;
          viewerEmpty.textContent = "Add a manual to start. Then pick a page and save the figure you use.";
        }
        if (activeFigure && activeFigure.manual_id === manual.id) {
          activeFigure = null;
          annotations = [];
          selectedAnnotationId = null;
          renderDetail();
          loadAnnotations();
        }
        legendSuggestions.innerHTML = "";
        await refresh();
        updatePageBar();
        manualNote.textContent = `Removed ${manual.filename}.`;
      } catch (error) {
        manualNote.textContent = error.message;
      }
    });
    item.append(remove);
    manualList.append(item);
  });
}

function renderFigures() {
  figureList.innerHTML = "";
  figureEmpty.hidden = figures.length > 0;
  figures.forEach((figure) => {
    const item = document.createElement("li");
    const pick = document.createElement("button");
    pick.type = "button";
    pick.className = "linkish";
    pick.textContent = figure.title;
    pick.addEventListener("click", () => selectFigure(figure));
    const meta = document.createElement("span");
    meta.className = "muted small";
    meta.textContent = ` page ${figure.page_index + 1}${figure.printed_page ? ` (printed ${figure.printed_page})` : ""}`;
    item.append(pick, meta);
    if (figure.manual_missing) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.dataset.tone = "bad";
      badge.textContent = "Source missing";
      item.append(badge);
    }
    figureList.append(item);
  });
}

function renderDetail() {
  detail.innerHTML = "";
  legendList.innerHTML = "";
  if (!activeFigure) {
    detailTitle.textContent = "Source";
    detail.append(note("Select a diagram when none is saved.", "muted", "p"));
    return;
  }
  detailTitle.textContent = "Source";
  const titleLabel = document.createElement("label");
  titleLabel.textContent = "Figure title";
  const titleInput = document.createElement("input");
  titleInput.value = activeFigure.title;
  titleLabel.append(titleInput);
  const printedLabel = document.createElement("label");
  printedLabel.textContent = "Printed page label";
  const printedInput = document.createElement("input");
  printedInput.value = activeFigure.printed_page || "";
  printedInput.placeholder = "e.g. 6-12";
  printedLabel.append(printedInput);
  const save = document.createElement("button");
  save.type = "button";
  save.className = "tactile";
  save.textContent = "Save details";
  save.addEventListener("click", async () => {
    try {
      activeFigure = await api(`/api/figures/${activeFigure.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: titleInput.value, printed_page: printedInput.value }),
      });
      await refresh();
      selectFigure(activeFigure);
      saveNote.textContent = "Details saved.";
    } catch (error) {
      saveNote.textContent = error.message;
    }
  });
  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "tactile";
  remove.textContent = "Delete diagram";
  remove.addEventListener("click", async () => {
    if (!confirm(`Delete the saved diagram "${activeFigure.title}"? The PDF stays as it is.`)) return;
    try {
      await api(`/api/figures/${activeFigure.id}`, { method: "DELETE" });
      activeFigure = null;
      await refresh();
      renderDetail();
      loadAnnotations();
      saveNote.textContent = "Diagram deleted.";
    } catch (error) {
      saveNote.textContent = error.message;
    }
  });
  const facts = document.createElement("p");
  facts.className = "muted small";
  const manual = manualById(activeFigure.manual_id);
  facts.textContent = [
    manual ? manual.filename : "Manual missing",
    `PDF page ${activeFigure.page_index + 1}`,
    activeFigure.printed_page ? `printed ${activeFigure.printed_page}` : "no printed label",
    `crop ${Math.round(activeFigure.crop.x * 100)}%, ${Math.round(activeFigure.crop.y * 100)}%, ${Math.round(activeFigure.crop.w * 100)}% × ${Math.round(activeFigure.crop.h * 100)}%`,
  ].join(" · ");
  detail.append(titleLabel, printedLabel, save, facts, remove);

  if (!activeFigure.legend.length) {
    legendList.append(note("No callout is linked yet. Link only what the manual documents."));
  }
  activeFigure.legend.forEach((entry, index) => {
    const item = document.createElement("li");
    const text = document.createElement("span");
    text.textContent = `${entry.label || "(no label)"} → ${entry.entry || "(blank)"}${entry.part_number ? ` · ${entry.part_number}` : ""}`;
    const drop = document.createElement("button");
    drop.type = "button";
    drop.className = "tactile";
    drop.textContent = "Remove";
    drop.addEventListener("click", async () => {
      const legend = activeFigure.legend.filter((_, position) => position !== index);
      try {
        activeFigure = await api(`/api/figures/${activeFigure.id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ legend }),
        });
        renderDetail();
      } catch (error) {
        saveNote.textContent = error.message;
      }
    });
    item.append(text, drop);
    legendList.append(item);
  });
}

function renderSpecs(specs) {
  specList.innerHTML = "";
  specEmpty.hidden = specs.length > 0;
  specs.forEach((spec) => {
    const item = document.createElement("li");
    const text = document.createElement("span");
    const unit = spec.unit ? ` ${spec.unit}` : "";
    const page = spec.source_page ? `, page ${spec.source_page}` : "";
    text.textContent = `${spec.name}: ${spec.value}${unit} (${spec.verified ? "verified" : "unverified"}${page})`;
    item.append(text);
    if (!spec.verified) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "tactile";
      button.textContent = "Verify";
      button.addEventListener("click", async () => {
        try {
          await api(`/api/specs/${spec.id}/verify`, { method: "POST" });
          await refresh();
          loadLegendSuggestions();
        } catch (error) {
          manualNote.textContent = error.message;
        }
      });
      item.append(button);
    }
    specList.append(item);
  });
}

let legendTimer = null;
async function loadLegendSuggestions() {
  legendSuggestions.innerHTML = "";
  const manual = manualById(activeManualId);
  if (!manual) return;
  const params = new URLSearchParams({ q: legendForm.elements.entry.value.trim(), manual_id: String(manual.id) });
  try {
    const data = await api(`/api/devices/${deviceId}/legend?${params.toString()}`);
    if (!data.entries.length) {
      legendSuggestions.append(note("No documented entry found. Leave the fields blank.", "muted"));
      return;
    }
    data.entries.slice(0, 8).forEach((item) => {
      const entry = document.createElement("li");
      const pick = document.createElement("button");
      pick.type = "button";
      pick.className = "linkish";
      pick.textContent = item.entry;
      pick.addEventListener("click", () => {
        legendForm.elements.entry.value = item.entry;
        if (item.part_number) legendForm.elements.part_number.value = item.part_number;
        legendSuggestions.innerHTML = "";
      });
      const source = document.createElement("span");
      source.className = "muted small";
      const page = item.page_index != null ? `, page ${item.page_index + 1}` : "";
      source.textContent = ` ${item.source}${page}`;
      entry.append(pick, source);
      legendSuggestions.append(entry);
    });
  } catch (error) {
    legendSuggestions.innerHTML = "";
  }
}

async function refresh() {
  const payload = await api(`/api/devices/${deviceId}`);
  manuals = payload.manuals || [];
  figures = payload.figures || [];
  renderManuals();
  renderFigures();
  renderSpecs(payload.specs || []);
  if (!manuals.length) {
    manualNote.textContent = "Add a manual when none is attached.";
  }
}

async function goToPage(index) {
  pendingCrop = null;
  saveNote.textContent = "";
  await viewer.setPage(index);
}

async function selectManual(manualId) {
  const manual = manualById(manualId);
  if (!manual) return;
  activeManualId = manual.id;
  activeFigure = null;
  pendingCrop = null;
  viewerTitle.textContent = manual.filename;
  renderDetail();
  loadAnnotations();
  if (manual.file_missing) {
    viewer.clear();
    viewerEmpty.hidden = false;
    viewerEmpty.textContent = "The PDF for this manual is missing. Relink the file to open it again.";
    return;
  }
  try {
    await viewer.open(fileUrl(manual.id), 0);
    viewerEmpty.textContent = "Add a manual to start. Then pick a page and save the figure you use.";
  } catch (error) {
    viewerEmpty.hidden = false;
    viewerEmpty.textContent = `This PDF could not be opened: ${error.message}`;
  }
}

async function selectFigure(figure) {
  activeFigure = figure;
  activeManualId = figure.manual_id;
  pendingCrop = null;
  viewerTitle.textContent = figure.title;
  selectedAnnotationId = null;
  renderDetail();
  loadLegendSuggestions();
  loadAnnotations();
  const manual = manualById(figure.manual_id);
  if (!manual || manual.file_missing) {
    viewer.clear();
    viewerEmpty.hidden = false;
    viewerEmpty.textContent = "The source PDF is missing. Relink it to open this diagram again.";
    return;
  }
  try {
    await viewer.open(fileUrl(manual.id), figure.page_index);
    await viewer.zoomToCrop(figure.crop);
  } catch (error) {
    viewer.clear();
    viewerEmpty.hidden = false;
    viewerEmpty.textContent = `This PDF could not be opened: ${error.message}`;
  }
}

async function saveFigure({ crop, title }) {
  const manual = manualById(activeManualId);
  if (!manual) {
    saveNote.textContent = "Pick a manual first.";
    return;
  }
  const printed = await viewer.suggestPrintedPage();
  try {
    const figure = await api(`/api/devices/${deviceId}/figures`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        manual_id: manual.id,
        title,
        page_index: viewer.pageIndex,
        printed_page: printed || null,
        crop,
      }),
    });
    await refresh();
    await selectFigure(figure);
    saveNote.textContent = `Saved "${figure.title}".`;
  } catch (error) {
    saveNote.textContent = error.message;
  }
}

async function relinkManual(manual) {
  const input = document.createElement("input");
  input.type = "file";
  input.accept = "application/pdf,.pdf";
  input.addEventListener("change", async () => {
    const file = input.files && input.files[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    const describe = (result) => {
      const match = result.verified ? "The file matches the original manual." : "It differs from the original manual.";
      let text = `Relinked ${result.manual.filename}. ${match} Page count is ${result.page_count}.`;
      if (result.adjusted_figures) {
        text += ` ${result.adjusted_figures} saved diagram(s) moved to the last page.`;
      }
      return text;
    };
    try {
      const result = await api(`/api/manuals/${manual.id}/relink`, { method: "POST", body: form });
      await refresh();
      manualNote.textContent = describe(result);
    } catch (error) {
      if (/Confirm to replace it anyway/.test(error.message) && confirm(error.message)) {
        const retry = new FormData();
        retry.append("file", file);
        try {
          const result = await api(`/api/manuals/${manual.id}/relink?confirm_page_count=true`, { method: "POST", body: retry });
          await refresh();
          manualNote.textContent = describe(result);
        } catch (second) {
          manualNote.textContent = second.message;
        }
        return;
      }
      manualNote.textContent = error.message;
    }
  });
  input.click();
}

async function suggestPages() {
  const query = pageSearch.value.trim();
  suggestions.innerHTML = "";
  const params = new URLSearchParams({ q: query });
  if (activeManualId) params.set("manual_id", String(activeManualId));
  try {
    const data = await api(`/api/devices/${deviceId}/pages/suggest?${params.toString()}`);
    if (!data.suggestions.length) {
      suggestions.append(note("No page matched. Pick the page by hand."));
      return;
    }
    data.suggestions.forEach((item) => {
      const entry = document.createElement("li");
      const pick = document.createElement("button");
      pick.type = "button";
      pick.className = "linkish";
      pick.textContent = `Page ${item.page_num} · ${item.reason}`;
      pick.addEventListener("click", async () => {
        activeManualId = item.manual_id;
        pendingCrop = null;
        await viewer.open(fileUrl(item.manual_id), item.page_index);
        viewerTitle.textContent = manualById(item.manual_id)?.filename || "Manual";
      });
      const snippet = document.createElement("span");
      snippet.className = "muted small";
      snippet.textContent = ` ${item.snippet}`;
      entry.append(pick, snippet);
      suggestions.append(entry);
    });
  } catch (error) {
    suggestions.append(note(error.message));
  }
}

manualForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = manualFile.files && manualFile.files[0];
  if (!file) {
    manualNote.textContent = "Choose a PDF first.";
    return;
  }
  const form = new FormData();
  form.append("file", file);
  try {
    const manual = await api(`/api/devices/${deviceId}/manuals`, { method: "POST", body: form });
    manualForm.reset();
    await refresh();
    manualNote.textContent = `Added ${manual.filename}.`;
    await selectManual(manual.id);
  } catch (error) {
    manualNote.textContent = error.message;
  }
});

function armPin() {
  if (!activeFigure) {
    pinNote.textContent = "Select a saved diagram first.";
    return;
  }
  if (!viewer.page) {
    pinNote.textContent = "Open the diagram page first.";
    return;
  }
  if (!pinForm.elements.text.value.trim()) {
    pinNote.textContent = "Type the pin text first.";
    pinForm.elements.text.focus();
    return;
  }
  viewer.startPinPlacement();
  pinNote.textContent = "Click the page where the pin belongs.";
}

document.getElementById("pin-place").addEventListener("click", armPin);
pinForm.addEventListener("submit", (event) => {
  event.preventDefault();
  armPin();
});

document.getElementById("zoom-in").addEventListener("click", () => viewer.zoomBy(1.25));
document.getElementById("zoom-out").addEventListener("click", () => viewer.zoomBy(0.8));
document.getElementById("fit-view").addEventListener("click", () => viewer.fit());
document.getElementById("crop-start").addEventListener("click", () => {
  viewer.startCrop();
  saveNote.textContent = "Drag on the page to mark the crop.";
});
document.getElementById("page-prev").addEventListener("click", () => goToPage(viewer.pageIndex - 1));
document.getElementById("page-next").addEventListener("click", () => goToPage(viewer.pageIndex + 1));
pageJump.addEventListener("change", () => goToPage(Number(pageJump.value) - 1));
pageSearch.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    suggestPages();
  }
});
document.getElementById("page-search-btn").addEventListener("click", suggestPages);
document.getElementById("save-page").addEventListener("click", async () => {
  if (!viewer.page) {
    saveNote.textContent = "Open a page first.";
    return;
  }
  const manual = manualById(activeManualId);
  const fallback = `${manual ? manual.filename : "Manual"} page ${viewer.pageIndex + 1}`;
  const title = prompt("Figure title", activeFigure ? activeFigure.title : fallback);
  if (title === null) return;
  await saveFigure({ crop: { x: 0, y: 0, w: 1, h: 1 }, title: title.trim() || fallback });
});
document.getElementById("save-crop").addEventListener("click", async () => {
  if (!viewer.page) {
    saveNote.textContent = "Open a page first.";
    return;
  }
  if (!pendingCrop) {
    saveNote.textContent = "Mark a crop first: hold Shift and drag on the page.";
    return;
  }
  const title = prompt("Figure title", `Figure on page ${viewer.pageIndex + 1}`);
  if (title === null) return;
  await saveFigure({ crop: pendingCrop, title: title.trim() || `Figure on page ${viewer.pageIndex + 1}` });
});

legendForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!activeFigure) {
    saveNote.textContent = "Select a saved diagram first.";
    return;
  }
  const form = event.target;
  const entry = {
    label: form.elements.label.value.trim(),
    entry: form.elements.entry.value.trim(),
    part_number: form.elements.part_number.value.trim(),
  };
  if (!entry.label && !entry.entry && !entry.part_number) return;
  try {
    activeFigure = await api(`/api/figures/${activeFigure.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ legend: [...activeFigure.legend, entry] }),
    });
    form.reset();
    renderDetail();
  } catch (error) {
    saveNote.textContent = error.message;
  }
});

legendForm.elements.entry.addEventListener("input", () => {
  clearTimeout(legendTimer);
  legendTimer = setTimeout(loadLegendSuggestions, 250);
});
legendForm.elements.entry.addEventListener("focus", loadLegendSuggestions);

window.addEventListener("tim:tab", (event) => {
  if (event.detail.tab === "parts" && viewer.page) viewer.render();
});

let resizeTimer = null;
window.addEventListener("resize", () => {
  const panel = document.getElementById("tab-parts");
  if (!viewer.page || (panel && panel.hidden)) return;
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => viewer.render(), 180);
});

window.timOpenManualPage = async (page) => {
  if (typeof window.timSelectTab === "function") window.timSelectTab("parts");
  if (!activeManualId && manuals.length) activeManualId = manuals[0].id;
  if (!activeManualId) return;
  await viewer.open(fileUrl(activeManualId), Number(page) - 1);
  viewerTitle.textContent = manualById(activeManualId)?.filename || "Manual";
};

window.timSearchManual = (query) => {
  if (typeof window.timSelectTab === "function") window.timSelectTab("parts");
  pageSearch.value = query || "";
  suggestPages();
};

refresh().catch((error) => {
  manualNote.textContent = error.message;
});
updatePageBar();
