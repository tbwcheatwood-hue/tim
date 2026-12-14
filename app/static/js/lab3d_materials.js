/**
 * Telemetry and Interface Module (T.I.M.) — procedural PBR material library.
 *
 * Everything here is painted into an offscreen <canvas> at startup and cached,
 * so the lab needs no image download and no network at all. The library is
 * shared by the procedural assemblies (lab3d_models.js) and by imported
 * .glb/.gltf meshes (lab3d.js).
 *
 * Contract for the two consumers:
 *   materialForRole(THREE, role) -> MeshStandardMaterial | MeshPhysicalMaterial
 *   createPBRMaterials(THREE)    -> { role: material } (shared base instances)
 *   inferMaterialRole(name)      -> role for an imported mesh name
 *   applyRoleMaterial(THREE, mesh) -> true when a procedural material was set
 *   isSharedTexture(texture)     -> true for cached maps; never dispose them
 *   roled(THREE, role)           -> materialForRole alias used by models
 *   ROLE_ALIASES                 -> legacy short names (alum, iron, cover ...)
 *   disposePBRMaterials()        -> frees the cache on teardown
 */

const TEXTURE_SIZE = 256;
const SHARED = "timShared";

/* ------------------------------------------------------------------ noise ---- */

/** Deterministic 32-bit LCG: the same texture is painted on every reload. */
function rng(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

/**
 * Seamless tileable value noise: only whole sine periods fit the canvas, so the
 * left edge continues into the right edge with no visible seam.
 */
function tileNoise(x, y, size, periods, phaseX, phaseY) {
  const a = Math.sin((2 * Math.PI * periods * x) / size + phaseX);
  const b = Math.cos((2 * Math.PI * periods * y) / size + phaseY);
  return (a * b + 1) * 0.5;
}

function paint(size, writer) {
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(size, size);
  const data = image.data;
  writer((x, y, value) => {
    const index = (y * size + x) * 4;
    const level = Math.max(0, Math.min(255, Math.round(value)));
    data[index] = level;
    data[index + 1] = level;
    data[index + 2] = level;
    data[index + 3] = 255;
  });
  ctx.putImageData(image, 0, 0);
  return canvas;
}

/* -------------------------------------------------------------- painters ---- */

/** Fine sand-cast speckle: low-frequency blobs plus per-pixel grain. */
function sandCast() {
  const random = rng(0x51a7);
  const grain = new Float32Array(TEXTURE_SIZE * TEXTURE_SIZE);
  for (let i = 0; i < grain.length; i += 1) grain[i] = random() * 46 - 23;
  for (let pass = 0; pass < 3; pass += 1) {
    for (let y = 0; y < TEXTURE_SIZE; y += 1) {
      for (let x = 0; x < TEXTURE_SIZE; x += 1) {
        const i = y * TEXTURE_SIZE + x;
        const near = grain[i] * (pass === 0 ? 1 : 0.55);
        grain[i] = near + (grain[(i + 1) % grain.length] + grain[(i + TEXTURE_SIZE) % grain.length]) * 0.5 * 0.5;
      }
    }
  }
  return (size, seed) =>
    paint(size, (write) => {
      for (let y = 0; y < size; y += 1) {
        for (let x = 0; x < size; x += 1) {
          const blob = tileNoise(x, y, size, 9, seed, seed * 1.7) * 22;
          const coarse = tileNoise(x, y, size, 27, seed * 0.4, seed * 2.1) * 12;
          write(x, y, 128 + grain[y * size + x] + blob + coarse);
        }
      }
    });
}

/** Directional brushed / lathe-turned grain: long streaks along X. */
function brushedGrain() {
  const random = rng(0x9e11);
  const rows = new Float32Array(TEXTURE_SIZE);
  for (let i = 0; i < rows.length; i += 1) rows[i] = (random() - 0.5) * 30;
  return (size, seed) =>
    paint(size, (write) => {
      for (let y = 0; y < size; y += 1) {
        const row = rows[y] + (random() - 0.5) * 9;
        for (let x = 0; x < size; x += 1) {
          const streak = Math.sin((x / size) * Math.PI * 220 + y * 0.35) * 6;
          const wobble = tileNoise(x, y, size, 2, seed, seed) * 8;
          write(x, y, 128 + row + streak + wobble);
        }
      }
    });
}

/** Coarse pitted cast iron: holes and heat-cycled mottling. */
function castPitting() {
  return (size, seed) =>
    paint(size, (write) => {
      const random = rng(0x3c19);
      const pits = [];
      for (let i = 0; i < 220; i += 1) {
        pits.push([random() * size, random() * size, 1 + random() * 4, 20 + random() * 55]);
      }
      for (let y = 0; y < size; y += 1) {
        for (let x = 0; x < size; x += 1) {
          let value =
            128 +
            tileNoise(x, y, size, 4, seed, seed * 1.3) * 26 +
            tileNoise(x, y, size, 16, seed * 2.7, seed * 0.9) * 18;
          for (const [px, py, radius, depth] of pits) {
            const dx = Math.abs(px - x);
            const dy = Math.abs(py - y);
            const wrapped = Math.min(dx, size - dx) ** 2 + Math.min(dy, size - dy) ** 2;
            if (wrapped < radius * radius) value -= depth;
          }
          write(x, y, value);
        }
      }
    });
}

/** Wrinkle-finish powder coat: dense directional folds. */
function wrinkleCoat() {
  return (size, seed) =>
    paint(size, (write) => {
      for (let y = 0; y < size; y += 1) {
        for (let x = 0; x < size; x += 1) {
          const folds =
            Math.sin((x / size) * Math.PI * 62 + Math.cos((y / size) * Math.PI * 12) * 2.4) * 16;
          const ripple = tileNoise(x, y, size, 34, seed, seed * 2.2) * 26;
          write(x, y, 128 + folds + ripple);
        }
      }
    });
}

/* ------------------------------------------------------------- textures ---- */

const cache = new Map();

function texture(THREE, key, painter, seed = 1.3) {
  if (cache.has(key)) return cache.get(key);
  const tex = new THREE.CanvasTexture(painter(TEXTURE_SIZE, seed));
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(2, 2);
  tex.anisotropy = 4;
  tex.userData[SHARED] = true;
  tex.needsUpdate = true;
  cache.set(key, tex);
  return tex;
}

/** True for the cached procedural maps, which many meshes share. */
export function isSharedTexture(value) {
  return Boolean(value && value.userData && value.userData[SHARED]);
}

/* ------------------------------------------------------------ materials ---- */

function standard(THREE, options) {
  return new THREE.MeshStandardMaterial(options);
}

/** One material per role; meshes clone these, so textures stay shared. */
function build(THREE) {
  const sand = texture(THREE, "sand_cast", sandCast(), 1.1);
  const brushed = texture(THREE, "brushed_grain", brushedGrain(), 2.3);
  const pitting = texture(THREE, "cast_pitting", castPitting(), 3.7);
  const wrinkle = texture(THREE, "wrinkle_coat", wrinkleCoat(), 0.6);

  const library = {
    cast_aluminum: standard(THREE, {
      color: 0xb8bec6,
      metalness: 0.82,
      roughness: 0.48,
      bumpMap: sand,
      bumpScale: 0.015,
      roughnessMap: sand,
      name: "cast_aluminum",
    }),
    machined_steel: standard(THREE, {
      color: 0xd8dee6,
      metalness: 0.94,
      roughness: 0.2,
      bumpMap: brushed,
      bumpScale: 0.005,
      roughnessMap: brushed,
      name: "machined_steel",
    }),
    cast_iron: standard(THREE, {
      color: 0x3b3836,
      metalness: 0.72,
      roughness: 0.68,
      bumpMap: pitting,
      bumpScale: 0.025,
      roughnessMap: pitting,
      name: "cast_iron",
    }),
    painted_metal: new THREE.MeshPhysicalMaterial({
      color: 0x262b33,
      metalness: 0.35,
      roughness: 0.32,
      clearcoat: 0.85,
      clearcoatRoughness: 0.14,
      bumpMap: wrinkle,
      bumpScale: 0.02,
      name: "painted_metal",
    }),
    rubber: standard(THREE, {
      color: 0x1a1c1f,
      metalness: 0.02,
      roughness: 0.86,
      name: "rubber",
    }),
    brass_sensor: standard(THREE, {
      color: 0xc2934b,
      metalness: 0.9,
      roughness: 0.28,
      name: "brass_sensor",
    }),
    gasket: standard(THREE, {
      color: 0x2b3a34,
      metalness: 0.05,
      roughness: 0.78,
      bumpMap: sand,
      bumpScale: 0.01,
      name: "gasket",
    }),
    glass_shell: new THREE.MeshPhysicalMaterial({
      color: 0x9fb6c9,
      metalness: 0.0,
      roughness: 0.08,
      transparent: true,
      opacity: 0.22,
      transmission: 0.0,
      side: THREE.DoubleSide,
      name: "glass_shell",
    }),
  };
  for (const material of Object.values(library)) {
    material.userData.role = material.name;
    material.userData.pbr = true;
  }
  return library;
}

/** Legacy short names used by the procedural assembly tables. */
export const ROLE_ALIASES = {
  alum: "cast_aluminum",
  block: "cast_aluminum",
  iron: "cast_iron",
  exhaust: "cast_iron",
  cover: "painted_metal",
  paint: "painted_metal",
  plastic: "painted_metal",
  steel: "machined_steel",
  bolt: "machined_steel",
  copper: "brass_sensor",
  brass: "brass_sensor",
  sensor: "brass_sensor",
  water: "glass_shell",
  porcelain: "cast_aluminum",
  pad: "gasket",
};

export const MATERIAL_ROLES = Object.keys(ROLE_ALIASES).reduce((roles, alias) => {
  const role = ROLE_ALIASES[alias];
  if (!roles.includes(role)) roles.push(role);
  return roles;
}, ["cast_aluminum", "machined_steel", "cast_iron", "painted_metal", "rubber", "brass_sensor", "gasket"]);

/** The whole library, created once per page and cloned by the caller. */
export function createPBRMaterials(THREE) {
  if (!cache.has("__library")) cache.set("__library", build(THREE));
  return cache.get("__library");
}

/** Resolves a full role name or a legacy short name to one material. */
export function materialForRole(THREE, role) {
  const library = createPBRMaterials(THREE);
  const key = library[role] ? role : ROLE_ALIASES[role] || "cast_aluminum";
  return (library[key] || library.cast_aluminum).clone();
}

export const roled = materialForRole;

/* ----------------------------------------------------- imported meshes ---- */

const NAME_ROLES = [
  [/gasket|shim|washer|o[_-]?ring|seal|cork/, "gasket"],
  [/belt|hose|boot|bushing|mount|damper|rubber|tire|tyre/, "rubber"],
  [/sensor|injector|fitting|nipple|banjo|brass|copper|thermostat/, "brass_sensor"],
  [/exhaust|header|downpipe|catal|manifold_out|cast_?iron|turbine/, "cast_iron"],
  [/shaft|pulley|gear|cam|lobe|piston|rod|crank|rotor|sprocket|bolt|nut|stud|spring|valve_?stem|bearing/, "machined_steel"],
  [/cover|lid|cap|panel|shroud|bracket|valve_?cover/, "painted_metal"],
  [/block|head|housing|crankcase|sump|pan|body|case|flange|intake|manifold/, "cast_aluminum"],
];

/** Picks the closest procedural material for an imported mesh name. */
export function inferMaterialRole(name) {
  const lower = String(name || "").toLowerCase();
  for (const [pattern, role] of NAME_ROLES) {
    if (pattern.test(lower)) return role;
  }
  return "machined_steel";
}

function hasBakedMaps(material) {
  if (!material) return false;
  return Boolean(material.map || material.normalMap || material.roughnessMap || material.metalnessMap);
}

/**
 * Gives an untextured imported mesh a matching procedural material.
 * Meshes that already carry baked maps keep their own material untouched.
 */
export function applyRoleMaterial(THREE, mesh) {
  if (!mesh || !mesh.material) return false;
  const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
  if (materials.some(hasBakedMaps)) return false;
  const role = inferMaterialRole(mesh.name);
  mesh.material = materialForRole(THREE, role);
  mesh.userData.materialRole = role;
  return true;
}

/** Frees every cached texture and base material (page teardown only). */
export function disposePBRMaterials() {
  for (const entry of cache.values()) {
    if (entry && typeof entry.dispose === "function") {
      entry.dispose();
      continue;
    }
    if (entry && entry.isObject3D) continue;
  }
  const library = cache.get("__library");
  if (library) {
    for (const material of Object.values(library)) material.dispose();
  }
  cache.clear();
}
