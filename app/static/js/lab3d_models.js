/**
 * Telemetry and Interface Module (T.I.M.) — procedural mechanical assemblies.
 *
 * The inline-4 is a composed machine, not a stack of boxes: beveled castings,
 * lathe-turned shafts and pulleys, swept tube runners, extruded cam lobes and
 * instanced ribs. Every mesh keeps a stable name, an explode vector and the
 * metadata the lab and the DTC map read, and every material comes from the
 * offline procedural PBR library — no image download, no network request.
 */

import { createPBRMaterials, ROLE_ALIASES } from "/static/js/lab3d_materials.js";

const HALF_PI = Math.PI / 2;
const TAU = Math.PI * 2;
const BORE_X = [-0.48, -0.16, 0.16, 0.48];

let sharedBank = null;

/* ------------------------------------------------------------------ text ---- */

function titleCase(raw) {
  return String(raw || "")
    .replace(/[_-]+/g, " ")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/\b[a-z]/g, (char) => char.toUpperCase());
}

const SYSTEM_HINTS = [
  [/inject|fuel|rail|throttle|maf|intake|iacv|vacuum|filter/, "intake"],
  [/ignit|spark|coil|plug|distributor/, "ignition"],
  [/exhaust|o2|header|catal|heat/, "exhaust"],
  [/coolant|thermostat|water|pump|radiator|temp/, "cooling"],
  [/brake|rotor|caliper|pad|strut|arm|joint|axle|knuckle|hub|spring/, "brake"],
  [/heater|anode|sink|pipe|supply|vent|drain/, "plumbing"],
  [/cam|crank|piston|rod|block|head|gasket|pan|belt|timing|alternator|cover/, "engine"],
];

function subsystemFor(name) {
  const lower = String(name || "").toLowerCase();
  for (const [pattern, tag] of SYSTEM_HINTS) {
    if (pattern.test(lower)) return tag;
  }
  return "general";
}

/* -------------------------------------------------------------- geometry ---- */

function roundedShape(THREE, width, height, radius) {
  const shape = new THREE.Shape();
  const halfW = width / 2;
  const halfH = height / 2;
  const r = Math.max(0.001, Math.min(radius, halfW * 0.9, halfH * 0.9));
  shape.moveTo(-halfW + r, -halfH);
  shape.lineTo(halfW - r, -halfH);
  shape.quadraticCurveTo(halfW, -halfH, halfW, -halfH + r);
  shape.lineTo(halfW, halfH - r);
  shape.quadraticCurveTo(halfW, halfH, halfW - r, halfH);
  shape.lineTo(-halfW + r, halfH);
  shape.quadraticCurveTo(-halfW, halfH, -halfW, halfH - r);
  shape.lineTo(-halfW, -halfH + r);
  shape.quadraticCurveTo(-halfW, -halfH, -halfW + r, -halfH);
  return shape;
}

/** Beveled plate: an extruded rounded rectangle, centred on its own depth. */
function plateGeo(THREE, width, height, depth, bevel = 0.012, bevelSegments = 2) {
  const shape = roundedShape(THREE, width, height, Math.max(bevel, Math.min(width, height) * 0.08));
  const thickness = Math.max(0.004, depth - bevel * 2);
  const geometry = new THREE.ExtrudeGeometry(shape, {
    depth: thickness,
    bevelEnabled: true,
    bevelSize: bevel,
    bevelThickness: bevel,
    bevelSegments,
    curveSegments: 6,
    steps: 1,
  });
  geometry.translate(0, 0, -thickness / 2);
  geometry.computeVertexNormals();
  return geometry;
}

/** Lathe-turned solid from a (radius, height) profile; axis can be X, Y or Z. */
function latheGeo(THREE, profile, segments = 28, axis = "y") {
  const points = profile.map(([radius, height]) => new THREE.Vector2(Math.max(0.0005, radius), height));
  const geometry = new THREE.LatheGeometry(points, segments);
  if (axis === "x") geometry.rotateZ(-HALF_PI);
  else if (axis === "z") geometry.rotateX(HALF_PI);
  geometry.computeVertexNormals();
  return geometry;
}

/** Swept tube through the given (x, y, z) points. */
function tubeGeo(THREE, points, radius, options = {}) {
  const vectors = points.map((point) => new THREE.Vector3(point[0], point[1], point[2]));
  const curve = new THREE.CatmullRomCurve3(vectors, Boolean(options.closed), "catmullrom", 0.4);
  const segments = options.segments || 40;
  return new THREE.TubeGeometry(curve, segments, radius, options.radial || 8, Boolean(options.closed));
}

/** Egg-shaped cam lobe, extruded across its own thickness. */
function lobeGeo(THREE, baseRadius, lift, width) {
  const shape = new THREE.Shape();
  const steps = 44;
  for (let index = 0; index <= steps; index += 1) {
    const angle = (index / steps) * TAU;
    const radius = baseRadius + lift * Math.max(0, Math.cos(angle)) ** 3;
    const x = Math.cos(angle) * radius;
    const y = Math.sin(angle) * radius;
    if (index === 0) shape.moveTo(x, y);
    else shape.lineTo(x, y);
  }
  const geometry = new THREE.ExtrudeGeometry(shape, {
    depth: width,
    bevelEnabled: true,
    bevelSize: 0.003,
    bevelThickness: 0.003,
    bevelSegments: 1,
    curveSegments: 4,
    steps: 1,
  });
  geometry.translate(0, 0, -width / 2);
  geometry.computeVertexNormals();
  return geometry;
}

/** Toothed gear plate, extruded along +Z. */
function gearGeo(THREE, radius, thickness, teeth = 18) {
  const shape = new THREE.Shape();
  const steps = teeth * 4;
  for (let index = 0; index <= steps; index += 1) {
    const angle = (index / steps) * TAU;
    const tooth = index % 4 < 2 ? 1 : 0.9;
    const x = Math.cos(angle) * radius * tooth;
    const y = Math.sin(angle) * radius * tooth;
    if (index === 0) shape.moveTo(x, y);
    else shape.lineTo(x, y);
  }
  const bore = new THREE.Path();
  bore.absarc(0, 0, radius * 0.28, 0, TAU, true);
  shape.holes.push(bore);
  const geometry = new THREE.ExtrudeGeometry(shape, {
    depth: thickness,
    bevelEnabled: true,
    bevelSize: 0.004,
    bevelThickness: 0.004,
    bevelSegments: 1,
    curveSegments: 8,
    steps: 1,
  });
  geometry.translate(0, 0, -thickness / 2);
  geometry.computeVertexNormals();
  return geometry;
}

/** H-beam connecting rod with a big-end and a small-end bore. */
function rodGeo(THREE, length, bigRadius, smallRadius, thickness) {
  const shape = new THREE.Shape();
  const shoulder = bigRadius * 1.45;
  shape.moveTo(-shoulder / 2, -bigRadius * 0.15);
  shape.lineTo(-smallRadius * 0.7, length);
  shape.lineTo(smallRadius * 0.7, length);
  shape.lineTo(shoulder / 2, -bigRadius * 0.15);
  shape.lineTo(shoulder * 0.3, -bigRadius);
  shape.lineTo(-shoulder * 0.3, -bigRadius);
  shape.closePath();
  const bigEnd = new THREE.Path();
  bigEnd.absarc(0, 0, bigRadius * 0.62, 0, TAU, true);
  shape.holes.push(bigEnd);
  const smallEnd = new THREE.Path();
  smallEnd.absarc(0, length, smallRadius * 0.62, 0, TAU, true);
  shape.holes.push(smallEnd);
  const geometry = new THREE.ExtrudeGeometry(shape, {
    depth: thickness,
    bevelEnabled: true,
    bevelSize: 0.004,
    bevelThickness: 0.004,
    bevelSegments: 1,
    curveSegments: 10,
    steps: 1,
  });
  geometry.translate(0, 0, -thickness / 2);
  geometry.computeVertexNormals();
  return geometry;
}

/** Flat multi-layer gasket plate with cylinder cut-outs, lying in XZ. */
function gasketGeo(THREE, width, depth, thickness, holes) {
  const shape = roundedShape(THREE, width, depth, 0.03);
  holes.forEach(([x, z, radius]) => {
    const hole = new THREE.Path();
    hole.absarc(x, z, radius, 0, TAU, true);
    shape.holes.push(hole);
  });
  const geometry = new THREE.ExtrudeGeometry(shape, {
    depth: thickness,
    bevelEnabled: true,
    bevelSize: 0.0015,
    bevelThickness: 0.0015,
    bevelSegments: 1,
    curveSegments: 12,
    steps: 1,
  });
  geometry.rotateX(-HALF_PI);
  geometry.computeVertexNormals();
  return geometry;
}

/* -------------------------------------------------------------- metadata ---- */

function materialBank(THREE) {
  if (!sharedBank) {
    sharedBank = createPBRMaterials(THREE);
  }
  return {
    library: sharedBank,
    get(role) {
      const key = sharedBank[role] ? role : ROLE_ALIASES[role] || "cast_aluminum";
      return sharedBank[key] || sharedBank.cast_aluminum;
    },
  };
}

function cloneMaterial(THREE, mats, spec) {
  const base = mats.get(spec.mat || "cast_aluminum");
  const material = base.clone();
  if (spec.color !== undefined && material.color) material.color.setHex(spec.color);
  material.userData = material.userData || {};
  material.userData.base = material.color ? material.color.clone() : new THREE.Color(0xcccccc);
  material.userData.materialRole = base.name || spec.mat || "cast_aluminum";
  return material;
}

/** Writes the explode vector, shell flags and lab metadata onto one mesh. */
function decorate(THREE, mesh, spec, defaults) {
  mesh.name = spec.name;
  mesh.userData.selectable = spec.selectable !== false;
  mesh.userData.home = mesh.position.clone();
  mesh.userData.baseRot = mesh.rotation.clone();
  mesh.userData.shell = Boolean(spec.shell !== undefined ? spec.shell : defaults.shell);
  mesh.userData.internal = Boolean(spec.internal !== undefined ? spec.internal : defaults.internal);
  mesh.userData.spin = spec.spin || null;
  mesh.userData.role = spec.role || null;
  mesh.userData.torqueIndex = spec.torque === undefined ? null : spec.torque;
  mesh.userData.groups = spec.groups || defaults.groups || [];
  mesh.userData.partId = spec.partId || spec.name;
  mesh.userData.label = titleCase(spec.label || spec.name);
  mesh.userData.system = spec.system || defaults.system || subsystemFor(spec.name);
  mesh.userData.materialRole = mesh.material.userData.materialRole;
  mesh.userData.defaultManualQuery = spec.manual || spec.name.replace(/_+/g, " ");

  const direction = spec.explodeDir || defaults.explodeDir;
  const distance = spec.explodeDist !== undefined ? spec.explodeDist : defaults.explodeDist || 0;
  if (Array.isArray(direction)) {
    const vector = new THREE.Vector3(direction[0], direction[1], direction[2]);
    if (vector.lengthSq() < 1e-9) vector.set(0, 0, 0);
    else vector.normalize();
    mesh.userData.explode = vector.multiplyScalar(distance);
    mesh.userData.explodeExplicit = true;
  } else if (Array.isArray(spec.explode)) {
    mesh.userData.explode = new THREE.Vector3(spec.explode[0], spec.explode[1], spec.explode[2]);
    mesh.userData.explodeExplicit = true;
  } else {
    mesh.userData.explodeExplicit = false;
  }
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

/** Adds one beveled/lathed part to a group. */
function part(THREE, mats, parent, spec, defaults = {}) {
  const mesh = new THREE.Mesh(spec.geometry, cloneMaterial(THREE, mats, spec));
  const position = spec.pos || [0, 0, 0];
  mesh.position.set(position[0], position[1], position[2]);
  if (spec.rot) mesh.rotation.set(spec.rot[0], spec.rot[1], spec.rot[2]);
  if (spec.scale) mesh.scale.set(spec.scale[0], spec.scale[1], spec.scale[2]);
  decorate(THREE, mesh, spec, defaults);
  parent.add(mesh);
  return mesh;
}

/** One InstancedMesh for a repeated detail such as webbing ribs or bolts. */
function instances(THREE, mats, parent, spec, defaults = {}) {
  const material = cloneMaterial(THREE, mats, spec);
  const mesh = new THREE.InstancedMesh(spec.geometry, material, spec.placements.length);
  const matrix = new THREE.Matrix4();
  const position = new THREE.Vector3();
  const quaternion = new THREE.Quaternion();
  const euler = new THREE.Euler();
  const scale = new THREE.Vector3();
  spec.placements.forEach((entry, index) => {
    const at = entry.pos || [0, 0, 0];
    const rotation = entry.rot || [0, 0, 0];
    const uniform = entry.scale === undefined ? 1 : entry.scale;
    position.set(at[0], at[1], at[2]);
    euler.set(rotation[0], rotation[1], rotation[2]);
    quaternion.setFromEuler(euler);
    if (Array.isArray(uniform)) scale.set(uniform[0], uniform[1], uniform[2]);
    else scale.set(uniform, uniform, uniform);
    matrix.compose(position, quaternion, scale);
    mesh.setMatrixAt(index, matrix);
  });
  mesh.instanceMatrix.needsUpdate = true;
  decorate(THREE, mesh, spec, defaults);
  parent.add(mesh);
  return mesh;
}

function group(THREE, parent, name) {
  const node = new THREE.Group();
  node.name = name;
  node.userData.partId = name;
  node.userData.label = titleCase(name);
  node.userData.system = subsystemFor(name);
  parent.add(node);
  return node;
}

/* ------------------------------------------------------------ inline four ---- */

function buildEngine(THREE) {
  const root = new THREE.Group();
  root.name = "inline4_engine";
  const mats = materialBank(THREE);

  /* --- block: skirt, deck, webbing, freeze plugs, bores, bellhousing --- */
  const blockGroup = group(THREE, root, "engine_block");
  const blockDefaults = { explodeDir: [0, 0, 0], explodeDist: 0, system: "engine" };
  const block = (spec) => part(THREE, mats, blockGroup, spec, blockDefaults);

  block({ name: "engine_block", geometry: plateGeo(THREE, 1.72, 0.5, 0.56, 0.03, 3), pos: [0, -0.02, 0], mat: "cast_aluminum", shell: true, role: "coolant", manual: "engine block" });
  block({ name: "engine_block_deck", geometry: plateGeo(THREE, 1.66, 0.055, 0.5, 0.012), pos: [0, 0.245, 0], mat: "machined_steel", manual: "deck flatness" });
  instances(THREE, mats, blockGroup, {
    name: "engine_block_ribs",
    geometry: plateGeo(THREE, 0.05, 0.3, 0.03, 0.008),
    mat: "cast_aluminum",
    placements: [0, 1, 2, 3, 4].flatMap((index) => {
      const x = -0.62 + index * 0.31;
      return [
        { pos: [x, -0.06, 0.281], rot: [0, 0, 0] },
        { pos: [x, -0.06, -0.281], rot: [0, Math.PI, 0] },
      ];
    }),
  }, blockDefaults);
  [0, 1, 2].forEach((index) => {
    block({
      name: `engine_block_freeze_plug_${index + 1}`,
      geometry: latheGeo(THREE, [[0, 0], [0.05, 0], [0.052, 0.012], [0.044, 0.02], [0, 0.02]], 20, "z"),
      pos: [-0.5 + index * 0.5, -0.08, 0.283],
      mat: "brass_sensor",
      manual: "freeze plug",
    });
  });
  BORE_X.forEach((x, index) => {
    block({
      name: `engine_block_bore_${index + 1}`,
      geometry: latheGeo(THREE, [[0, 0], [0.083, 0], [0.083, 0.14], [0.075, 0.15], [0, 0.15]], 24),
      pos: [x, 0.09, 0],
      mat: "cast_iron",
      internal: true,
      selectable: false,
      manual: "cylinder bore",
    });
  });
  block({
    name: "bellhousing_flange",
    geometry: latheGeo(THREE, [[0.06, -0.03], [0.3, -0.03], [0.3, 0.03], [0.06, 0.03]], 28, "x"),
    pos: [-0.92, -0.02, 0],
    mat: "cast_aluminum",
    manual: "bellhousing",
  });
  block({
    name: "starter_boss",
    geometry: plateGeo(THREE, 0.16, 0.14, 0.3, 0.02),
    pos: [-0.78, -0.2, 0.2],
    mat: "cast_aluminum",
    manual: "starter motor",
  });
  [0, 1].forEach((index) => {
    block({
      name: `engine_mount_${index + 1}`,
      geometry: plateGeo(THREE, 0.18, 0.12, 0.34, 0.02),
      pos: [-0.56 + index * 1.12, -0.3, 0],
      mat: "cast_iron",
      manual: "engine mount",
    });
  });

  /* --- oil pan: stamped sump, ribs, flange gasket, drain plug --- */
  const panGroup = group(THREE, root, "oil_pan");
  const panDefaults = { explodeDir: [0, -1, 0], explodeDist: 0.62, system: "engine" };
  const pan = (spec) => part(THREE, mats, panGroup, spec, panDefaults);
  pan({ name: "oil_pan", geometry: plateGeo(THREE, 1.5, 0.18, 0.46, 0.025, 3), pos: [0, -0.4, 0], mat: "cast_aluminum", shell: true, manual: "oil pan" });
  pan({ name: "oil_pan_sump", geometry: latheGeo(THREE, [[0, -0.09], [0.34, -0.09], [0.37, -0.02], [0.37, 0.05], [0, 0.05]], 20, "z"), pos: [0.1, -0.5, 0], mat: "cast_aluminum", manual: "oil sump capacity" });
  instances(THREE, mats, panGroup, {
    name: "oil_pan_ribs",
    geometry: plateGeo(THREE, 0.04, 0.14, 0.02, 0.006),
    mat: "cast_aluminum",
    placements: [0, 1, 2, 3, 4, 5].map((index) => ({ pos: [-0.55 + index * 0.22, -0.47, 0.235] })),
  }, panDefaults);
  pan({ name: "oil_pan_flange", geometry: plateGeo(THREE, 1.54, 0.03, 0.5, 0.008), pos: [0, -0.31, 0], mat: "gasket", manual: "oil pan gasket" });
  pan({ name: "oil_pan_drain_plug", geometry: latheGeo(THREE, [[0, -0.02], [0.024, -0.02], [0.024, 0.02], [0.012, 0.026], [0, 0.026]], 6), pos: [0.55, -0.6, 0], mat: "brass_sensor", manual: "drain plug torque" });

  /* --- crankshaft, counterweights and main bearings --- */
  const crankGroup = group(THREE, root, "crankshaft_assembly");
  const crankDefaults = { explodeDir: [0, -0.5, 0], explodeDist: 0.3, system: "engine" };
  const crank = (spec) => part(THREE, mats, crankGroup, spec, crankDefaults);
  crank({
    name: "crankshaft",
    geometry: latheGeo(THREE, [[0, -0.78], [0.028, -0.78], [0.045, -0.74], [0.045, 0.74], [0.028, 0.78], [0, 0.78]], 24, "x"),
    pos: [0, -0.16, 0],
    mat: "machined_steel",
    internal: true,
    spin: "crank",
    manual: "crankshaft journal",
  });
  BORE_X.forEach((x, index) => {
    crank({
      name: `crankshaft_counterweight_${index + 1}`,
      geometry: plateGeo(THREE, 0.11, 0.17, 0.11, 0.02),
      pos: [x - 0.16, -0.23, 0.03],
      rot: [0, index * 0.4, 0],
      mat: "cast_iron",
      internal: true,
      manual: "counterweight",
    });
    crank({
      name: `crankshaft_throw_${index + 1}`,
      geometry: tubeGeo(THREE, [[x - 0.06, -0.16, 0], [x, 0.02, 0.06], [x + 0.06, -0.16, 0]], 0.024, { radial: 8, segments: 18 }),
      pos: [0, 0, 0],
      mat: "machined_steel",
      internal: true,
      manual: "crank throw",
    });
  });
  [0, 1, 2, 3, 4].forEach((index) => {
    crank({
      name: `main_bearing_${index + 1}`,
      geometry: latheGeo(THREE, [[0.032, -0.012], [0.062, -0.012], [0.062, 0.012], [0.032, 0.012]], 18, "x"),
      pos: [-0.62 + index * 0.31, -0.16, 0],
      mat: "cast_iron",
      internal: true,
      manual: "main bearing clearance",
    });
  });

  /* --- pistons, rings, wrist pins, H-beam rods --- */
  const pistonGroup = group(THREE, root, "pistons_rods");
  const piston = (spec, index) =>
    part(THREE, mats, pistonGroup, spec, {
      explodeDir: [0, 0.45 + index * 0.03, 0],
      explodeDist: 0.32,
      system: "engine",
    });
  BORE_X.forEach((x, index) => {
    const n = index + 1;
    const misfire = n === 3 ? "misfire" : null;
    piston({
      name: `piston_${n}`,
      geometry: latheGeo(THREE, [[0, 0], [0.066, 0], [0.078, 0.012], [0.078, 0.088], [0.072, 0.108], [0.052, 0.115], [0, 0.115]], 24),
      pos: [x, 0.01, 0],
      mat: "cast_aluminum",
      internal: true,
      role: misfire,
      manual: "piston to bore clearance",
    }, index);
    piston({
      name: `piston_ring_${n}`,
      geometry: latheGeo(THREE, [[0.074, 0], [0.079, 0], [0.079, 0.008], [0.074, 0.008]], 24),
      pos: [x, 0.092, 0],
      mat: "machined_steel",
      internal: true,
      role: misfire,
      manual: "piston ring end gap",
    }, index);
    piston({
      name: `wrist_pin_${n}`,
      geometry: latheGeo(THREE, [[0, -0.04], [0.017, -0.04], [0.017, 0.04], [0, 0.04]], 14, "z"),
      pos: [x, 0.055, 0],
      mat: "machined_steel",
      internal: true,
      manual: "wrist pin",
    }, index);
    piston({
      name: `rod_${n}`,
      geometry: rodGeo(THREE, 0.2, 0.052, 0.026, 0.05),
      pos: [x, -0.14, 0],
      rot: [0, 0, 0],
      mat: "machined_steel",
      internal: true,
      role: misfire,
      manual: "connecting rod torque",
    }, index);
  });

  /* --- head gasket: multi-layer steel with bores and coolant passages --- */
  part(THREE, mats, root, {
    name: "head_gasket",
    geometry: gasketGeo(THREE, 1.56, 0.48, 0.016, [
      ...BORE_X.map((x) => [x, 0, 0.082]),
      [-0.32, 0.17, 0.018],
      [0.32, 0.17, 0.018],
      [-0.32, -0.17, 0.018],
      [0.32, -0.17, 0.018],
    ]),
    pos: [0, 0.29, 0],
    mat: "gasket",
    explodeDir: [0, 0.65, 0],
    explodeDist: 0.5,
    system: "engine",
    manual: "head gasket",
  });

  /* --- cylinder head: casting, port runners, plug wells, cam journals --- */
  const headGroup = group(THREE, root, "cylinder_head");
  const headDefaults = { explodeDir: [0, 1, 0], explodeDist: 1.0, system: "engine" };
  const head = (spec) => part(THREE, mats, headGroup, spec, headDefaults);
  head({ name: "cylinder_head", geometry: plateGeo(THREE, 1.58, 0.26, 0.5, 0.025, 3), pos: [0, 0.44, 0], mat: "cast_aluminum", shell: true, role: "coolant", manual: "cylinder head" });
  BORE_X.forEach((x, index) => {
    head({
      name: `cylinder_head_intake_runner_${index + 1}`,
      geometry: tubeGeo(THREE, [[x, 0.45, 0.2], [x, 0.42, 0.3], [x, 0.37, 0.38]], 0.033),
      pos: [0, 0, 0],
      mat: "cast_aluminum",
      manual: "intake port",
    });
    head({
      name: `cylinder_head_exhaust_runner_${index + 1}`,
      geometry: tubeGeo(THREE, [[x, 0.43, -0.2], [x, 0.33, -0.3], [x, 0.22, -0.38]], 0.031),
      pos: [0, 0, 0],
      mat: "cast_iron",
      role: "exhaust",
      manual: "exhaust port",
    });
    head({
      name: `spark_plug_well_${index + 1}`,
      geometry: latheGeo(THREE, [[0.022, 0], [0.022, 0.12]], 14),
      pos: [x, 0.47, 0.04],
      mat: "machined_steel",
      internal: true,
      selectable: false,
      manual: "spark plug well",
    });
  });
  [-0.6, -0.25, 0.05, 0.4, 0.7].forEach((x, index) => {
    head({
      name: `cam_journal_${index + 1}`,
      geometry: latheGeo(THREE, [[0.032, -0.06], [0.048, -0.06], [0.048, 0.06], [0.032, 0.06]], 18, "x"),
      pos: [x, 0.55, 0],
      mat: "machined_steel",
      internal: true,
      manual: "cam journal clearance",
    });
  });
  head({ name: "thermostat", geometry: latheGeo(THREE, [[0, 0], [0.06, 0], [0.062, 0.03], [0.045, 0.05], [0, 0.05]], 20), pos: [0.55, 0.5, -0.18], mat: "brass_sensor", role: "coolant", groups: ["cooling"], manual: "thermostat opening" });
  head({ name: "coolant_temp_sensor", geometry: latheGeo(THREE, [[0, 0], [0.018, 0], [0.018, 0.06], [0.01, 0.07], [0, 0.07]], 14, "z"), pos: [0.35, 0.4, -0.26], rot: [0.8, 0, 0], mat: "brass_sensor", role: "coolant", groups: ["cooling"], manual: "coolant temperature sensor" });

  /* --- dual camshafts with extruded lobes and toothed gears --- */
  const camGroup = group(THREE, root, "camshafts");
  const camDefaults = { explodeDir: [0, 1, 0], explodeDist: 1.35, system: "engine" };
  const cam = (spec) => part(THREE, mats, camGroup, spec, camDefaults);
  [
    ["camshaft_intake", 0.12],
    ["camshaft_exhaust", -0.12],
  ].forEach(([name, z]) => {
    cam({
      name,
      geometry: latheGeo(THREE, [[0, -0.68], [0.021, -0.68], [0.029, -0.64], [0.029, 0.6], [0.021, 0.64], [0, 0.68]], 20, "x"),
      pos: [0, 0.55, z],
      mat: "machined_steel",
      internal: true,
      spin: "cam",
      manual: "camshaft end play",
    });
    [0, 1, 2, 3].forEach((index) => {
      cam({
        name: `${name}_lobe_${index + 1}`,
        geometry: lobeGeo(THREE, 0.026, 0.022, 0.026),
        pos: [BORE_X[index], 0.55, z],
        rot: [0, HALF_PI, 0],
        mat: "machined_steel",
        internal: true,
        spin: "cam",
        manual: "cam lobe lift",
      });
    });
  });
  [
    ["cam_gear_intake", 0.12],
    ["cam_gear_exhaust", -0.12],
  ].forEach(([name, z]) => {
    cam({
      name,
      geometry: gearGeo(THREE, 0.085, 0.03, 20),
      pos: [0.78, 0.55, z],
      rot: [0, HALF_PI, 0],
      mat: "machined_steel",
      spin: "cam",
      groups: ["timing"],
      manual: "cam gear timing marks",
    });
    cam({
      name: `${name}_hub`,
      geometry: latheGeo(THREE, [[0, -0.02], [0.032, -0.02], [0.032, 0.02], [0, 0.02]], 16, "x"),
      pos: [0.78, 0.55, z],
      mat: "machined_steel",
      spin: "cam",
      selectable: false,
      manual: "cam gear bolt",
    });
  });

  /* --- valve cover, coils, plugs, wiring and head bolts --- */
  const coverGroup = group(THREE, root, "valve_cover");
  const coverDefaults = { explodeDir: [0, 1, 0], explodeDist: 1.85, system: "engine" };
  const cover = (spec) => part(THREE, mats, coverGroup, spec, coverDefaults);
  cover({ name: "valve_cover", geometry: plateGeo(THREE, 1.42, 0.14, 0.4, 0.02, 3), pos: [0, 0.68, 0], mat: "painted_metal", color: 0x2b3038, shell: true, manual: "valve cover gasket" });
  cover({ name: "valve_cover_baffle", geometry: plateGeo(THREE, 1.3, 0.02, 0.3, 0.006), pos: [0, 0.61, 0], mat: "gasket", selectable: false, manual: "baffle" });
  cover({ name: "valve_cover_filler_cap", geometry: latheGeo(THREE, [[0, 0], [0.05, 0], [0.055, 0.02], [0.04, 0.03], [0, 0.03]], 20), pos: [0.6, 0.75, 0.06], mat: "brass_sensor", manual: "oil filler cap" });
  cover({ name: "coil_pack", geometry: plateGeo(THREE, 0.55, 0.08, 0.16, 0.015), pos: [-0.35, 0.79, 0.02], mat: "painted_metal", color: 0x1d2229, groups: ["ignition"], manual: "ignition coil" });
  BORE_X.forEach((x, index) => {
    cover({
      name: `coil_tower_${index + 1}`,
      geometry: latheGeo(THREE, [[0, 0], [0.032, 0], [0.032, 0.06], [0.022, 0.07], [0, 0.07]], 14),
      pos: [-0.53 + index * 0.22, 0.82, 0.02],
      mat: "rubber",
      groups: ["ignition"],
      selectable: false,
      manual: "coil tower",
    });
    cover({
      name: `spark_plug_${index + 1}`,
      geometry: latheGeo(THREE, [[0, 0], [0.011, 0], [0.011, 0.055], [0.018, 0.062], [0.018, 0.085], [0, 0.085]], 12),
      pos: [x, 0.54, 0.02],
      mat: "cast_aluminum",
      role: index === 2 ? "misfire" : null,
      groups: ["ignition"],
      manual: "spark plug gap",
    });
    cover({
      name: `ignition_wire_${index + 1}`,
      geometry: tubeGeo(THREE, [[-0.53 + index * 0.22, 0.86, 0.02], [-0.4 + index * 0.18, 0.8, 0.08], [x, 0.72, 0.04], [x, 0.63, 0.02]], 0.009, { radial: 6, segments: 24 }),
      pos: [0, 0, 0],
      mat: "rubber",
      groups: ["ignition"],
      selectable: false,
      manual: "plug wire routing",
    });
  });
  cover({ name: "distributor", geometry: latheGeo(THREE, [[0, 0], [0.055, 0], [0.055, 0.05], [0.04, 0.1], [0, 0.1]], 18), pos: [0.72, 0.62, 0.02], mat: "painted_metal", groups: ["ignition"], manual: "distributor cap" });
  const boltX = [0.02, -0.22, 0.26, -0.46, 0.56];
  boltX.forEach((x, index) => {
    [0.16, -0.16].forEach((z, side) => {
      const n = index * 2 + side + 1;
      cover({
        name: `head_bolt_${n}`,
        geometry: latheGeo(THREE, [[0, 0], [0.026, 0], [0.028, 0.012], [0.028, 0.038], [0.018, 0.048], [0, 0.048]], 6),
        pos: [x, 0.73, z],
        mat: "machined_steel",
        torque: n,
        manual: "head bolt torque sequence",
      });
    });
  });

  /* --- intake side: log plenum, runners, throttle, MAF, rail, injectors --- */
  const intakeGroup = group(THREE, root, "intake_manifold");
  const intakeDefaults = { explodeDir: [-1.2, 0.25, 0], explodeDist: 1.0, system: "intake" };
  const intake = (spec) => part(THREE, mats, intakeGroup, spec, intakeDefaults);
  intake({ name: "intake_manifold", geometry: latheGeo(THREE, [[0, -0.45], [0.07, -0.45], [0.1, -0.4], [0.1, 0.4], [0.07, 0.45], [0, 0.45]], 24, "x"), pos: [0, 0.36, 0.42], mat: "cast_aluminum", shell: true, manual: "intake manifold" });
  BORE_X.forEach((x, index) => {
    intake({
      name: `intake_manifold_runner_${index + 1}`,
      geometry: tubeGeo(THREE, [[x, 0.36, 0.38], [x, 0.4, 0.3], [x, 0.43, 0.24]], 0.036),
      pos: [0, 0, 0],
      mat: "cast_aluminum",
      manual: "intake runner",
    });
    intake({
      name: `injector_${index + 1}`,
      geometry: latheGeo(THREE, [[0, -0.055], [0.016, -0.045], [0.016, 0.03], [0.024, 0.045], [0.024, 0.06], [0, 0.06]], 14),
      pos: [x, 0.42, 0.31],
      mat: "brass_sensor",
      role: index === 2 ? "misfire" : null,
      groups: ["fuel_injectors"],
      manual: "injector resistance",
    });
  });
  intake({ name: "fuel_rail", geometry: latheGeo(THREE, [[0, -0.51], [0.028, -0.51], [0.032, -0.47], [0.032, 0.47], [0.028, 0.51], [0, 0.51]], 18, "x"), pos: [0, 0.5, 0.33], mat: "machined_steel", groups: ["fuel_injectors"], manual: "fuel rail pressure" });
  intake({ name: "throttle_body", geometry: latheGeo(THREE, [[0.05, 0], [0.085, 0], [0.09, 0.02], [0.09, 0.08], [0.085, 0.1], [0.05, 0.1]], 22, "z"), pos: [0.15, 0.42, 0.68], mat: "cast_aluminum", manual: "throttle body" });
  intake({ name: "throttle_butterfly", geometry: latheGeo(THREE, [[0, 0], [0.072, 0], [0.072, 0.006], [0, 0.006]], 22, "z"), pos: [0.15, 0.42, 0.72], mat: "machined_steel", selectable: false, manual: "butterfly angle" });
  intake({ name: "iacv", geometry: plateGeo(THREE, 0.08, 0.08, 0.1, 0.012), pos: [0.32, 0.48, 0.7], mat: "painted_metal", manual: "idle air control valve" });
  intake({ name: "maf_sensor", geometry: latheGeo(THREE, [[0.052, -0.07], [0.075, -0.07], [0.075, 0.07], [0.052, 0.07]], 22, "z"), pos: [0.15, 0.42, 0.94], mat: "cast_aluminum", manual: "mass air flow sensor" });
  intake({ name: "maf_sensor_element", geometry: plateGeo(THREE, 0.03, 0.012, 0.05, 0.004), pos: [0.15, 0.46, 0.94], mat: "brass_sensor", selectable: false, manual: "MAF element" });
  intake({ name: "vacuum_lines", geometry: tubeGeo(THREE, [[-0.32, 0.32, 0.42], [-0.36, 0.44, 0.54], [-0.3, 0.56, 0.6], [-0.12, 0.62, 0.52]], 0.012, { radial: 6, segments: 30 }), pos: [0, 0, 0], mat: "rubber", manual: "vacuum line routing" });

  /* --- exhaust side: header runners, collector flange, O2 bungs --- */
  const exhaustGroup = group(THREE, root, "exhaust_header");
  const exhaustDefaults = { explodeDir: [1.2, 0.1, 0], explodeDist: 1.0, system: "exhaust" };
  const exhaust = (spec) => part(THREE, mats, exhaustGroup, spec, exhaustDefaults);
  exhaust({ name: "exhaust_manifold", geometry: latheGeo(THREE, [[0, -0.3], [0.055, -0.3], [0.075, -0.24], [0.075, 0.26], [0.055, 0.3], [0, 0.3]], 22, "x"), pos: [0.05, 0.16, -0.46], mat: "cast_iron", role: "exhaust", manual: "exhaust manifold" });
  BORE_X.forEach((x, index) => {
    exhaust({
      name: `exhaust_manifold_runner_${index + 1}`,
      geometry: tubeGeo(THREE, [[x, 0.24, -0.38], [x, 0.2, -0.46], [x * 0.7, 0.17, -0.5]], 0.032),
      pos: [0, 0, 0],
      mat: "cast_iron",
      role: "exhaust",
      manual: "header runner",
    });
  });
  exhaust({ name: "exhaust_flange", geometry: plateGeo(THREE, 0.5, 0.12, 0.03, 0.008), pos: [0.05, 0.16, -0.7], mat: "cast_iron", role: "exhaust", manual: "collector flange" });
  exhaust({ name: "exhaust_heat_shield", geometry: plateGeo(THREE, 1.1, 0.06, 0.22, 0.012), pos: [0.05, 0.3, -0.36], mat: "machined_steel", manual: "heat shield" });
  exhaust({ name: "o2_b1s1", geometry: latheGeo(THREE, [[0, 0], [0.022, 0], [0.022, 0.1], [0.014, 0.115], [0, 0.115]], 14, "z"), pos: [-0.35, 0.2, -0.56], mat: "brass_sensor", role: "o2", manual: "upstream O2 sensor" });
  exhaust({ name: "o2_b1s2", geometry: latheGeo(THREE, [[0, 0], [0.022, 0], [0.022, 0.1], [0.014, 0.115], [0, 0.115]], 14, "z"), pos: [0.45, 0.1, -0.62], mat: "brass_sensor", role: "o2", manual: "downstream O2 sensor" });

  /* --- timing and accessory drive: pulleys, belts, alternator, filter --- */
  const driveGroup = group(THREE, root, "timing_and_accessories");
  const driveDefaults = { explodeDir: [0, 0, 1.1], explodeDist: 0.9, system: "engine" };
  const drive = (spec) => part(THREE, mats, driveGroup, spec, driveDefaults);
  drive({ name: "timing_belt", geometry: tubeGeo(THREE, [[0.62, 0.16], [0.62, -0.16], [0.08, -0.2], [0, 0.05], [0.2, 0.16]].map(([y, z]) => [0.92, y, z]), 0.012, { closed: true, segments: 60, radial: 8 }), pos: [0, 0, 0], mat: "rubber", spin: "belt", groups: ["timing"], manual: "timing belt replacement" });
  drive({ name: "timing_tensioner", geometry: latheGeo(THREE, [[0, -0.025], [0.045, -0.025], [0.045, 0.025], [0, 0.025]], 18, "x"), pos: [0.98, 0.05, 0.16], mat: "machined_steel", spin: "pulley", groups: ["timing"], manual: "tensioner torque" });
  drive({ name: "water_pump", geometry: latheGeo(THREE, [[0, -0.05], [0.075, -0.04], [0.095, 0], [0.075, 0.05], [0, 0.06]], 22, "x"), pos: [-1.02, 0.05, 0.02], mat: "cast_aluminum", role: "coolant", groups: ["cooling"], manual: "water pump" });
  drive({ name: "water_pump_pulley", geometry: gearGeo(THREE, 0.1, 0.03, 16), pos: [-1.08, 0.05, 0.02], rot: [0, HALF_PI, 0], mat: "machined_steel", spin: "pulley", groups: ["cooling"], selectable: false, manual: "pulley" });
  drive({ name: "alternator", geometry: latheGeo(THREE, [[0, -0.09], [0.085, -0.09], [0.11, -0.05], [0.11, 0.05], [0.085, 0.09], [0, 0.09]], 24, "x"), pos: [-0.95, 0.28, 0.28], mat: "cast_aluminum", spin: "pulley", groups: ["charging"], manual: "alternator output" });
  drive({ name: "alternator_stator", geometry: gearGeo(THREE, 0.075, 0.04, 12), pos: [-1.03, 0.28, 0.28], rot: [0, HALF_PI, 0], mat: "brass_sensor", spin: "pulley", groups: ["charging"], selectable: false, manual: "alternator stator" });
  drive({ name: "accessory_belt", geometry: tubeGeo(THREE, [[-0.3, 0.02], [-0.16, 0.16], [0.25, 0.3], [0.42, 0.2], [0.2, -0.12], [-0.1, -0.16]].map(([y, z]) => [-1.05, y, z]), 0.011, { closed: true, segments: 60, radial: 8 }), pos: [0, 0, 0], mat: "rubber", spin: "belt", manual: "serpentine belt routing" });
  drive({ name: "crankshaft_pulley", geometry: gearGeo(THREE, 0.12, 0.035, 20), pos: [-0.86, -0.16, 0.02], rot: [0, HALF_PI, 0], mat: "machined_steel", spin: "pulley", manual: "crank pulley bolt" });
  drive({ name: "oil_filter", geometry: latheGeo(THREE, [[0, -0.08], [0.055, -0.075], [0.06, -0.05], [0.06, 0.05], [0.045, 0.065], [0, 0.065]], 20), pos: [0.2, -0.38, 0.3], mat: "painted_metal", color: 0x1f2a30, manual: "oil filter" });

  return root;
}

/* ------------------------------------------------------------------ brake ---- */

function buildBrake(THREE) {
  const root = new THREE.Group();
  root.name = "brake_suspension";
  const mats = materialBank(THREE);

  const add = (spec) => part(THREE, mats, root, spec, { system: "brake" });

  add({ name: "rotor", geometry: latheGeo(THREE, [[0.06, -0.025], [0.33, -0.025], [0.33, 0.025], [0.06, 0.025]], 40, "z"), pos: [0, 0.2, 0], rot: [HALF_PI, 0, 0], mat: "machined_steel", spin: "pulley", explodeDir: [0, 0, 1], explodeDist: 0.15, manual: "rotor thickness" });
  add({ name: "wheel_hub", geometry: latheGeo(THREE, [[0, 0], [0.1, 0], [0.115, 0.04], [0.115, 0.08], [0.06, 0.1], [0, 0.1]], 24, "z"), pos: [0, 0.2, 0.02], rot: [HALF_PI, 0, 0], mat: "machined_steel", explodeDir: [0, 0, 1], explodeDist: 0.45, manual: "wheel hub" });
  add({ name: "knuckle", geometry: plateGeo(THREE, 0.16, 0.42, 0.12, 0.02, 3), pos: [0, 0.18, -0.02], mat: "cast_iron", explodeDir: [0, 0, -1], explodeDist: 0.15, manual: "steering knuckle" });
  add({ name: "caliper", geometry: plateGeo(THREE, 0.18, 0.28, 0.12, 0.025, 3), pos: [0.22, 0.28, 0], mat: "painted_metal", color: 0xc4552a, explodeDir: [1, 0.3, 0], explodeDist: 0.55, manual: "caliper bolt torque" });
  add({ name: "brake_pad_inner", geometry: plateGeo(THREE, 0.12, 0.18, 0.02, 0.005), pos: [0.12, 0.28, -0.04], mat: "gasket", explodeDir: [0.6, 0.3, -0.6], explodeDist: 0.28, manual: "brake pad inspection" });
  add({ name: "brake_pad_outer", geometry: plateGeo(THREE, 0.12, 0.18, 0.02, 0.005), pos: [0.12, 0.28, 0.04], mat: "gasket", explodeDir: [0.6, 0.3, 0.6], explodeDist: 0.28, manual: "brake pad inspection" });
  add({ name: "strut", geometry: latheGeo(THREE, [[0, -0.35], [0.038, -0.35], [0.045, -0.3], [0.045, 0.3], [0.02, 0.35], [0, 0.35]], 18), pos: [0.02, 0.85, -0.02], mat: "machined_steel", explodeDir: [0, 1, 0], explodeDist: 0.7, manual: "strut replacement" });
  add({ name: "spring", geometry: new THREE.TorusGeometry(0.09, 0.015, 10, 26), pos: [0.02, 0.78, -0.02], rot: [HALF_PI, 0, 0], mat: "painted_metal", color: 0xc4552a, explodeDir: [0, 1, 0], explodeDist: 0.85, manual: "coil spring" });
  add({ name: "lower_control_arm", geometry: plateGeo(THREE, 0.55, 0.07, 0.09, 0.02), pos: [-0.22, -0.08, -0.02], rot: [0, 0.3, 0.15], mat: "cast_iron", explodeDir: [0, -1, 0], explodeDist: 0.45, manual: "control arm bushing" });
  add({ name: "ball_joint", geometry: new THREE.SphereGeometry(0.045, 18, 12), pos: [0.02, -0.02, 0], mat: "brass_sensor", explodeDir: [0.2, -1, 0], explodeDist: 0.25, manual: "ball joint play" });
  add({ name: "tie_rod_end", geometry: latheGeo(THREE, [[0, -0.14], [0.02, -0.12], [0.02, 0.12], [0, 0.14]], 12, "x"), pos: [0.28, 0.05, 0.12], mat: "machined_steel", explodeDir: [1, 0.1, 0.5], explodeDist: 0.55, manual: "tie rod end" });
  add({ name: "cv_axle", geometry: latheGeo(THREE, [[0, -0.35], [0.028, -0.32], [0.032, 0.32], [0, 0.35]], 16, "x"), pos: [-0.4, 0.2, 0.02], mat: "machined_steel", spin: "crank", explodeDir: [-1, 0, 0], explodeDist: 0.7, manual: "CV axle boot" });
  [[0.08, 0.08], [-0.08, 0.08], [0.08, -0.08], [-0.08, -0.08]].forEach(([y, x], index) => {
    add({
      name: `hub_bolt_${index + 1}`,
      geometry: latheGeo(THREE, [[0, 0], [0.016, 0], [0.018, 0.008], [0.018, 0.03], [0, 0.03]], 6, "z"),
      pos: [x, 0.2 + y, 0.12],
      mat: "machined_steel",
      torque: index + 1,
      explodeDir: [0, 0, 1],
      explodeDist: 0.7,
      manual: "hub bolt torque",
    });
  });
  return root;
}

/* ------------------------------------------------------------ home system ---- */

function buildHome(THREE) {
  const root = new THREE.Group();
  root.name = "home_plumbing_hvac";
  const mats = materialBank(THREE);

  const add = (spec) => part(THREE, mats, root, spec, { system: "plumbing" });

  add({ name: "water_heater", geometry: latheGeo(THREE, [[0, -0.58], [0.3, -0.57], [0.34, -0.5], [0.34, 0.5], [0.3, 0.57], [0.1, 0.58], [0, 0.58]], 32), pos: [0, 0.55, 0], mat: "painted_metal", color: 0xd8d3c6, shell: true, explodeDir: [0, 0, 0], explodeDist: 0, manual: "water heater" });
  add({ name: "anode_rod", geometry: latheGeo(THREE, [[0, 0], [0.016, 0], [0.016, 0.62], [0, 0.62]], 10), pos: [0.08, 0.6, 0], mat: "brass_sensor", internal: true, explodeDir: [0.3, 1, 0], explodeDist: 1.15, manual: "anode rod" });
  add({ name: "tp_valve", geometry: latheGeo(THREE, [[0, -0.06], [0.035, -0.05], [0.035, 0.05], [0, 0.06]], 14, "x"), pos: [0.34, 0.95, 0.08], mat: "brass_sensor", explodeDir: [1, 0.3, 0.2], explodeDist: 0.55, manual: "T&P valve" });
  add({ name: "drain_valve", geometry: latheGeo(THREE, [[0, -0.05], [0.03, -0.05], [0.03, 0.05], [0, 0.05]], 14, "x"), pos: [0.28, 0.12, 0.12], rot: [0.4, 0, 0], mat: "brass_sensor", explodeDir: [0.8, -0.3, 0.3], explodeDist: 0.45, manual: "drain valve" });
  add({ name: "utility_sink", geometry: plateGeo(THREE, 0.7, 0.28, 0.42, 0.03, 3), pos: [1.05, 0.72, 0.1], mat: "cast_aluminum", color: 0xd8d3c6, explodeDir: [1, 0.1, 0.2], explodeDist: 0.85, manual: "utility sink" });
  add({ name: "macerator_pump", geometry: plateGeo(THREE, 0.28, 0.22, 0.22, 0.025), pos: [1.05, 0.28, 0.15], mat: "painted_metal", explodeDir: [0.8, -0.3, 0.25], explodeDist: 0.7, manual: "macerator pump" });
  add({ name: "check_valve", geometry: latheGeo(THREE, [[0, -0.07], [0.035, -0.07], [0.035, 0.07], [0, 0.07]], 14, "x"), pos: [0.62, 0.35, 0.18], mat: "brass_sensor", explodeDir: [0.5, -0.1, 0.7], explodeDist: 0.35, manual: "check valve" });
  add({ name: "supply_line", geometry: tubeGeo(THREE, [[0.2, 0.85, 0.2], [0.45, 0.8, 0.28], [0.7, 0.72, 0.26], [0.95, 0.78, 0.2]], 0.022, { radial: 8, segments: 32 }), pos: [0, 0, 0], mat: "brass_sensor", explodeDir: [0.3, 0.4, 0.9], explodeDist: 0.55, manual: "supply line" });
  add({ name: "vent_line", geometry: tubeGeo(THREE, [[-0.1, 1.1, -0.05], [-0.1, 1.35, -0.1], [-0.1, 1.55, -0.15]], 0.026, { radial: 8, segments: 26 }), pos: [0, 0, 0], mat: "machined_steel", explodeDir: [-0.3, 1, -0.4], explodeDist: 0.85, manual: "vent line" });
  return root;
}

/* ------------------------------------------------------------------ entry ---- */

export function buildAssembly(THREE, assemblyId) {
  if (assemblyId === "brake_suspension") return buildBrake(THREE);
  if (assemblyId === "home_plumbing_hvac") return buildHome(THREE);
  return buildEngine(THREE);
}

export const ASSEMBLY_IDS = ["inline4_engine", "brake_suspension", "home_plumbing_hvac"];
