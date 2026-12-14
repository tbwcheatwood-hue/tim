/**
 * Telemetry and Interface Module (T.I.M.) — exploded-view mechanical lab.
 *
 * The page controller talks to this module through:
 *   command(msg)            lab3d.command from the voice router / LLM tools
 *   setFaultHighlight(list) DTC system highlighting ({mesh|part_id, level})
 *   focusPart(name)         smooth camera framing of one mesh
 *   setExplodedProgress(v)  0..1 exploded view (setExplode is an alias)
 *   resetView()             collapse, un-isolate, default camera
 *   loadUploadedModel(url)  uploaded .glb/.gltf (loadCustom is an alias)
 *   hotspotsFromModel(g)    clickable hotspots from GLTF node names
 */
import * as THREE from "three";
import { OrbitControls } from "/static/vendor/three/OrbitControls.js";
import { GLTFLoader } from "/static/vendor/three/GLTFLoader.js";
import { buildAssembly } from "/static/js/lab3d_models.js";

const ALIASES = {
  fuel_injectors: ["injector_1", "injector_2", "injector_3", "injector_4", "fuel_rail"],
  fuel_injector: ["injector_1", "injector_2", "injector_3", "injector_4"],
  injector: ["injector_1", "injector_2", "injector_3", "injector_4"],
  spark_plug: ["spark_plug_1", "spark_plug_2", "spark_plug_3", "spark_plug_4"],
  piston: ["piston_1", "piston_2", "piston_3", "piston_4"],
  camshaft: ["camshaft_intake", "camshaft_exhaust"],
  cam_gear: ["cam_gear_intake", "cam_gear_exhaust"],
  brake_pad: ["brake_pad_inner", "brake_pad_outer"],
  hub_bolt: ["hub_bolt_1", "hub_bolt_2", "hub_bolt_3", "hub_bolt_4"],
  head_bolt: [
    "head_bolt_1", "head_bolt_2", "head_bolt_3", "head_bolt_4", "head_bolt_5",
    "head_bolt_6", "head_bolt_7", "head_bolt_8", "head_bolt_9", "head_bolt_10",
  ],
  ignition: ["coil_pack", "spark_plug_1", "spark_plug_2", "spark_plug_3", "spark_plug_4"],
  charging: ["alternator"],
};

const FAULT_COLORS = { critical: "#e53935", warning: "#ffb300", info: "#3d8bfd" };
const FAULT_RATE = { critical: 10, warning: 4, info: 0 };
const DEFAULT_CAMERA = new THREE.Vector3(2.5, 1.45, 2.7);
const DEFAULT_TARGET = new THREE.Vector3(0, 0.25, 0);
const MODEL_TARGET_SIZE = 2.2;

function isMatch(obj, name) {
  if (!name) return false;
  if (obj.name === name) return true;
  if ((ALIASES[name] || []).includes(obj.name)) return true;
  if ((obj.userData.groups || []).includes(name)) return true;
  return obj.name.startsWith(`${name}_`);
}

function meshesNamed(root, name) {
  const found = [];
  if (!name) return found;
  root.traverse((obj) => {
    if (obj.isMesh && isMatch(obj, name)) found.push(obj);
  });
  return found;
}

function makeTag(THREE, text, color) {
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 128;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "rgba(11,13,16,0.88)";
  ctx.fillRect(0, 0, 512, 128);
  ctx.strokeStyle = color;
  ctx.lineWidth = 8;
  ctx.strokeRect(6, 6, 500, 116);
  ctx.fillStyle = color;
  ctx.font = "600 40px DejaVu Sans, sans-serif";
  ctx.fillText(text.slice(0, 28), 22, 78);
  const texture = new THREE.CanvasTexture(canvas);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthTest: false }));
  sprite.scale.set(0.62, 0.16, 1);
  sprite.userData.tag = true;
  return sprite;
}

function makeTorqueSprite(THREE, label) {
  const canvas = document.createElement("canvas");
  canvas.width = 128;
  canvas.height = 128;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#b388ff";
  ctx.beginPath();
  ctx.arc(64, 64, 54, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = "#140c1c";
  ctx.font = "700 64px DejaVu Sans, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(String(label), 64, 70);
  const texture = new THREE.CanvasTexture(canvas);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, transparent: true, depthTest: false }));
  sprite.scale.set(0.12, 0.12, 1);
  sprite.userData.tag = true;
  return sprite;
}

function disposeSprite(sprite) {
  if (!sprite) return;
  if (sprite.parent) sprite.parent.remove(sprite);
  if (sprite.material) {
    if (sprite.material.map) sprite.material.map.dispose();
    sprite.material.dispose();
  }
}

function titleCase(raw) {
  return String(raw || "")
    .replace(/[_-]+/g, " ")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/\b[a-z]/g, (char) => char.toUpperCase());
}

const SUBSYSTEM_HINTS = [
  [/inject|fuel|rail/, "fuel"],
  [/spark|coil|ignit|plug|distributor/, "ignition"],
  [/o2|exhaust|catal/, "exhaust"],
  [/coolant|thermostat|water ?pump|radiator/, "cooling"],
  [/intake|maf|throttle|vacuum|manifold|iacv/, "intake"],
  [/rotor|caliper|pad|brake/, "brake"],
  [/strut|arm|joint|tie|axle|hub|knuckle/, "suspension"],
  [/heater|anode|valve|pump|sink|pipe/, "plumbing"],
  [/block|head|cam|crank|piston|pan|belt/, "engine"],
];

function subsystemFor(name) {
  const lower = String(name || "").toLowerCase();
  for (const [pattern, tag] of SUBSYSTEM_HINTS) {
    if (pattern.test(lower)) return tag;
  }
  return "general";
}

function unsupportedLab(error) {
  const noop = () => {};
  return {
    supported: false,
    error: error ? String(error.message || error) : "WebGL is unavailable",
    setAssembly: noop,
    loadCustom: () => Promise.reject(new Error("3D lab is unavailable")),
    loadUploadedModel: () => Promise.reject(new Error("3D lab is unavailable")),
    hotspotsFromModel: () => [],
    command: noop,
    setFaultHighlight: noop,
    focusPart: () => false,
    setExplodedProgress: noop,
    setExplode: noop,
    setView: noop,
    isolate: noop,
    focus: () => false,
    resetView: noop,
    showTorque: noop,
    highlight: noop,
    clearHighlights: noop,
    setTelemetry: noop,
    applyScene: noop,
  };
}

export function createLab(canvas) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
  } catch (error) {
    console.error("T.I.M. 3D lab: WebGL is unavailable, the rest of the app still works.", error);
    return unsupportedLab(error);
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x0b0d10, 1);
  renderer.shadowMap.enabled = true;
  if ("SRGBColorSpace" in THREE) renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0x0b0d10, 8, 18);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.05, 50);
  camera.position.copy(DEFAULT_CAMERA);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.target.copy(DEFAULT_TARGET);
  controls.maxDistance = 12;
  controls.minDistance = 0.4;

  scene.add(new THREE.HemisphereLight(0xc8d0da, 0x1a120c, 0.55));
  const key = new THREE.DirectionalLight(0xfff4e8, 1.15);
  key.position.set(4, 7, 3);
  key.castShadow = true;
  scene.add(key);
  const rim = new THREE.DirectionalLight(0xd97742, 0.45);
  rim.position.set(-4, 2, -3);
  scene.add(rim);
  const fill = new THREE.PointLight(0xb388ff, 0.35, 8);
  fill.position.set(-1.5, 1.2, 2);
  scene.add(fill);
  const grid = new THREE.GridHelper(8, 24, 0x2a3138, 0x1a1f26);
  grid.position.y = -0.85;
  scene.add(grid);

  const assembly = new THREE.Group();
  scene.add(assembly);
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const clock = new THREE.Clock();
  const loader = new GLTFLoader();

  let root = new THREE.Group();
  let explodeTarget = 0;
  let explodeNow = 0;
  let viewMode = "solid";
  let isolated = null;
  let focusName = null;
  let torqueOn = false;
  let pids = {};
  let dtcs = [];
  let spin = 0;
  /** uuid -> {color, level} for DTC scene highlights and fault highlighting. */
  const highlightMap = new Map();
  const tags = [];
  const torqueSprites = [];
  const framing = { active: false, center: new THREE.Vector3(), position: new THREE.Vector3() };
  const scratchWorld = new THREE.Vector3();
  const scratchEmissive = new THREE.Color();
  const scratchOffset = new THREE.Vector3();
  const tagOffset = new THREE.Vector3(0, 0.22, 0);
  const torqueOffset = new THREE.Vector3(0, 0.16, 0);
  const axisY = new THREE.Vector3(0, 1, 0);
  const cool = new THREE.Color("#3d7ea6");
  const olive = new THREE.Color("#6f7d45");
  const copper = new THREE.Color("#d97742");
  const hot = new THREE.Color("#e53935");

  function resize() {
    const parent = canvas.parentElement;
    const width = canvas.clientWidth || (parent && parent.clientWidth) || 0;
    const height = canvas.clientHeight || (parent && parent.clientHeight) || 0;
    // A hidden panel reports 0 x 0: keep the last good size until it is shown.
    if (width < 1 || height < 1) return;
    // Follow the window between displays, otherwise the render stays blurry
    // after the browser moves to a screen with another pixel ratio.
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }

  const TEXTURE_SLOTS = [
    "map", "normalMap", "roughnessMap", "metalnessMap", "emissiveMap",
    "aoMap", "alphaMap", "bumpMap", "displacementMap", "specularMap",
    "lightMap", "envMap", "clearcoatMap", "sheenColorMap",
  ];

  function disposeMaterial(material) {
    if (!material) return;
    TEXTURE_SLOTS.forEach((slot) => {
      const texture = material[slot];
      if (texture && typeof texture.dispose === "function") texture.dispose();
    });
    material.dispose();
  }

  function disposeObject(obj) {
    obj.traverse((child) => {
      if (child.geometry) child.geometry.dispose();
      const material = child.material;
      if (!material) return;
      (Array.isArray(material) ? material : [material]).forEach(disposeMaterial);
    });
  }

  function clearTags() {
    tags.forEach(disposeSprite);
    tags.length = 0;
    highlightMap.clear();
  }

  function clearTorque() {
    torqueSprites.forEach(disposeSprite);
    torqueSprites.length = 0;
  }

  /**
   * Gives every mesh an explode vector and a home position.
   * Explicit vectors from the procedural models win; anything else is pushed
   * radially away from the assembly centroid, scaled by its distance.
   */
  function prepareExplode(group) {
    const box = new THREE.Box3().setFromObject(group);
    const centroid = box.isEmpty() ? new THREE.Vector3() : box.getCenter(new THREE.Vector3());
    const span = box.isEmpty() ? 1 : Math.max(0.001, box.getSize(new THREE.Vector3()).length() * 0.5);
    group.traverse((obj) => {
      if (!obj.isMesh) return;
      if (!obj.userData.home) obj.userData.home = obj.position.clone();
      if (obj.userData.explodeExplicit) return;
      const world = obj.getWorldPosition(scratchWorld).clone();
      const direction = world.sub(centroid);
      if (direction.lengthSq() < 1e-6) direction.set(0, 1, 0);
      const reach = Math.min(1, world.distanceTo(centroid) / span);
      obj.userData.explode = direction.normalize().multiplyScalar(0.35 + 0.65 * reach);
    });
  }

  function normalizeModel(group) {
    group.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(group);
    if (box.isEmpty()) return group;
    const size = box.getSize(new THREE.Vector3());
    const longest = Math.max(size.x, size.y, size.z) || 1;
    group.scale.multiplyScalar(MODEL_TARGET_SIZE / longest);
    group.updateMatrixWorld(true);
    const recentred = new THREE.Box3().setFromObject(group);
    group.position.sub(recentred.getCenter(new THREE.Vector3()));
    group.updateMatrixWorld(true);
    return group;
  }

  function mount(group) {
    clearTags();
    clearTorque();
    if (root) disposeObject(root);
    assembly.clear();
    root = group;
    assembly.add(root);
    root.traverse((obj) => {
      if (obj.isMesh) obj.userData.baseRot = obj.rotation.clone();
    });
    prepareExplode(root);
    isolated = null;
    focusName = null;
    applyView();
    if (torqueOn) showTorque(true);
  }

  // Bumped on every mount request: a slow upload that finishes after the user
  // already switched assembly must not overwrite the newer model.
  let mountToken = 0;

  function setAssembly(id) {
    mountToken += 1;
    mount(buildAssembly(THREE, id));
  }

  function loadCustom(url) {
    mountToken += 1;
    const token = mountToken;
    return new Promise((resolve, reject) => {
      loader.load(
        url,
        (gltf) => {
          const group = gltf.scene;
          if (token !== mountToken) {
            // A newer assembly won the race: free this download instead of
            // leaking its GPU buffers.
            disposeObject(group);
            resolve(group);
            return;
          }
          group.traverse((obj) => {
            if (!obj.isMesh) return;
            obj.userData.selectable = true;
            if (obj.material) {
              const mat = obj.material.clone();
              mat.userData.base = mat.color ? mat.color.clone() : new THREE.Color("#cccccc");
              obj.material = mat;
            }
          });
          normalizeModel(group);
          mount(group);
          hotspotsFromModel(group);
          resolve(group);
        },
        undefined,
        (error) => {
          console.error("T.I.M. 3D lab: the assembly could not be loaded.", error);
          reject(error);
        },
      );
    });
  }

  function hotspotsFromModel(group) {
    const seen = new Set();
    const hotspots = [];
    if (!group) return hotspots;
    group.traverse((obj) => {
      if (!obj.isMesh) return;
      const raw = String(obj.name || "").trim();
      if (!raw || /^(node|mesh|object|group|scene)_?\d*$/i.test(raw)) return;
      const mesh = raw.replace(/[^a-zA-Z0-9_]+/g, "_").replace(/^_+|_+$/g, "").toLowerCase();
      if (!mesh || seen.has(mesh)) return;
      seen.add(mesh);
      hotspots.push({ mesh, display_name: titleCase(raw), subsystem: subsystemFor(raw) });
    });
    canvas.dispatchEvent(new CustomEvent("tim-hotspots", { detail: { hotspots } }));
    return hotspots;
  }

  function applyView() {
    root.traverse((obj) => {
      if (!obj.isMesh || !obj.material) return;
      const mat = obj.material;
      const focused = isMatch(obj, focusName);
      const kept = isolated ? isMatch(obj, isolated) : false;
      let opacity = 1;
      let wireframe = viewMode === "wireframe";
      if (viewMode === "xray" && !focused && !kept) {
        if (obj.userData.internal) {
          opacity = 1;
        } else if (obj.userData.shell) {
          opacity = 0.18;
          wireframe = true;
        } else {
          opacity = 0.4;
        }
      }
      if (isolated) {
        // Isolation always wins over the x-ray material pass.
        opacity = kept ? 1 : 0.05;
        if (!kept) wireframe = false;
      }
      mat.wireframe = wireframe;
      mat.transparent = opacity < 0.99;
      mat.opacity = opacity;
      mat.depthWrite = opacity > 0.5;
    });
  }

  function showTorque(on) {
    torqueOn = Boolean(on);
    clearTorque();
    if (!torqueOn) return;
    root.traverse((obj) => {
      if (!obj.userData.torqueIndex) return;
      const sprite = makeTorqueSprite(THREE, obj.userData.torqueIndex);
      sprite.userData.follow = obj;
      assembly.add(sprite);
      torqueSprites.push(sprite);
    });
  }

  function applyHighlights(list) {
    clearTags();
    (list || []).forEach((item) => {
      const level = item.role === "primary" ? "critical" : item.role === "secondary" ? "warning" : (item.level || "warning");
      const color = item.color || FAULT_COLORS[level] || FAULT_COLORS.warning;
      meshesNamed(root, item.mesh).forEach((mesh, index) => {
        highlightMap.set(mesh.uuid, { color, level: FAULT_COLORS[level] ? level : "warning" });
        if (index === 0 && item.tag) {
          const tag = makeTag(THREE, item.tag, color);
          tag.userData.follow = mesh;
          assembly.add(tag);
          tags.push(tag);
        }
      });
    });
  }

  function setFaultHighlight(list) {
    highlightMap.clear();
    (list || []).forEach((item) => {
      const name = item.mesh || item.part_id || item.part;
      const level = FAULT_COLORS[item.level] ? item.level : "warning";
      meshesNamed(root, name).forEach((mesh) => {
        highlightMap.set(mesh.uuid, { color: FAULT_COLORS[level], level });
      });
    });
  }

  function focusPart(name) {
    if (!name) return false;
    const meshes = meshesNamed(root, name);
    if (!meshes.length) return false;
    const box = new THREE.Box3();
    meshes.forEach((mesh) => box.expandByObject(mesh));
    if (box.isEmpty()) return false;
    const center = box.getCenter(new THREE.Vector3());
    const radius = Math.max(0.1, box.getBoundingSphere(new THREE.Sphere()).radius);
    focusName = name;
    framing.center.copy(center);
    const direction = camera.position.clone().sub(controls.target);
    if (direction.lengthSq() < 1e-6) direction.copy(DEFAULT_CAMERA);
    direction.normalize();
    const distance = THREE.MathUtils.clamp(radius * 3.6, controls.minDistance, controls.maxDistance);
    framing.position.copy(center).addScaledVector(direction, distance);
    framing.active = true;
    applyView();
    return true;
  }

  function setExplodedProgress(value) {
    explodeTarget = Math.max(0, Math.min(1, Number(value) || 0));
  }

  function resetView() {
    isolated = null;
    focusName = null;
    torqueOn = false;
    clearTorque();
    clearTags();
    explodeTarget = 0;
    viewMode = "solid";
    framing.center.copy(DEFAULT_TARGET);
    framing.position.copy(DEFAULT_CAMERA);
    framing.active = true;
    applyView();
  }

  function command(message) {
    if (!message) return;
    const action = message.action || "focus";
    const part = message.part_id || message.part || message.mesh || null;
    if (action === "reset") {
      resetView();
      return;
    }
    if (action === "explode") {
      if (typeof message.explode === "number") setExplodedProgress(message.explode);
      else setExplodedProgress(explodeTarget > 0.05 ? 0 : 0.6);
      return;
    }
    if (action === "highlight") {
      setFaultHighlight(message.parts || message.highlight || []);
      return;
    }
    if (action === "isolate") {
      isolate(part);
      return;
    }
    // focus
    if (part) {
      const ok = focusPart(part);
      setFaultHighlight([{ mesh: part, level: message.fault_level || "warning" }]);
      if (message.explode === true) setExplodedProgress(0.55);
      if (!ok) console.warn(`T.I.M. 3D lab: no mesh matches "${part}" in this assembly.`);
    }
  }

  function pick(event) {
    const rect = canvas.getBoundingClientRect();
    pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    raycaster.setFromCamera(pointer, camera);
    const hits = raycaster.intersectObjects(root.children, true);
    for (const hit of hits) {
      let obj = hit.object;
      while (obj && obj !== root && !obj.userData.selectable) obj = obj.parent;
      if (obj && obj !== root && obj.userData.selectable) return obj;
    }
    return null;
  }

  canvas.addEventListener("click", (event) => {
    const mesh = pick(event);
    if (!mesh) return;
    canvas.dispatchEvent(new CustomEvent("tim-part", { detail: { mesh: mesh.name } }));
  });
  canvas.addEventListener("dblclick", (event) => {
    const mesh = pick(event);
    if (!mesh) {
      resetView();
      return;
    }
    isolate(mesh.name);
  });

  function heatColor(temp) {
    if (temp < 65) return cool.clone();
    if (temp < 95) return cool.clone().lerp(olive, (temp - 65) / 30);
    if (temp < 104) return olive.clone().lerp(copper, (temp - 95) / 9);
    return copper.clone().lerp(hot, Math.min(1, (temp - 104) / 16));
  }

  function pulseFor(level, time) {
    const rate = FAULT_RATE[level] || 0;
    if (!rate) return 0.55;
    return 0.5 + 0.5 * Math.sin(time * rate * Math.PI * 2);
  }

  let rafHandle = null;

  function animate() {
    if (document.hidden) {
      // Stop the WebGL loop while the tab is in the background.
      rafHandle = null;
      return;
    }
    rafHandle = requestAnimationFrame(animate);
    const dt = Math.min(0.05, clock.getDelta());
    const now = clock.elapsedTime;
    const rpm = Number(pids.rpm || 0);
    spin += (rpm / 60) * Math.PI * 2 * dt;
    explodeNow += (explodeTarget - explodeNow) * Math.min(1, dt * 6);
    const temp = Number(pids.coolant_temp_c == null ? 90 : pids.coolant_temp_c);
    const tint = heatColor(temp);
    const load = Number(pids.load_pct || 0) / 100;
    const o2 = Number(pids.o2_b1s1_v == null ? 0.5 : pids.o2_b1s1_v);
    const misfire = (dtcs || []).includes("P0303") || (dtcs || []).includes("P0300");
    const misfirePulse = 0.5 + 0.5 * Math.sin(now * 10);
    const exhaustGlow = Math.min(1, load * 0.7 + Math.max(0, o2 - 0.45)) * 0.45;

    root.traverse((obj) => {
      if (!obj.isMesh || !obj.material) return;
      const home = obj.userData.home;
      const vector = obj.userData.explode;
      if (home && vector) obj.position.copy(home).addScaledVector(vector, explodeNow);
      if (obj.userData.spin && obj.userData.baseRot) {
        const speed = obj.userData.spin === "cam" ? 0.5 : 1;
        obj.rotation.copy(obj.userData.baseRot);
        obj.rotateOnAxis(axisY, spin * speed);
      }
      const base = obj.material.userData.base;
      if (base) obj.material.color.copy(base);
      if (obj.userData.role === "coolant") obj.material.color.copy(tint);

      const entry = highlightMap.get(obj.uuid);
      let emissive = null;
      let strength = 0;
      if (entry) {
        emissive = entry.color;
        strength = 0.25 + 0.75 * pulseFor(entry.level, now);
      } else if (misfire && (obj.userData.role === "misfire" || obj.name === "injector_3" || obj.name === "spark_plug_3" || obj.name === "piston_3")) {
        emissive = FAULT_COLORS.critical;
        strength = 0.2 + 0.8 * misfirePulse;
      } else if (obj.userData.role === "exhaust") {
        emissive = "#d97742";
        strength = exhaustGlow;
      }
      if (emissive) {
        scratchEmissive.set(emissive).multiplyScalar(strength);
        obj.material.emissive.copy(scratchEmissive);
      } else {
        obj.material.emissive.setHex(0x000000);
      }
    });

    tags.forEach((sprite) => {
      if (!sprite.userData.follow) return;
      sprite.userData.follow.getWorldPosition(scratchOffset);
      sprite.position.copy(scratchOffset).add(tagOffset);
    });
    torqueSprites.forEach((sprite) => {
      if (!sprite.userData.follow) return;
      sprite.userData.follow.getWorldPosition(scratchOffset);
      sprite.position.copy(scratchOffset).add(torqueOffset);
    });

    if (framing.active) {
      controls.target.lerp(framing.center, 0.12);
      camera.position.lerp(framing.position, 0.12);
      if (camera.position.distanceTo(framing.position) < 0.01 && controls.target.distanceTo(framing.center) < 0.01) {
        framing.active = false;
      }
    }

    controls.update();
    renderer.render(scene, camera);
  }

  const observer = new ResizeObserver(resize);
  observer.observe(canvas.parentElement || canvas);
  resize();
  setAssembly("inline4_engine");
  rafHandle = requestAnimationFrame(animate);

  document.addEventListener("visibilitychange", () => {
    // Drop the wall-clock gap of the pause so parts do not jump on return.
    clock.getDelta();
    if (!document.hidden && rafHandle === null) rafHandle = requestAnimationFrame(animate);
  });

  function isolate(name) {
    isolated = name || null;
    if (name) focusPart(name);
    else focusName = null;
    applyView();
  }

  return {
    supported: true,
    setAssembly,
    loadCustom,
    loadUploadedModel: loadCustom,
    hotspotsFromModel,
    command,
    setFaultHighlight,
    focusPart,
    setExplodedProgress,
    setExplode: setExplodedProgress,
    setView(mode) {
      viewMode = ["solid", "wireframe", "xray"].includes(mode) ? mode : "solid";
      applyView();
    },
    isolate,
    focus: focusPart,
    resetView,
    showTorque,
    highlight: applyHighlights,
    clearHighlights: clearTags,
    setTelemetry(nextPids, nextDtcs) {
      pids = nextPids || {};
      dtcs = nextDtcs || [];
    },
    applyScene(sceneCommand) {
      if (!sceneCommand) return;
      if (sceneCommand.type === "lab3d.command") {
        command(sceneCommand);
        return;
      }
      if (typeof sceneCommand.explode === "number") setExplodedProgress(sceneCommand.explode);
      if (sceneCommand.view) {
        viewMode = sceneCommand.view;
      }
      if (sceneCommand.isolate === null) {
        isolated = null;
      } else if (sceneCommand.isolate) {
        isolated = sceneCommand.isolate;
      }
      if (sceneCommand.focus) focusPart(sceneCommand.focus);
      if (sceneCommand.torque_sequence) showTorque(true);
      if (Array.isArray(sceneCommand.highlight)) applyHighlights(sceneCommand.highlight);
      applyView();
    },
  };
}
