/**
 * Telemetry and Interface Module (T.I.M.) — docked PDF.js manual pane.
 *
 * Deep links accept page + highlight so AI citations and hybrid search hits
 * open the right PDF page with a visible highlight.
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

function banner(text, className = "") {
  const note = document.createElement("p");
  note.className = className ? `manual-note ${className}` : "manual-note";
  note.textContent = text;
  return note;
}

function highlightTerms(highlight) {
  const text = (highlight || "").trim().toLowerCase();
  if (!text) return [];
  const words = text.split(/\s+/).filter((word) => word.length >= 3);
  return Array.from(new Set([text, ...words]));
}

export async function openManual(container, url, page = 1, highlight = "") {
  state.container = container;
  state.highlight = (highlight || "").trim();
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
  const target = Math.max(1, Math.min(Number(page) || 1, state.pdf.numPages));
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
  const terms = highlightTerms(state.highlight);
  if (terms.length) {
    const text = await pdfPage.getTextContent();
    const ratio = viewport.scale || scale;
    text.items.forEach((item) => {
      const str = (item.str || "").toLowerCase();
      if (!str) return;
      if (!terms.some((term) => str.includes(term))) return;
      const transform = pdfjsLib.Util.transform(viewport.transform, item.transform);
      const x = transform[4];
      const y = transform[5] - (item.height || 10) * ratio;
      ctx.fillStyle = "rgba(179, 136, 255, 0.35)";
      ctx.fillRect(x - 1, y - 1, Math.max(24, (item.width || 40) * ratio) + 2, (item.height || 12) * ratio + 4);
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
  if (state.highlight) {
    container.append(
      banner(`Jumped to page ${target} · highlight: ${state.highlight}`, "highlight-flash"),
    );
  }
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

/**
 * Hybrid manual search used by the viewer search box (contract from the AI
 * layer: GET /api/devices/{id}/search?q=...&limit=...).
 */
export async function searchManual(deviceId, query, limit = 5) {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  const response = await fetch(`/api/devices/${deviceId}/search?${params.toString()}`);
  if (!response.ok) {
    if (response.status === 404) throw new Error("Manual search is not available yet.");
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.detail || `Search failed (${response.status})`);
  }
  const data = await response.json();
  return data.results || [];
}
