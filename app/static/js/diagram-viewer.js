/**
 * Telemetry and Interface Module (T.I.M.) — PDF.js diagram viewer.
 *
 * The page is drawn as it is in the PDF, so callouts, leader lines, labels and
 * image quality stay as the manual printed them. A crop is stored as a
 * fraction of the page, so it resolves at any zoom or screen size. Pins are
 * stored as page fractions too, so they stay on the drawing while zooming.
 */
import * as pdfjsLib from "/static/vendor/pdfjs/pdf.min.mjs";

pdfjsLib.GlobalWorkerOptions.workerSrc = "/static/vendor/pdfjs/pdf.worker.min.mjs";

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 6;

function pixelRatio() {
  return Math.min(2, window.devicePixelRatio || 1);
}

function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value));
}

export class DiagramViewer {
  constructor({ stage, wrap, canvas, cropBox, pinLayer, onChange, onCrop, onPinPlaced, onPinClick }) {
    this.stage = stage;
    this.wrap = wrap;
    this.canvas = canvas;
    this.cropBox = cropBox;
    this.pinLayer = pinLayer || null;
    this.onChange = onChange || (() => {});
    this.onCrop = onCrop || (() => {});
    this.onPinPlaced = onPinPlaced || (() => {});
    this.onPinClick = onPinClick || (() => {});
    this.docs = new Map();
    this.url = "";
    this.doc = null;
    this.docPromise = null;
    this.renderTask = null;
    this.page = null;
    this.pageIndex = 0;
    this.zoom = 1;
    this.savedCrop = null;
    this.pendingCrop = null;
    this.cropMode = false;
    this.pinMode = false;
    this.annotations = [];
    this.selectedPinId = null;
    this.renderQueue = Promise.resolve();
    this.drag = null;
    this.bindPointer();
  }

  get pageCount() {
    return this.doc ? this.doc.numPages : 0;
  }

  async open(url, pageIndex = 0) {
    if (!url) {
      this.clear();
      return;
    }
    if (this.url !== url) {
      this.url = url;
      this.doc = null;
      this.docPromise = pdfjsLib.getDocument(url).promise;
      this.zoom = 1;
    }
    if (!this.doc) {
      try {
        this.doc = await this.docPromise;
      } catch (error) {
        this.docPromise = null;
        this.url = "";
        throw error;
      }
    }
    await this.setPage(pageIndex);
  }

  clear() {
    this.url = "";
    this.doc = null;
    this.docPromise = null;
    this.page = null;
    this.savedCrop = null;
    this.pendingCrop = null;
    this.cropMode = false;
    this.pinMode = false;
    this.stage.classList.remove("cropping", "placing-pin");
    this.canvas.width = 0;
    this.canvas.height = 0;
    this.canvas.style.width = "0px";
    this.canvas.style.height = "0px";
    this.cropBox.hidden = true;
    this.drawAnnotations();
    this.onChange(this);
  }

  async setPage(index) {
    if (!this.doc) return;
    const target = clamp(Number(index) || 0, 0, this.doc.numPages - 1);
    this.pageIndex = target;
    this.page = await this.doc.getPage(target + 1);
    this.base = this.page.getViewport({ scale: 1 });
    this.savedCrop = null;
    this.pendingCrop = null;
    this.cropBox.hidden = true;
    await this.render();
  }

  fitScale() {
    if (!this.base) return 1;
    const width = Math.max(240, this.stage.clientWidth - 32);
    return width / this.base.width;
  }

  render() {
    this.renderQueue = this.renderQueue.then(() => this.draw()).catch((error) => {
      console.error("Diagram render failed", error);
    });
    return this.renderQueue;
  }

  async draw() {
    if (!this.page) return;
    if (this.renderTask) {
      try {
        this.renderTask.cancel();
      } catch (error) {
        // The task already finished.
      }
      this.renderTask = null;
    }
    const ratio = pixelRatio();
    const viewport = this.page.getViewport({ scale: this.fitScale() * this.zoom * ratio });
    this.canvas.width = Math.max(1, Math.floor(viewport.width));
    this.canvas.height = Math.max(1, Math.floor(viewport.height));
    this.canvas.style.width = `${Math.floor(viewport.width / ratio)}px`;
    this.canvas.style.height = `${Math.floor(viewport.height / ratio)}px`;
    const ctx = this.canvas.getContext("2d");
    ctx.save();
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);
    const task = this.page.render({ canvasContext: ctx, viewport });
    this.renderTask = task;
    let drawn = false;
    try {
      await task.promise;
      drawn = true;
    } catch (error) {
      if (!error || error.name !== "RenderingCancelledException") {
        console.error("Diagram page failed", error);
      }
    } finally {
      if (this.renderTask === task) this.renderTask = null;
      ctx.restore();
    }
    if (!drawn) return;
    this.drawCropBox();
    this.drawAnnotations();
    this.onChange(this);
  }

  setZoom(value) {
    this.zoom = clamp(value, MIN_ZOOM, MAX_ZOOM);
    return this.render();
  }

  zoomBy(factor) {
    return this.setZoom(this.zoom * factor);
  }

  async fit() {
    this.zoom = 1;
    await this.render();
    this.stage.scrollTo({ left: 0, top: 0 });
  }

  async zoomToCrop(crop) {
    if (!crop) return;
    this.savedCrop = crop;
    this.zoom = clamp(1 / Math.max(0.05, crop.w), 1, MAX_ZOOM);
    await this.render();
    this.scrollToCrop(crop);
  }

  scrollToCrop(crop) {
    const width = parseFloat(this.canvas.style.width) || 0;
    const height = parseFloat(this.canvas.style.height) || 0;
    this.stage.scrollLeft = Math.max(0, crop.x * width - 16);
    this.stage.scrollTop = Math.max(0, crop.y * height - 16);
  }

  showCrop(crop) {
    this.savedCrop = crop;
    this.drawCropBox();
  }

  drawCropBox() {
    const crop = this.pendingCrop || this.savedCrop;
    if (!crop) {
      this.cropBox.hidden = true;
      return;
    }
    const width = parseFloat(this.canvas.style.width) || 0;
    const height = parseFloat(this.canvas.style.height) || 0;
    this.cropBox.hidden = false;
    this.cropBox.style.left = `${crop.x * width}px`;
    this.cropBox.style.top = `${crop.y * height}px`;
    this.cropBox.style.width = `${crop.w * width}px`;
    this.cropBox.style.height = `${crop.h * height}px`;
  }

  setAnnotations(annotations, selectedId = null) {
    this.annotations = Array.isArray(annotations) ? annotations : [];
    if (selectedId !== undefined) this.selectedPinId = selectedId;
    this.drawAnnotations();
  }

  drawAnnotations() {
    if (!this.pinLayer) return;
    this.pinLayer.innerHTML = "";
    if (!this.page) return;
    const width = parseFloat(this.canvas.style.width) || 0;
    const height = parseFloat(this.canvas.style.height) || 0;
    if (!width || !height) return;
    this.annotations
      .filter((annotation) => Number(annotation.page_index) === this.pageIndex)
      .forEach((annotation) => {
        const pin = document.createElement("button");
        pin.type = "button";
        pin.className = `pin pin-${annotation.kind || "note"}`;
        if (annotation.id === this.selectedPinId) pin.classList.add("selected");
        pin.style.left = `${clamp(Number(annotation.x) || 0, 0, 1) * width}px`;
        pin.style.top = `${clamp(Number(annotation.y) || 0, 0, 1) * height}px`;
        pin.dataset.kind = annotation.kind || "note";
        pin.dataset.annotationId = String(annotation.id);
        pin.title = `${annotation.kind || "note"}: ${annotation.text || ""}`;
        pin.setAttribute("aria-label", pin.title);
        const badge = document.createElement("span");
        badge.className = "pin-dot";
        const label = document.createElement("span");
        label.className = "pin-label";
        label.textContent = annotation.text || annotation.kind || "note";
        pin.append(badge, label);
        pin.addEventListener("pointerdown", (event) => event.stopPropagation());
        pin.addEventListener("click", (event) => {
          event.stopPropagation();
          this.selectedPinId = annotation.id;
          this.drawAnnotations();
          this.onPinClick(annotation);
        });
        this.pinLayer.append(pin);
      });
  }

  startCrop() {
    this.stopPinPlacement();
    this.cropMode = true;
    this.stage.classList.add("cropping");
  }

  stopCrop() {
    this.cropMode = false;
    this.stage.classList.remove("cropping");
  }

  startPinPlacement() {
    this.stopCrop();
    this.pinMode = true;
    this.stage.classList.add("placing-pin");
  }

  stopPinPlacement() {
    this.pinMode = false;
    this.stage.classList.remove("placing-pin");
  }

  bindPointer() {
    this.stage.addEventListener("pointerdown", (event) => {
      if (!this.page) return;
      if (this.pinMode && event.button === 0 && !event.shiftKey) {
        event.preventDefault();
        const point = this.point(event);
        this.stopPinPlacement();
        this.onPinPlaced(point, this.pageIndex);
        return;
      }
      if (event.shiftKey || this.cropMode) {
        event.preventDefault();
        const point = this.point(event);
        this.drag = { kind: "crop", start: point, current: point };
        this.pendingCrop = { x: point.x, y: point.y, w: 0.001, h: 0.001 };
        this.drawCropBox();
        this.stage.setPointerCapture(event.pointerId);
        return;
      }
      this.drag = {
        kind: "pan",
        x: event.clientX,
        y: event.clientY,
        left: this.stage.scrollLeft,
        top: this.stage.scrollTop,
      };
      this.stage.classList.add("panning");
      this.stage.setPointerCapture(event.pointerId);
    });

    this.stage.addEventListener("pointermove", (event) => {
      if (!this.drag) return;
      if (this.drag.kind === "pan") {
        this.stage.scrollLeft = this.drag.left - (event.clientX - this.drag.x);
        this.stage.scrollTop = this.drag.top - (event.clientY - this.drag.y);
        return;
      }
      const point = this.point(event);
      const x = Math.min(this.drag.start.x, point.x);
      const y = Math.min(this.drag.start.y, point.y);
      const w = Math.abs(point.x - this.drag.start.x);
      const h = Math.abs(point.y - this.drag.start.y);
      this.pendingCrop = {
        x: clamp(x, 0, 1),
        y: clamp(y, 0, 1),
        w: clamp(w, 0.001, 1),
        h: clamp(h, 0.001, 1),
      };
      this.drawCropBox();
    });

    const finish = () => {
      if (!this.drag) return;
      const kind = this.drag.kind;
      this.drag = null;
      this.stage.classList.remove("panning");
      if (kind !== "crop") return;
      this.stopCrop();
      const crop = this.pendingCrop;
      if (!crop || crop.w < 0.01 || crop.h < 0.01) {
        this.pendingCrop = null;
        this.drawCropBox();
        return;
      }
      this.onCrop(crop);
    };
    this.stage.addEventListener("pointerup", finish);
    this.stage.addEventListener("pointercancel", finish);
  }

  point(event) {
    const rect = this.wrap.getBoundingClientRect();
    const width = rect.width || 1;
    const height = rect.height || 1;
    return {
      x: clamp((event.clientX - rect.left) / width, 0, 1),
      y: clamp((event.clientY - rect.top) / height, 0, 1),
    };
  }

  async suggestPrintedPage() {
    if (!this.page) return "";
    try {
      const content = await this.page.getTextContent();
      let best = null;
      for (const item of content.items) {
        const text = (item.str || "").trim();
        if (!text || text.length > 24 || !/\d/.test(text)) continue;
        const y = item.transform ? item.transform[5] : 0;
        if (!best || y < best.y) best = { y, text };
      }
      return best ? best.text : "";
    } catch (error) {
      return "";
    }
  }
}
