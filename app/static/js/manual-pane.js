/**
 * Telemetry and Interface Module (T.I.M.) — docked PDF.js manual pane.
 *
 * Renders one page, lays a real text layer over it, wraps every match of the
 * requested term with `.manual-hit`, and shows a quick-pin bar so a page can be
 * bookmarked from under the hood and reopened on the shop tablet.
 */
import * as pdfjsLib from "/static/vendor/pdfjs/pdf.min.mjs";

pdfjsLib.GlobalWorkerOptions.workerSrc = "/static/vendor/pdfjs/pdf.worker.min.mjs";

/** Class name the text layer uses for a highlighted match (CSS lives in style.css). */
export const MANUAL_HIT_CLASS = "manual-hit";

const state = {
  pdf: null,
  page: 1,
  url: "",
  container: null,
  highlight: "",
  deviceId: null,
  manualId: null,
  pins: [],
  renderToken: 0,
  renderTask: null,
};

export function setManualContext({ deviceId = null, manualId = null } = {}) {
  if (deviceId !== null && deviceId !== undefined && deviceId !== "") state.deviceId = String(deviceId);
  if (manualId !== null && manualId !== undefined && manualId !== "") state.manualId = String(manualId);
}

export function currentPage() {
  return state.page;
}

export function highlightedTerm() {
  return state.highlight;
}

function banner(text, cls = "manual-note") {
  const node = document.createElement("p");
  node.className = cls;
  node.textContent = text;
  return node;
}

async function fetchJson(path, options) {
  try {
    const response = await fetch(path, options);
    const text = await response.text();
    return text ? JSON.parse(text) : null;
  } catch (error) {
    return null;
  }
}

/** Releases the PDF.js document: its worker, page cache and canvases. */
function disposeDocument() {
  const pdf = state.pdf;
  state.pdf = null;
  if (!pdf || typeof pdf.destroy !== "function") return;
  try {
    const pending = pdf.destroy();
    if (pending && typeof pending.catch === "function") pending.catch(() => {});
  } catch (error) {
    /* already torn down */
  }
}

function cancelRender() {
  const task = state.renderTask;
  state.renderTask = null;
  if (!task) return;
  try {
    task.cancel();
  } catch (error) {
    /* a finished render task does not need cancelling */
  }
}

function pageUrl(manualId, page) {
  if (!state.deviceId) return "";
  return `/viewer/${state.deviceId}?manual=${encodeURIComponent(String(manualId))}&page=${page}`;
}

async function loadPins() {
  if (!state.deviceId) return [];
  const data = await fetchJson(`/api/devices/${state.deviceId}/pins`);
  state.pins = (data && data.pins) || [];
  return state.pins;
}

function buildPinBar() {
  const bar = document.createElement("div");
  bar.className = "manual-pins";
  const label = document.createElement("span");
  label.className = "manual-pins-label";
  label.textContent = "Pins:";
  bar.append(label);
  state.pins.forEach((pin) => {
    const open = document.createElement("a");
    open.className = "manual-pin";
    open.href = pageUrl(pin.manual_id, pin.page_num);
    open.textContent = pin.label ? `${pin.label} (p${pin.page_num})` : `p${pin.page_num}`;
    open.addEventListener("click", (event) => {
      event.preventDefault();
      openManual(state.container, state.url, pin.page_num, state.highlight, {
        deviceId: state.deviceId,
        manualId: pin.manual_id,
      });
    });
    bar.append(open);
  });
  const add = document.createElement("button");
  add.type = "button";
  add.className = "tactile manual-pin-add";
  add.textContent = `Pin page ${state.page}`;
  add.addEventListener("click", async () => {
    if (!state.deviceId || !state.manualId) {
      label.textContent = "Pins need a saved device manual.";
      return;
    }
    await fetchJson(`/api/devices/${state.deviceId}/pins`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        manual_id: Number(state.manualId),
        page_num: state.page,
        label: (state.highlight || "").slice(0, 40),
      }),
    });
    add.textContent = `Pinned page ${state.page}`;
    await loadPins();
    if (state.container) renderPinBar();
  });
  bar.append(add);
  return bar;
}

function renderPinBar() {
  if (!state.container) return;
  const existing = state.container.querySelector(".manual-pins");
  const next = buildPinBar();
  if (existing) existing.replaceWith(next);
  else state.container.append(next);
}

function textLayer(pdfPage, viewport, scale) {
  const layer = document.createElement("div");
  layer.className = "manual-text-layer";
  Object.assign(layer.style, {
    position: "absolute",
    inset: "0",
    overflow: "hidden",
    pointerEvents: "none",
  });
  const needle = (state.highlight || "").trim().toLowerCase();
  return pdfPage.getTextContent().then((content) => {
    content.items.forEach((item) => {
      const raw = item.str || "";
      if (!raw.trim()) return;
      const transform = pdfjsLib.Util.transform(viewport.transform, item.transform);
      const fontSize = Math.hypot(transform[2], transform[3]) || (item.height || 10) * scale;
      const span = document.createElement("span");
      span.style.position = "absolute";
      span.style.left = `${transform[4]}px`;
      span.style.top = `${transform[5] - fontSize}px`;
      span.style.fontSize = `${fontSize}px`;
      span.style.fontFamily = "DejaVu Sans, sans-serif";
      span.style.whiteSpace = "pre";
      span.style.color = "transparent";
      const lower = raw.toLowerCase();
      if (needle && lower.includes(needle)) {
        const pieces = raw.split(new RegExp(`(${needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")})`, "ig"));
        pieces.forEach((piece) => {
          if (!piece) return;
          if (piece.toLowerCase() === needle) {
            const hit = document.createElement("span");
            hit.className = MANUAL_HIT_CLASS;
            hit.textContent = piece;
            hit.style.background = "rgba(179, 136, 255, 0.45)";
            hit.style.borderRadius = "2px";
            span.append(hit);
          } else {
            span.append(document.createTextNode(piece));
          }
        });
      } else {
        span.textContent = raw;
      }
      layer.append(span);
    });
    return layer;
  });
}

function buildControls(total) {
  const bar = document.createElement("div");
  bar.className = "manual-bar";
  const prev = document.createElement("button");
  prev.className = "tactile";
  prev.type = "button";
  prev.textContent = "Prev";
  prev.disabled = state.page <= 1;
  const label = document.createElement("span");
  label.textContent = `Page ${state.page} / ${total}`;
  const next = document.createElement("button");
  next.className = "tactile";
  next.type = "button";
  next.textContent = "Next";
  next.disabled = state.page >= total;
  prev.addEventListener("click", () => changePage(-1));
  next.addEventListener("click", () => changePage(1));
  bar.append(prev, label, next);
  return bar;
}

export async function openManual(container, url, page = 1, highlight = "", meta = {}) {
  if (!container) return null;
  state.container = container;
  state.highlight = highlight || "";
  setManualContext(meta);
  if (!state.deviceId && container.dataset && container.dataset.deviceId) {
    state.deviceId = container.dataset.deviceId;
  }
  if (!state.deviceId) {
    const match = String(window.location.pathname).match(/\/viewer\/(\d+)/);
    if (match) state.deviceId = match[1];
  }
  if (!state.manualId) {
    const match = String(url).match(/\/api\/manuals\/(\d+)\/file/);
    if (match) state.manualId = match[1];
  }
  cancelRender();
  container.hidden = false;
  container.innerHTML = "";
  if (!url) {
    container.append(banner("No service manual is loaded for this device."));
    return null;
  }
  const token = (state.renderToken += 1);
  try {
    if (state.url !== url || !state.pdf) {
      // A different PDF replaced the last one: free its worker and page cache.
      disposeDocument();
      state.url = url;
      state.pdf = await pdfjsLib.getDocument(url).promise;
    }
  } catch (error) {
    disposeDocument();
    state.url = "";
    container.append(banner("This manual could not be opened. It may be missing from the data directory."));
    return null;
  }
  const total = state.pdf.numPages;
  const target = Math.max(1, Math.min(Number(page) || 1, total));
  state.page = target;
  let pdfPage;
  try {
    pdfPage = await state.pdf.getPage(target);
  } catch (error) {
    container.append(banner(`Page ${target} could not be rendered.`));
    return state.pdf;
  }
  if (token !== state.renderToken) return state.pdf;

  const unscaled = pdfPage.getViewport({ scale: 1 });
  const width = Math.max(280, container.clientWidth || 460);
  const scale = width / unscaled.width;
  const viewport = pdfPage.getViewport({ scale });

  const stage = document.createElement("div");
  stage.className = "manual-stage";
  stage.style.position = "relative";
  stage.style.width = `${Math.floor(viewport.width)}px`;
  stage.style.maxWidth = "100%";

  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  canvas.style.display = "block";
  canvas.style.width = "100%";
  canvas.style.height = "auto";
  stage.append(canvas);

  cancelRender();
  const ctx = canvas.getContext("2d");
  const task = pdfPage.render({ canvasContext: ctx, viewport });
  state.renderTask = task;
  try {
    await task.promise;
  } catch (error) {
    return state.pdf;
  }
  if (token !== state.renderToken) return state.pdf;

  try {
    const layer = await textLayer(pdfPage, viewport, scale);
    if (token === state.renderToken) stage.append(layer);
  } catch (error) {
    /* the text layer is an enhancement; the page image still shows */
  }

  container.append(buildControls(total), stage);
  if (state.highlight) container.append(banner(`Highlight: ${state.highlight}`));
  if (state.deviceId) {
    await loadPins();
    if (token === state.renderToken) renderPinBar();
  }
  return state.pdf;
}

export async function changePage(delta) {
  if (!state.pdf || !state.container) return;
  await openManual(state.container, state.url, state.page + delta, state.highlight, {
    deviceId: state.deviceId,
    manualId: state.manualId,
  });
}

export function closeManual(container) {
  const target = container || state.container;
  cancelRender();
  disposeDocument();
  state.url = "";
  if (!target) return;
  target.hidden = true;
  target.innerHTML = "";
}
