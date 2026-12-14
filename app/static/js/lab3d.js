/**
 * Telemetry and Interface Module (T.I.M.) — photoreal exploded-view lab.
 *
 * Everything it needs ships with the app: Three.js, OrbitControls and
 * GLTFLoader come from /static/vendor/three/, and the environment map and all
 * PBR maps are painted into offscreen canvases at startup. Zero network.
 *
 * The page controller talks to this module through:
 *   command(msg)            lab3d.command from the voice router / LLM tools
 *   setFaultHighlight(list) DTC system highlighting ({mesh|part_id, level})
 *   focusPart(name)         smooth camera framing of one mesh
 *   setExplodedProgress(v)  0..1 exploded view (setExplode is an alias)
 *   setLighting(mode)       'shop' | 'studio' | 'contrast'
 *   resetView()             collapse, un-isolate, default camera
 *   loadUploadedModel(url)  uploaded .glb/.gltf (loadCustom is an alias)
 *   hotspotsFromModel(g)    clickable hotspots from GLTF node names
 */
import * as THREE from "three";
import { OrbitControls } from "/static/vendor/three/OrbitControls.js";
import { GLTFLoader } from "/static/vendor/three/GLTFLoader.js";
import { buildAssembly } from "/static/js/lab3d_models.js";
import {
  materialForRole,
  inferMaterialRole,
  applyRoleMaterial,
  isSharedTexture,
} from "/static/js/lab3d_materials.js";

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

/** The garage floor: every assembly is grounded with its lowest point here. */
const FLOOR_Y = -0.85;
const MODEL_TARGET_SIZE = 4.0;
const DEFAULT_CAMERA = new THREE.Vector3(3.2, 1.85, 3.6);
const DEFAULT_TARGET = new THREE.Vector3(0, FLOOR_Y + 0.55, 0);

/** Bolt-axis explode directions for nodes that only carry a name. */
const BOLT_AXES = [
  [/valve_?cover|rocker_?cover|cam_?cover/, [0, 1, 0]],
  [/oil_?pan|sump|drain/, [0, -1, 0]],
  [/intake|inlet|manifold_in/, [-1, 0, 0]],
  [/exhaust|header|downpipe/, [1, 0, 0]],
  [/timing|pulley|belt|sprocket|cam_?gear|water_?pump|alternator/, [0, 0, 1]],
  [/crank|rod|piston|journal/, [0, 0.5, 0]],
];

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

function lightingModeOf(value) {
  const key = String(value == null ? "" : value).trim().toLowerCase();
  if (key === "studio" || key === "studio inspect" || key === "inspect") return "studio";
  if (key === "contrast" || key === "high-contrast" || key === "high contrast") return "contrast";
  return "shop";
}

/** Lighting presets: colours and intensities only, so a switch is instant. */
const LIGHTING = {
  shop: {
    exposure: 1.05,
    hemi: { sky: 0x39424e, ground: 0x140f0a, intensity: 0.42 },
    key: { color: 0xfff1e0, intensity: 3.0 },
    rim: { color: 0x9dc4ff, intensity: 1.35 },
    fill: { color: 0xffb066, intensity: 0.55 },
    environment: 1.0,
  },
  studio: {
    exposure: 1.18,
    hemi: { sky: 0x5d6773, ground: 0x1b1b1e, intensity: 0.6 },
    key: { color: 0xffffff, intensity: 3.6 },
    rim: { color: 0xdfe9ff, intensity: 1.9 },
    fill: { color: 0xffffff, intensity: 0.8 },
    environment: 1.3,
  },
  contrast: {
    exposure: 1.02,
    hemi: { sky: 0x1d2430, ground: 0x0a0c0f, intensity: 0.16 },
    key: { color: 0xffe6c4, intensity: 2.4 },
    rim: { color: 0x6ea8ff, intensity: 2.7 },
    fill: { color: 0xff7a3c, intensity: 0.25 },
    environment: 0.55,
  },
};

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
    setLighting: noop,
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

/** Radial studio vignette painted once, blended under the assembly. */
function vignetteTexture(THREE) {
  const size = 256;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const gradient = ctx.createRadialGradient(size / 2, size / 2, size * 0.1, size / 2, size / 2, size * 0.5);
  gradient.addColorStop(0, "rgba(38,46,56,0.0)");
  gradient.addColorStop(0.55, "rgba(18,22,27,0.45)");
  gradient.addColorStop(1, "rgba(5,7,9,0.9)");
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, size, size);
  const texture = new THREE.CanvasTexture(canvas);
  if ("SRGBColorSpace" in THREE) texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

export function createLab(canvas) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: false,
      powerPreference: "high-performance",
    });
  } catch (error) {
    console.error("T.I.M. 3D lab: WebGL is unavailable, the rest of the app still works.", error);
    return unsupportedLab(error);
  }

  const maxPixelRatio = () => Math.min(window.devicePixelRatio || 1, 2);
  renderer.setPixelRatio(maxPixelRatio());
  renderer.setClearColor(0x0b0d10, 1);
  if ("SRGBColorSpace" in THREE) renderer.outputColorSpace = THREE.SRGBColorSpace;
  if ("ACESFilmicToneMapping" in THREE) renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = LIGHTING.shop.exposure;
  renderer.shadowMap.enabled = true;
  if ("PCFSoftShadowMap" in THREE) renderer.shadowMap.type = THREE.PCFSoftShadowMap;

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0x0b0d10, 11, 30);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.05, 80);
  camera.position.copy(DEFAULT_CAMERA);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.target.copy(DEFAULT_TARGET);
  controls.maxDistance = 22;
  controls.minDistance = 0.4;

  /* ------------------------------------------------------- light rig ---- */

  const hemisphere = new THREE.HemisphereLight(0x39424e, 0x140f0a, 0.42);
  scene.add(hemisphere);

  const key = new THREE.DirectionalLight(0xfff1e0, 3.0);
  key.position.set(4.6, 7.4, 3.6);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  key.shadow.bias = -0.0005;
  key.shadow.normalBias = 0.02;
  key.shadow.camera.near = 0.5;
  key.shadow.camera.far = 24;
  key.shadow.camera.left = -3.4;
  key.shadow.camera.right = 3.4;
  key.shadow.camera.top = 3.4;
  key.shadow.camera.bottom = -3.4;
  key.shadow.camera.updateProjectionMatrix();
  scene.add(key);
  scene.add(key.target);

  const rim = new THREE.DirectionalLight(0x9dc4ff, 1.35);
  rim.position.set(-5.2, 3.2, -4.6);
  scene.add(rim);

  const fill = new THREE.DirectionalLight(0xffb066, 0.55);
  fill.position.set(-2.2, 1.4, 3.4);
  scene.add(fill);

  /* ---------------------------------------------------------- floor ---- */

  const floor = new THREE.Group();
  floor.name = "garage_floor";
  const receiver = new THREE.Mesh(
    new THREE.PlaneGeometry(16, 16),
    new THREE.ShadowMaterial({ opacity: 0.45 }),
  );
  receiver.rotation.x = -Math.PI / 2;
  receiver.position.y = FLOOR_Y;
  receiver.receiveShadow = true;
  floor.add(receiver);

  const grid = new THREE.GridHelper(10, 40, 0x2a3138, 0x191e24);
  grid.position.y = FLOOR_Y + 0.002;
  (Array.isArray(grid.material) ? grid.material : [grid.material]).forEach((material) => {
    material.transparent = true;
    material.opacity = 0.4;
    material.depthWrite = false;
  });
  floor.add(grid);

  const vignette = new THREE.Mesh(
    new THREE.PlaneGeometry(11, 11),
    new THREE.MeshBasicMaterial({
      map: vignetteTexture(THREE),
      transparent: true,
      depthWrite: false,
      opacity: 0.85,
    }),
  );
  vignette.rotation.x = -Math.PI / 2;
  vignette.position.y = FLOOR_Y + 0.004;
  floor.add(vignette);
  scene.add(floor);

  /* -------------------------------------------------- offline IBL ---- */

  /**
   * Bakes a procedural shop bay into a PMREM cube map. A GPU without float
   * render targets throws here; the analytic rig above still lights the scene.
   */
  function bakeStudioGarageEnvironment() {
    if (!("PMREMGenerator" in THREE)) {
      return null;
    }
    const envScene = new THREE.Scene();
    try {
      const panel = (width, height, color, intensity, position, rotation) => {
        const geometry = new THREE.PlaneGeometry(width, height);
        const material = new THREE.MeshBasicMaterial({ color: new THREE.Color(color).multiplyScalar(intensity) });
        const mesh = new THREE.Mesh(geometry, material);
        mesh.position.set(position[0], position[1], position[2]);
        mesh.rotation.set(rotation[0], rotation[1], rotation[2]);
        envScene.add(mesh);
        return mesh;
      };
      // Overhead shop light panels.
      panel(4.2, 1.1, 0xfff3e2, 7.5, [0, 4.2, 0], [Math.PI / 2, 0, 0]);
      panel(3.0, 0.9, 0xfff0d8, 5.5, [0, 4.0, 2.6], [Math.PI / 2, 0.12, 0]);
      panel(3.0, 0.9, 0xfff0d8, 5.5, [0, 4.0, -2.6], [Math.PI / 2, -0.12, 0]);
      // Warm tungsten bounce off the rear wall, cool skylight from the left.
      panel(5.0, 3.0, 0xff9a4d, 1.5, [0, 1.6, -5.0], [0, 0, 0]);
      panel(3.6, 2.6, 0x9fc4ff, 2.1, [-5.0, 2.4, 0.4], [0, Math.PI / 2, 0]);
      panel(3.0, 2.0, 0x2a3a4a, 0.6, [5.0, 1.8, 0], [0, -Math.PI / 2, 0]);
      // Dark floor bounce keeps the underside of the engine from going flat.
      panel(8.0, 8.0, 0x14171c, 1.0, [0, -1.0, 0], [-Math.PI / 2, 0, 0]);

      const generator = new THREE.PMREMGenerator(renderer);
      if (typeof generator.compileCubemapShader === "function") generator.compileCubemapShader();
      const target = generator.fromScene(envScene, 0.04);
      generator.dispose();
      return target;
    } catch (error) {
      console.warn("T.I.M. 3D lab: the procedural environment map could not be baked, using analytic lights only.", error);
      return null;
    } finally {
      envScene.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        if (obj.material) {
          (Array.isArray(obj.material) ? obj.material : [obj.material]).forEach((material) => {
            if (material.map) material.map.dispose();
            material.dispose();
          });
        }
      });
    }
  }

  const environmentTarget = bakeStudioGarageEnvironment();
  if (environmentTarget) {
    scene.environment = environmentTarget.texture;
    if ("environmentIntensity" in scene) scene.environmentIntensity = LIGHTING.shop.environment;
  }

  let lightingMode = "shop";

  /** Switches the light rig. Cheap and idempotent: no environment re-bake. */
  function setLighting(mode) {
    lightingMode = lightingModeOf(mode);
    const preset = LIGHTING[lightingMode];
    hemisphere.color.setHex(preset.hemi.sky);
    hemisphere.groundColor.setHex(preset.hemi.ground);
    hemisphere.intensity = preset.hemi.intensity;
    key.color.setHex(preset.key.color);
    key.intensity = preset.key.intensity;
    rim.color.setHex(preset.rim.color);
    rim.intensity = preset.rim.intensity;
    fill.color.setHex(preset.fill.color);
    fill.intensity = preset.fill.intensity;
    renderer.toneMappingExposure = preset.exposure;
    if ("environmentIntensity" in scene) scene.environmentIntensity = preset.environment;
    for (const material of floorMaterials()) {
      if (material.isMeshBasicMaterial) material.opacity = lightingMode === "contrast" ? 0.55 : 0.85;
    }
    return lightingMode;
  }

  function floorMaterials() {
    const found = [];
    floor.traverse((obj) => {
      if (!obj.material) return;
      (Array.isArray(obj.material) ? obj.material : [obj.material]).forEach((material) => found.push(material));
    });
    return found;
  }

  /* ---------------------------------------------------------- state ---- */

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
  /** mesh -> {color, level} of the untouched material, for a clean restore. */
  const materialState = new WeakMap();
  /** mesh -> {emissive, emissiveIntensity} saved before a fault pulse. */
  const emissiveState = new WeakMap();
  const tags = [];
  const torqueSprites = [];
  const framing = { active: false, center: new THREE.Vector3(), position: new THREE.Vector3() };
  // Last fit of the mounted assembly: explode framing is derived from it, so
  // dragging the slider never compounds a zoom.
  const fitted = {
    center: new THREE.Vector3(),
    direction: new THREE.Vector3(0, 0.4, 1).normalize(),
    distance: 5,
  };
  const scratchWorld = new THREE.Vector3();
  const scratchEmissive = new THREE.Color();
  const scratchOffset = new THREE.Vector3();
  const scratchDirection = new THREE.Vector3();
  const tagOffset = new THREE.Vector3(0, 0.22, 0);
  const torqueOffset = new THREE.Vector3(0, 0.16, 0);
  const axisY = new THREE.Vector3(0, 1, 0);
  const stillVector = new THREE.Vector3(0, 0, 0);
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
    renderer.setPixelRatio(maxPixelRatio());
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }

  const TEXTURE_SLOTS = [
    "map", "normalMap", "roughnessMap", "metalnessMap", "emissiveMap",
    "aoMap", "alphaMap", "bumpMap", "displacementMap", "specularMap",
    "lightMap", "envMap", "clearcoatMap", "clearcoatRoughnessMap",
    "clearcoatNormalMap", "sheenColorMap", "sheenRoughnessMap",
    "specularIntensityMap", "specularColorMap", "transmissionMap",
    "thicknessMap", "iridescenceMap", "iridescenceThicknessMap", "anisotropyMap",
  ];

  function disposeMaterial(material) {
    if (!material) return;
    TEXTURE_SLOTS.forEach((slot) => {
      const texture = material[slot];
      // The procedural PBR maps are shared by every mesh: never free them here.
      if (texture && typeof texture.dispose === "function" && !isSharedTexture(texture)) texture.dispose();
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

  function forEachMaterial(obj, visit) {
    const list = obj.userData.materialList;
    if (list && list.length) {
      for (let index = 0; index < list.length; index += 1) visit(list[index], index);
      return;
    }
    if (obj.material) visit(obj.material, 0);
  }

  /** Remembers the untouched look so x-ray, isolate and faults can restore it. */
  function captureMaterialState(group) {
    group.traverse((obj) => {
      if (!obj.isMesh) return;
      if (Array.isArray(obj.material)) {
        obj.material = obj.material.map((material) => material.clone());
        obj.userData.materialList = obj.material;
      }
      const first = (obj.userData.materialList || [obj.material])[0];
      if (first && first.color && !first.userData.base) first.userData.base = first.color.clone();
      obj.userData.opacityState = (obj.userData.materialList || [obj.material]).map((material) => ({
        wireframe: Boolean(material.wireframe),
        transparent: Boolean(material.transparent),
        opacity: material.opacity == null ? 1 : material.opacity,
        depthWrite: material.depthWrite !== false,
        side: material.side,
      }));
      materialState.set(obj, obj.userData.opacityState);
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

  /** Axis-aligned explode vector for a node that only carries a name. */
  function axisForName(name) {
    const lower = String(name || "").toLowerCase();
    for (const [pattern, axis] of BOLT_AXES) {
      if (pattern.test(lower)) return axis;
    }
    return null;
  }

  /**
   * Gives every mesh an explode vector and a home position.
   * Precedence: explicit explodeDir/explodeDist (multi-part assemblies), the
   * legacy explicit explode array, a bolt-axis guess from the node name, then
   * a radial push from the assembly centroid for unknown nodes.
   */
  function prepareExplode(group) {
    const box = new THREE.Box3().setFromObject(group);
    const centroid = box.isEmpty() ? new THREE.Vector3() : box.getCenter(new THREE.Vector3());
    const span = box.isEmpty() ? 1 : Math.max(0.001, box.getSize(new THREE.Vector3()).length() * 0.5);
    group.updateMatrixWorld(true);
    group.traverse((obj) => {
      if (!obj.isMesh) return;
      if (!obj.userData.home) obj.userData.home = obj.position.clone();
      const declared = obj.userData.explodeDir;
      if (declared) {
        const direction = Array.isArray(declared)
          ? scratchDirection.set(declared[0] || 0, declared[1] || 0, declared[2] || 0)
          : scratchDirection.copy(declared);
        const declaredDist = Number(obj.userData.explodeDist);
        const reach = Number.isFinite(declaredDist)
          ? declaredDist
          : Math.max(0.3, Math.min(span, direction.length() || span * 0.45));
        obj.userData.explodeOffset = direction.clone().normalize().multiplyScalar(reach);
        obj.userData.explodeExplicit = true;
        return;
      }
      if (obj.userData.explodeExplicit) {
        const stored = obj.userData.explode;
        obj.userData.explodeOffset = stored ? new THREE.Vector3(stored.x, stored.y, stored.z) : stillVector.clone();
        return;
      }
      const axis = axisForName(obj.name);
      if (axis) {
        obj.userData.explodeOffset = new THREE.Vector3(axis[0], axis[1], axis[2])
          .normalize()
          .multiplyScalar(Math.max(0.3, span * 0.45));
        return;
      }
      const world = obj.getWorldPosition(scratchWorld).clone();
      const direction = world.sub(centroid);
      if (direction.lengthSq() < 1e-6) direction.set(0, 1, 0);
      const reach = Math.min(1, world.distanceTo(centroid) / span);
      obj.userData.explodeOffset = direction.normalize().multiplyScalar(0.35 + 0.65 * reach);
    });
  }

  /** Puts the lowest point of the assembly on the garage floor. */
  function ground() {
    root.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(root);
    if (box.isEmpty()) return;
    const shift = FLOOR_Y - box.min.y;
    if (Math.abs(shift) > 1e-3) {
      root.position.y += shift;
      root.updateMatrixWorld(true);
    }
    // Keep the shadow frustum on the part of the floor the assembly covers.
    const grounded = new THREE.Box3().setFromObject(root);
    if (!grounded.isEmpty()) {
      const size = grounded.getSize(new THREE.Vector3());
      const radius = Math.max(1.2, Math.max(size.x, size.z) * 0.9);
      key.shadow.camera.left = -radius;
      key.shadow.camera.right = radius;
      key.shadow.camera.top = radius;
      key.shadow.camera.bottom = -radius;
      key.shadow.camera.updateProjectionMatrix();
      key.target.position.set(0, FLOOR_Y + size.y * 0.4, 0);
      key.target.updateMatrixWorld();
    }
  }

  function normalizeModel(group) {
    group.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(group);
    if (box.isEmpty()) return group;
    const size = box.getSize(new THREE.Vector3());
    const longest = Math.max(size.x, size.y, size.z) || 1;
    group.scale.multiplyScalar(MODEL_TARGET_SIZE / longest);
    group.updateMatrixWorld(true);
    const scaled = new THREE.Box3().setFromObject(group);
    const center = scaled.getCenter(new THREE.Vector3());
    // Centre horizontally, then rest the lowest point on the garage floor.
    group.position.x -= center.x;
    group.position.z -= center.z;
    group.position.y += FLOOR_Y - scaled.min.y;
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
      if (!obj.isMesh) return;
      obj.userData.baseRot = obj.rotation.clone();
      obj.castShadow = true;
      obj.receiveShadow = true;
      // A mesh that brought neither maps nor a base colour gets the procedural
      // PBR material that matches its name (imported CAD parts mostly).
      const current = Array.isArray(obj.material) ? null : obj.material;
      if (current && !current.userData.base && !current.map && !current.normalMap) {
        const role = obj.userData.materialRole || inferMaterialRole(obj.name);
        obj.material = materialForRole(THREE, role);
        obj.userData.materialRole = role;
      }
    });
    captureMaterialState(root);
    ground();
    prepareExplode(root);
    isolated = null;
    focusName = null;
    // Frame whatever was just mounted: a CAD model and the procedural engine
    // are very different sizes, so a fixed camera leaves one of them tiny.
    fitView();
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
            obj.castShadow = true;
            obj.receiveShadow = true;
            // CAD exports often ship positions only: without normals the PBR
            // shading is pure black, so derive them once on load.
            if (obj.geometry && !obj.geometry.attributes.normal && obj.geometry.computeVertexNormals) {
              obj.geometry.computeVertexNormals();
            }
            // Baked PBR textures survive; an untextured CAD mesh gets the
            // procedural material that matches its name.
            if (!obj.material) {
              obj.material = materialForRole(THREE, inferMaterialRole(obj.name));
            } else if (!applyRoleMaterial(THREE, obj)) {
              obj.material = Array.isArray(obj.material)
                ? obj.material.map((material) => material.clone())
                : obj.material.clone();
            }
            if (obj.material) {
              (Array.isArray(obj.material) ? obj.material : [obj.material]).forEach((material) => {
                if (material.color) material.userData.base = material.color.clone();
              });
            }
            if (!obj.userData.materialRole) obj.userData.materialRole = inferMaterialRole(obj.name);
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

  /** X-ray, wireframe and isolate. Solid restores every original state exactly. */
  function applyView() {
    root.traverse((obj) => {
      if (!obj.isMesh) return;
      const focused = isMatch(obj, focusName);
      const kept = isolated ? isMatch(obj, isolated) : false;
      const originals = materialState.get(obj) || [];
      forEachMaterial(obj, (material, index) => {
        const original = originals[index] || { wireframe: false, transparent: false, opacity: 1, depthWrite: true };
        let opacity = original.opacity;
        let wireframe = viewMode === "wireframe" ? true : original.wireframe;
        let transparent = original.transparent;
        let depthWrite = original.depthWrite;
        if (viewMode === "xray" && !focused && !kept) {
          if (obj.userData.internal) {
            opacity = original.opacity;
          } else if (obj.userData.shell) {
            opacity = 0.18;
            wireframe = true;
            transparent = true;
            depthWrite = false;
          } else {
            opacity = 0.4;
            transparent = true;
            depthWrite = false;
          }
        }
        if (isolated) {
          // Isolation always wins over the x-ray material pass.
          opacity = kept ? original.opacity : 0.05;
          if (!kept) {
            wireframe = false;
            transparent = true;
            depthWrite = false;
          }
        }
        // A shader recompile is only needed when a flag actually changed: the
        // explode slider and camera framing call applyView on every tick.
        const previous = material.userData.viewState;
        if (
          !previous ||
          previous.wireframe !== wireframe ||
          previous.transparent !== transparent ||
          previous.opacity !== opacity ||
          previous.depthWrite !== depthWrite
        ) {
          material.wireframe = wireframe;
          material.transparent = transparent;
          material.opacity = opacity;
          material.depthWrite = depthWrite;
          material.needsUpdate = true;
          material.userData.viewState = { wireframe, transparent, opacity, depthWrite };
        }
      });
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
    const distance = THREE.MathUtils.clamp(radius * 3.6, controls.minDistance + 0.3, controls.maxDistance - 0.5);
    framing.position.copy(center).addScaledVector(direction, distance);
    framing.active = true;
    applyView();
    return true;
  }

  function setExplodedProgress(value) {
    explodeTarget = Math.max(0, Math.min(1, Number(value) || 0));
    // Keep the opening assembly in frame: refit to the opened shape.
    fitView(explodeTarget);
  }

  /**
   * Frames the whole assembly: the distance comes from its bounding sphere, so
   * a small brake corner and a full engine both fill the viewport.
   */
  function fitView(progress) {
    if (!root) return;
    root.updateMatrixWorld(true);
    const amount = Math.max(0, Math.min(1, progress === undefined ? explodeTarget : Number(progress) || 0));
    let box = extentFor(amount);
    if (box.isEmpty()) box = new THREE.Box3().setFromObject(root);
    if (box.isEmpty()) {
      fitted.center.copy(DEFAULT_TARGET);
      fitted.direction.copy(DEFAULT_CAMERA).normalize();
      fitted.distance = DEFAULT_CAMERA.length();
      applyFraming(explodeTarget);
      return;
    }
    const sphere = box.getBoundingSphere(new THREE.Sphere());
    const size = box.getSize(new THREE.Vector3());
    const vertical = THREE.MathUtils.degToRad(camera.fov);
    const horizontal = 2 * Math.atan(Math.tan(vertical / 2) * Math.max(0.2, camera.aspect || 1));
    // The camera looks along the diagonal, so the visible width of a box is
    // wider than its x extent alone: use the diagonal footprint.
    const footprint = (Math.abs(size.x) + Math.abs(size.z)) * 0.5;
    const needHeight = Math.max(size.y, 0.4) / 2 / Math.tan(vertical / 2);
    const needWidth = Math.max(footprint, 0.4) / 2 / Math.tan(horizontal / 2);
    const distance = Math.min(
      controls.maxDistance - 0.5,
      Math.max(controls.minDistance + 0.3, Math.max(needHeight, needWidth) * 1.28),
    );
    fitted.center.copy(sphere.center);
    // Keep the user's current orbit direction, otherwise a slider move would
    // snap the camera back to the default corner.
    const orbit = camera.position.clone().sub(controls.target);
    fitted.direction.copy(orbit.lengthSq() > 1e-6 ? orbit.normalize() : DEFAULT_CAMERA.clone().normalize());
    fitted.distance = distance;
    applyFraming(amount);
  }

  /** Applies the last fit; the explode amount is already folded into it. */
  function applyFraming(progress) {
    void progress;
    framing.center.copy(fitted.center);
    framing.position.copy(fitted.center).addScaledVector(fitted.direction, fitted.distance);
    framing.active = true;
  }

  /**
   * Bounding box of the assembly as it would look at ``progress`` explode.
   * Without this the top cover/timing parts leave the frame when the slider
   * opens the engine, so the fit is taken on the opened shape.
   */
  function extentFor(progress) {
    const box = new THREE.Box3();
    if (!root) return box;
    const part = new THREE.Box3();
    const moved = new THREE.Vector3();
    root.traverse((obj) => {
      if (!obj.isMesh) return;
      part.setFromObject(obj);
      if (part.isEmpty()) return;
      const offset = obj.userData.explodeOffset;
      // The mesh is where the last animation frame put it: shift it by the
      // difference to the requested amount, so a reset frames the closed
      // engine even while the parts are still on their way back.
      if (offset) {
        const delta = progress - explodeNow;
        if (Math.abs(delta) > 1e-3) {
          moved.copy(offset).multiplyScalar(delta);
          part.translate(moved);
        }
      }
      box.union(part);
    });
    return box;
  }

  function resetView() {
    isolated = null;
    focusName = null;
    torqueOn = false;
    clearTorque();
    clearTags();
    explodeTarget = 0;
    viewMode = "solid";
    fitView();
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
    if (action === "lighting") {
      setLighting(message.mode || message.preset || message.lighting);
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
      if (!obj.isMesh) return;
      const home = obj.userData.home;
      const vector = obj.userData.explodeOffset || obj.userData.explode;
      if (home && vector) obj.position.copy(home).addScaledVector(vector, explodeNow);
      if (obj.userData.spin && obj.userData.baseRot) {
        const speed = obj.userData.spin === "cam" ? 0.5 : 1;
        obj.rotation.copy(obj.userData.baseRot);
        obj.rotateOnAxis(axisY, spin * speed);
      }
      const coolant = obj.userData.role === "coolant";
      forEachMaterial(obj, (material) => {
        const base = material.userData.base;
        if (base) material.color.copy(base);
        if (coolant) material.color.copy(tint);
      });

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
      let saved = emissiveState.get(obj);
      if (emissive && !saved) {
        saved = {
          entries: (obj.userData.materialList || [obj.material]).map((entry2) => ({
            material: entry2,
            emissive: entry2.emissive ? entry2.emissive.clone() : null,
            intensity: entry2.emissiveIntensity == null ? 1 : entry2.emissiveIntensity,
          })),
        };
        emissiveState.set(obj, saved);
      }
      if (emissive) {
        // Pulse only the emission: metalness, roughness and every map stay.
        scratchEmissive.set(emissive).multiplyScalar(strength * 1.35);
        forEachMaterial(obj, (material) => {
          if (!material.emissive) return;
          material.emissive.copy(scratchEmissive);
          material.emissiveIntensity = 1.0 + strength * 0.6;
        });
      } else if (saved) {
        for (const entry2 of saved.entries) {
          if (entry2.emissive && entry2.material.emissive) entry2.material.emissive.copy(entry2.emissive);
          if (entry2.material) entry2.material.emissiveIntensity = entry2.intensity;
        }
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
  setLighting("shop");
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
    setLighting,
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
      if (sceneCommand.lighting) setLighting(sceneCommand.lighting);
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
