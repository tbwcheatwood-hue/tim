/**
 * Telemetry and Interface Module (T.I.M.) — docked PDF.js manual pane.
 */
import * as pdfjsLib from "/static/vendor/pdfjs/pdf.min.mjs";

pdfjsLib.GlobalWorkerOptions.workerSrc = "/static/vendor/pdfjs/pdf.worker.min.mjs";

const state = {
  pdf: null,
  page: 1,
  url: "",
  container: null,
  highlight: "",
};

function banner(text) {
  const note = document.createElement("p");
  note.className = "manual-note";
  note.textContent = text;
  return note;
}

export async function openManual(container, url, page = 1, highlight = "") {
  state.container = container;
  state.highlight = highlight || "";
  container.hidden = false;
  container.innerHTML = "";
  if (!url) {
    container.append(banner("No service manual is loaded for this device."));
    return;
  }
  if (state.url !== url || !state.pdf) {
    state.url = url;
    state.pdf = await pdfjsLib.getDocument(url).promise;
  }
  const target = Math.max(1, Math.min(page || 1, state.pdf.numPages));
  state.page = target;
  const pdfPage = await state.pdf.getPage(target);
  const unscaled = pdfPage.getViewport({ scale: 1 });
  const width = Math.max(280, container.clientWidth || 420);
  const scale = width / unscaled.width;
  const viewport = pdfPage.getViewport({ scale });
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  const ctx = canvas.getContext("2d");
  await pdfPage.render({ canvasContext: ctx, viewport }).promise;
  if (state.highlight) {
    const text = await pdfPage.getTextContent();
    const needle = state.highlight.toLowerCase();
    text.items.forEach((item) => {
      if (!item.str || !item.str.toLowerCase().includes(needle)) return;
      const transform = pdfjsLib.Util.transform(viewport.transform, item.transform);
      const x = transform[4];
      const y = transform[5] - (item.height || 10) * scale;
      ctx.fillStyle = "rgba(179, 136, 255, 0.35)";
      ctx.fillRect(x, y, Math.max(40, (item.width || 80) * scale), (item.height || 12) * scale + 4);
    });
  }
  const bar = document.createElement("div");
  bar.className = "manual-bar";
  const prev = document.createElement("button");
  prev.className = "tactile";
  prev.type = "button";
  prev.textContent = "Prev";
  const label = document.createElement("span");
  label.textContent = `Page ${target} / ${state.pdf.numPages}`;
  const next = document.createElement("button");
  next.className = "tactile";
  next.type = "button";
  next.textContent = "Next";
  prev.addEventListener("click", () => changePage(-1));
  next.addEventListener("click", () => changePage(1));
  bar.append(prev, label, next);
  container.append(bar, canvas);
  if (state.highlight) container.append(banner(`Highlight: ${state.highlight}`));
}

export async function changePage(delta) {
  if (!state.pdf || !state.container) return;
  await openManual(state.container, state.url, state.page + delta, state.highlight);
}

export function closeManual(container) {
  const target = container || state.container;
  if (!target) return;
  target.hidden = true;
  target.innerHTML = "";
}

export function currentPage() {
  return state.page;
}
