"""Regression tests for the Vehicle & Logs module (Garage & 1998 CR-V audit).

The module is a browser ES module, so each check runs it in Node with a small
DOM stand-in. The checks are behavioural: they fail when a request leaves the
workspace without an abort signal, when an idle workspace keeps a replay timer
alive, or when the switcher prints one vehicle's identity twice.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")

HARNESS = r"""
import assert from "node:assert/strict";

const root = process.argv[2];
const moduleUrl = new URL("file://" + root + "/app/static/js/vehicle.js");

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this._text = "";
    this.className = "";
    this.dataset = {};
    this.attributes = {};
    this.style = {};
    this.hidden = false;
    this.value = "";
    this.disabled = false;
    this.readOnly = false;
    this.selected = false;
    this.classList = { add() {}, remove() {}, toggle() {}, contains() { return false; } };
  }
  get textContent() { return this._text; }
  set textContent(value) {
    // A real element replaces its children when text is assigned, and an empty
    // string empties it: destroy() relies on that.
    this._text = String(value);
    if (this._text === "") this.children = [];
  }
  append(...kids) { for (const kid of kids) this.children.push(kid); }
  appendChild(kid) { this.children.push(kid); return kid; }
  replaceChildren(...kids) { this.children = kids; }
  addEventListener() {}
  removeEventListener() {}
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return Object.prototype.hasOwnProperty.call(this.attributes, key) ? this.attributes[key] : null; }
  focus() {}
  remove() {}
}

function find(node, predicate) {
  if (!node || typeof node !== "object") return null;
  if (predicate(node)) return node;
  for (const kid of node.children || []) {
    const hit = find(kid, predicate);
    if (hit) return hit;
  }
  return null;
}

const realSetTimeout = globalThis.setTimeout;
globalThis.document = { createElement: (tag) => new El(tag) };

const { createVehicle } = await import(moduleUrl.href);
const devices = [
  { id: 2, name: "1998 Honda CR-V", year: 1998, make: "Honda", model: "CR-V" },
  { id: 3, name: "2023 Honda HR-V", year: 2023, make: "Honda", model: "HR-V" },
];

/* 1. Every request carries the abort signal, and destroy aborts it ---------- */
{
  const seen = [];
  const mount = new El("div");
  const timers = [];
  const fetchJson = (path, options = {}) =>
    new Promise((resolve) =>
      realSetTimeout(() => {
        if (path === "/api/devices") resolve(devices);
        else if (path.endsWith("/vehicle")) resolve({ year: 1998, make: "Honda", model: "CR-V" });
        else if (path.endsWith("/recordings")) resolve({ recordings: [] });
        else resolve({ active: false });
      }, 20),
    ).then((value) => {
      seen.push({ path, signal: options.signal });
      return value;
    });

  const module = createVehicle({ root: mount, deviceId: "2", fetchJson, onError: () => {} });
  module.refresh();
  module.destroy();
  await new Promise((resolve) => realSetTimeout(resolve, 120));

  assert.ok(seen.length > 0, "the module made no requests");
  for (const call of seen) {
    assert.ok(call.signal, `request ${call.path} was sent without an abort signal`);
    assert.equal(call.signal.aborted, true, `request ${call.path} was not aborted by destroy()`);
  }
  assert.equal(mount.children.length, 0, "destroy() left nodes in the workspace");
  console.log("PASS request-signal");
}

/* 2. An idle workspace does not poll a replay timer ------------------------- */
{
  const mount = new El("div");
  const delays = [];
  const fetchJson = async (path) => {
    if (path === "/api/devices") return devices;
    if (path.endsWith("/vehicle")) return { year: 1998, make: "Honda", model: "CR-V" };
    if (path.endsWith("/recordings")) return { recordings: [] };
    return { active: false };
  };
  globalThis.setTimeout = (fn, ms) => {
    delays.push(ms);
    return 1;
  };
  globalThis.clearTimeout = () => {};

  const module = createVehicle({ root: mount, deviceId: "2", fetchJson, onError: () => {} });
  await module.refresh();
  module.destroy();

  globalThis.setTimeout = realSetTimeout;
  assert.ok(!delays.includes(15000), `an idle workspace scheduled a ${delays.join(",")} ms poll`);
  assert.equal(delays.length, 0, `an idle workspace scheduled timers: ${delays.join(",")}`);
  console.log("PASS no-idle-polling");
}

/* 3. The switcher prints each vehicle's identity once ----------------------- */
{
  const mount = new El("div");
  const delays = [];
  globalThis.setTimeout = (fn, ms) => {
    delays.push(ms);
    return 1;
  };
  globalThis.clearTimeout = () => {};
  const fetchJson = async (path) => {
    if (path === "/api/devices") return devices;
    if (path.endsWith("/vehicle")) return { year: 1998, make: "Honda", model: "CR-V" };
    if (path.endsWith("/recordings")) return { recordings: [] };
    return { active: false };
  };

  const module = createVehicle({ root: mount, deviceId: "2", fetchJson, onError: () => {} });
  await module.refresh();

  const switcher = find(mount, (node) => node.tagName === "SELECT" && node.name === "device");
  assert.ok(switcher, "the vehicle switcher was not built");
  const labels = switcher.children.map((option) => option.textContent);
  assert.equal(labels.length, 2, `the switcher shows ${labels.length} vehicles`);
  for (const label of labels) {
    const copies = label.split("1998 Honda CR-V").length - 1;
    assert.ok(copies <= 1, `the switcher repeats the identity: ${label}`);
    assert.ok(!label.includes(" — 1998 Honda CR-V — "), `the switcher repeats the identity: ${label}`);
  }
  module.destroy();
  globalThis.setTimeout = realSetTimeout;
  console.log("PASS switcher-label");
}
"""


def run_harness(tmp_path: Path) -> subprocess.CompletedProcess:
    script = tmp_path / "garage_audit.mjs"
    script.write_text(HARNESS)
    return subprocess.run(
        [NODE, str(script), str(ROOT)],
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_vehicle_workspace_regressions(tmp_path):
    result = run_harness(tmp_path)
    output = (result.stdout or "") + (result.stderr or "")
    assert result.returncode == 0, output
    for marker in ("PASS request-signal", "PASS no-idle-polling", "PASS switcher-label"):
        assert marker in output, output
