/**
 * Telemetry and Interface Module (T.I.M.)
 * Procedural mechanical assemblies. Every mesh is named, selectable, and
 * carries an explode vector so the lab works with zero external downloads.
 */

const HALF_PI = Math.PI / 2;

function materials(THREE) {
  const M = THREE.MeshStandardMaterial;
  const make = (color, metal, rough, extra = {}) =>
    new M({ color, metalness: metal, roughness: rough, ...extra });
  return {
    iron: make(0x2a3038, 0.8, 0.4),
    alum: make(0xb7c0cb, 0.74, 0.32),
    cover: make(0x8d2432, 0.5, 0.38),
    plastic: make(0x171b20, 0.1, 0.62),
    rubber: make(0x101010, 0.04, 0.92),
    exhaust: make(0x7a4330, 0.64, 0.38, { emissive: 0x140804 }),
    copper: make(0xb87333, 0.88, 0.26),
    bolt: make(0xd7d2c8, 0.92, 0.22),
    sensor: make(0xc6a85a, 0.58, 0.34),
    water: make(0x3d6e90, 0.4, 0.28),
    porcelain: make(0xddd6cb, 0.05, 0.55),
    steel: make(0x8e969e, 0.82, 0.28),
    pad: make(0x3a2a22, 0.08, 0.84),
    paint: make(0xc4552a, 0.42, 0.4),
    brass: make(0xc6a15a, 0.8, 0.3),
  };
}

function addPart(THREE, root, mats, spec) {
  let geo;
  if (spec.geo === "box") geo = new THREE.BoxGeometry(spec.size[0], spec.size[1], spec.size[2]);
  else if (spec.geo === "cyl") {
    geo = new THREE.CylinderGeometry(spec.size[0], spec.size[1] ?? spec.size[0], spec.size[2], spec.size[3] ?? 24);
  } else if (spec.geo === "torus") geo = new THREE.TorusGeometry(spec.size[0], spec.size[1], 14, 32);
  else if (spec.geo === "sphere") geo = new THREE.SphereGeometry(spec.size[0], 20, 14);
  else throw new Error(`Unknown geometry ${spec.geo}`);
  const mesh = new THREE.Mesh(geo, mats[spec.mat].clone());
  mesh.name = spec.name;
  mesh.position.set(spec.pos[0], spec.pos[1], spec.pos[2]);
  if (spec.rot) mesh.rotation.set(spec.rot[0], spec.rot[1], spec.rot[2]);
  mesh.userData.selectable = true;
  mesh.userData.explode = new THREE.Vector3(...(spec.explode || [0, 0, 0]));
  // Explicit vectors win over the lab's centroid-derived ones, including an
  // explicit [0, 0, 0] for a part that must stay put.
  mesh.userData.explodeExplicit = Array.isArray(spec.explode);
  mesh.userData.home = mesh.position.clone();
  mesh.userData.shell = !!spec.shell;
  mesh.userData.internal = !!spec.internal;
  mesh.userData.spin = spec.spin || null;
  mesh.userData.role = spec.role || null;
  mesh.userData.torqueIndex = spec.torque || null;
  mesh.userData.groups = spec.groups || [];
  mesh.material.userData.base = mesh.material.color.clone();
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  root.add(mesh);
  return mesh;
}

function buildEngine(THREE) {
  const root = new THREE.Group();
  root.name = "inline4_engine";
  const mats = materials(THREE);
  const add = (spec) => addPart(THREE, root, mats, spec);
  add({ name: "engine_block", geo: "box", size: [1.72, 0.58, 0.56], pos: [0, 0, 0], mat: "iron", shell: true, role: "coolant", explode: [0, 0, 0] });
  add({ name: "cylinder_head", geo: "box", size: [1.58, 0.26, 0.5], pos: [0, 0.42, 0], mat: "alum", shell: true, role: "coolant", explode: [0, 0.42, 0] });
  add({ name: "valve_cover", geo: "box", size: [1.42, 0.14, 0.4], pos: [0, 0.64, 0], mat: "cover", shell: true, explode: [0, 0.95, 0] });
  add({ name: "oil_pan", geo: "box", size: [1.5, 0.16, 0.48], pos: [0, -0.4, 0], mat: "steel", shell: true, explode: [0, -0.55, 0] });
  add({ name: "intake_manifold", geo: "box", size: [1.15, 0.2, 0.26], pos: [0, 0.34, 0.46], mat: "plastic", shell: true, explode: [0, 0.18, 0.85] });
  add({ name: "exhaust_manifold", geo: "box", size: [1.2, 0.16, 0.18], pos: [0.05, 0.22, -0.42], mat: "exhaust", role: "exhaust", explode: [0, 0.08, -0.8] });
  add({ name: "fuel_rail", geo: "cyl", size: [0.035, 0.035, 1.05, 16], pos: [0, 0.48, 0.34], rot: [0, 0, HALF_PI], mat: "steel", groups: ["fuel_injectors"], explode: [0, 0.55, 0.55] });
  add({ name: "throttle_body", geo: "cyl", size: [0.09, 0.09, 0.16, 20], pos: [0.15, 0.4, 0.72], rot: [HALF_PI, 0, 0], mat: "alum", explode: [0.1, 0.28, 1.15] });
  add({ name: "iacv", geo: "box", size: [0.08, 0.08, 0.1], pos: [0.32, 0.48, 0.7], mat: "plastic", explode: [0.28, 0.5, 1.25] });
  add({ name: "maf_sensor", geo: "cyl", size: [0.07, 0.07, 0.18, 16], pos: [0.15, 0.42, 0.98], rot: [HALF_PI, 0, 0], mat: "sensor", explode: [0.05, 0.35, 1.55] });
  add({ name: "vacuum_lines", geo: "cyl", size: [0.015, 0.015, 0.42, 8], pos: [-0.35, 0.5, 0.55], rot: [0.4, 0, 0.6], mat: "rubber", explode: [-0.35, 0.45, 0.9] });
  add({ name: "o2_b1s1", geo: "cyl", size: [0.028, 0.028, 0.16, 12], pos: [-0.35, 0.18, -0.58], rot: [HALF_PI, 0, 0], mat: "sensor", role: "o2", explode: [-0.15, 0.15, -1.05] });
  add({ name: "o2_b1s2", geo: "cyl", size: [0.028, 0.028, 0.16, 12], pos: [0.45, 0.08, -0.72], rot: [HALF_PI, 0, 0], mat: "sensor", explode: [0.25, 0.05, -1.25] });
  add({ name: "thermostat", geo: "cyl", size: [0.07, 0.07, 0.08, 16], pos: [0.55, 0.5, -0.18], mat: "brass", role: "coolant", explode: [0.45, 0.7, -0.25] });
  add({ name: "coolant_temp_sensor", geo: "cyl", size: [0.02, 0.02, 0.08, 10], pos: [0.35, 0.38, -0.28], rot: [0.8, 0, 0], mat: "brass", role: "coolant", explode: [0.3, 0.45, -0.4] });
  add({ name: "water_pump", geo: "cyl", size: [0.11, 0.11, 0.08, 20], pos: [-1.02, 0.05, 0.02], rot: [0, 0, HALF_PI], mat: "alum", role: "coolant", spin: "pulley", explode: [-0.85, 0.05, 0.05] });
  add({ name: "alternator", geo: "cyl", size: [0.12, 0.12, 0.18, 20], pos: [-0.95, 0.28, 0.28], rot: [0, 0, HALF_PI], mat: "alum", spin: "pulley", explode: [-0.75, 0.35, 0.4] });
  add({ name: "accessory_belt", geo: "torus", size: [0.22, 0.018], pos: [-1.02, 0.16, 0.12], rot: [0, HALF_PI, 0], mat: "rubber", spin: "belt", explode: [-1.05, 0.1, 0.15] });
  add({ name: "timing_belt", geo: "torus", size: [0.24, 0.02], pos: [0.98, 0.28, 0], rot: [0, HALF_PI, 0], mat: "rubber", spin: "belt", explode: [0.85, 0.2, 0] });
  add({ name: "timing_tensioner", geo: "cyl", size: [0.05, 0.05, 0.06, 14], pos: [0.98, 0.05, 0.16], rot: [0, 0, HALF_PI], mat: "steel", explode: [0.95, 0.05, 0.28] });
  add({ name: "camshaft_intake", geo: "cyl", size: [0.035, 0.035, 1.35, 16], pos: [0, 0.5, 0.12], rot: [0, 0, HALF_PI], mat: "steel", internal: true, spin: "cam", explode: [0, 1.15, 0.28] });
  add({ name: "camshaft_exhaust", geo: "cyl", size: [0.035, 0.035, 1.35, 16], pos: [0, 0.5, -0.12], rot: [0, 0, HALF_PI], mat: "steel", internal: true, spin: "cam", explode: [0, 1.15, -0.28] });
  add({ name: "cam_gear_intake", geo: "cyl", size: [0.09, 0.09, 0.04, 20], pos: [0.78, 0.5, 0.12], rot: [0, 0, HALF_PI], mat: "steel", spin: "cam", explode: [0.7, 1.05, 0.2] });
  add({ name: "cam_gear_exhaust", geo: "cyl", size: [0.09, 0.09, 0.04, 20], pos: [0.78, 0.5, -0.12], rot: [0, 0, HALF_PI], mat: "steel", spin: "cam", explode: [0.7, 1.05, -0.2] });
  add({ name: "crankshaft", geo: "cyl", size: [0.045, 0.045, 1.55, 18], pos: [0, -0.16, 0], rot: [0, 0, HALF_PI], mat: "steel", internal: true, spin: "crank", explode: [0, -0.2, 0] });
  add({ name: "coil_pack", geo: "box", size: [0.55, 0.08, 0.16], pos: [-0.35, 0.78, 0.02], mat: "plastic", explode: [-0.15, 1.2, 0.15] });
  add({ name: "distributor", geo: "cyl", size: [0.06, 0.05, 0.14, 14], pos: [0.72, 0.62, 0.02], mat: "plastic", explode: [0.65, 0.85, 0.05] });
  const xs = [-0.48, -0.16, 0.16, 0.48];
  xs.forEach((x, index) => {
    const n = index + 1;
    add({ name: `piston_${n}`, geo: "cyl", size: [0.075, 0.075, 0.12, 16], pos: [x, 0.02, 0], mat: "alum", internal: true, role: n === 3 ? "misfire" : null, explode: [0, 0.28, 0] });
    add({ name: `injector_${n}`, geo: "cyl", size: [0.018, 0.012, 0.12, 10], pos: [x, 0.4, 0.3], mat: "steel", groups: ["fuel_injectors"], role: n === 3 ? "misfire" : null, explode: [(x > 0 ? 0.08 : -0.08), 0.62, 0.62] });
    add({ name: `spark_plug_${n}`, geo: "cyl", size: [0.012, 0.012, 0.09, 8], pos: [x, 0.58, 0.02], mat: "porcelain", role: n === 3 ? "misfire" : null, explode: [0, 1.05, 0] });
  });
  const boltSpots = [
    [0.02, 0.16], [0.02, -0.16],
    [-0.22, 0.16], [-0.22, -0.16],
    [0.26, 0.16], [0.26, -0.16],
    [-0.46, 0.16], [-0.46, -0.16],
    [0.56, 0.16], [0.56, -0.16],
  ];
  boltSpots.forEach(([x, z], index) => {
    add({
      name: `head_bolt_${index + 1}`,
      geo: "cyl",
      size: [0.028, 0.028, 0.2, 8],
      pos: [x, 0.58, z],
      mat: "bolt",
      torque: index + 1,
      explode: [x * 0.15, 1.2, z * 1.4],
    });
  });
  return root;
}

function buildBrake(THREE) {
  const root = new THREE.Group();
  root.name = "brake_suspension";
  const mats = materials(THREE);
  const add = (spec) => addPart(THREE, root, mats, spec);
  add({ name: "rotor", geo: "cyl", size: [0.34, 0.34, 0.05, 32], pos: [0, 0.2, 0], rot: [HALF_PI, 0, 0], mat: "steel", spin: "pulley", explode: [0, 0, 0.15] });
  add({ name: "wheel_hub", geo: "cyl", size: [0.12, 0.12, 0.1, 20], pos: [0, 0.2, 0.08], rot: [HALF_PI, 0, 0], mat: "steel", explode: [0, 0, 0.45] });
  add({ name: "knuckle", geo: "box", size: [0.16, 0.42, 0.12], pos: [0, 0.18, -0.02], mat: "iron", explode: [0, 0, -0.15] });
  add({ name: "caliper", geo: "box", size: [0.18, 0.28, 0.12], pos: [0.22, 0.28, 0], mat: "paint", explode: [0.55, 0.15, 0] });
  add({ name: "brake_pad_inner", geo: "box", size: [0.12, 0.18, 0.02], pos: [0.12, 0.28, -0.04], mat: "pad", explode: [0.28, 0.15, -0.2] });
  add({ name: "brake_pad_outer", geo: "box", size: [0.12, 0.18, 0.02], pos: [0.12, 0.28, 0.04], mat: "pad", explode: [0.28, 0.15, 0.25] });
  add({ name: "strut", geo: "cyl", size: [0.05, 0.05, 0.7, 16], pos: [0.02, 0.85, -0.02], mat: "steel", explode: [0.05, 0.7, -0.05] });
  add({ name: "spring", geo: "torus", size: [0.09, 0.015], pos: [0.02, 0.78, -0.02], mat: "paint", explode: [0.08, 0.85, -0.08] });
  add({ name: "lower_control_arm", geo: "box", size: [0.55, 0.06, 0.08], pos: [-0.22, -0.08, -0.02], rot: [0, 0.3, 0.15], mat: "iron", explode: [0, -0.45, -0.1] });
  add({ name: "ball_joint", geo: "sphere", size: [0.045], pos: [0.02, -0.02, 0], mat: "brass", explode: [0.05, -0.25, 0.05] });
  add({ name: "tie_rod_end", geo: "cyl", size: [0.02, 0.02, 0.28, 10], pos: [0.28, 0.05, 0.12], rot: [0, 0, HALF_PI], mat: "steel", explode: [0.55, 0.05, 0.25] });
  add({ name: "cv_axle", geo: "cyl", size: [0.035, 0.035, 0.7, 14], pos: [-0.4, 0.2, 0.02], rot: [0, 0, HALF_PI], mat: "steel", spin: "crank", explode: [-0.7, 0, 0] });
  [[0.08, 0.08], [-0.08, 0.08], [0.08, -0.08], [-0.08, -0.08]].forEach(([y, x], index) => {
    add({
      name: `hub_bolt_${index + 1}`,
      geo: "cyl",
      size: [0.018, 0.018, 0.06, 8],
      pos: [x, 0.2 + y, 0.14],
      rot: [HALF_PI, 0, 0],
      mat: "bolt",
      torque: index + 1,
      explode: [x * 2, y * 2, 0.7],
    });
  });
  return root;
}

function buildHome(THREE) {
  const root = new THREE.Group();
  root.name = "home_plumbing_hvac";
  const mats = materials(THREE);
  const add = (spec) => addPart(THREE, root, mats, spec);
  add({ name: "water_heater", geo: "cyl", size: [0.38, 0.38, 1.15, 28], pos: [0, 0.55, 0], mat: "porcelain", shell: true, explode: [0, 0, 0] });
  add({ name: "anode_rod", geo: "cyl", size: [0.02, 0.02, 0.7, 8], pos: [0.08, 1.15, 0], mat: "brass", internal: true, explode: [0.1, 1.15, 0] });
  add({ name: "tp_valve", geo: "cyl", size: [0.04, 0.04, 0.12, 12], pos: [0.34, 0.95, 0.08], rot: [0, 0, HALF_PI], mat: "brass", explode: [0.55, 0.35, 0.1] });
  add({ name: "drain_valve", geo: "cyl", size: [0.035, 0.035, 0.1, 12], pos: [0.28, 0.12, 0.12], rot: [0.4, 0, HALF_PI], mat: "brass", explode: [0.45, -0.15, 0.15] });
  add({ name: "utility_sink", geo: "box", size: [0.7, 0.28, 0.42], pos: [1.05, 0.72, 0.1], mat: "porcelain", explode: [0.85, 0.1, 0.15] });
  add({ name: "macerator_pump", geo: "box", size: [0.28, 0.22, 0.22], pos: [1.05, 0.28, 0.15], mat: "plastic", explode: [0.7, -0.25, 0.2] });
  add({ name: "check_valve", geo: "cyl", size: [0.04, 0.04, 0.14, 12], pos: [0.62, 0.35, 0.18], rot: [0, 0, HALF_PI], mat: "brass", explode: [0.35, -0.05, 0.35] });
  add({ name: "supply_line", geo: "cyl", size: [0.025, 0.025, 0.7, 10], pos: [0.55, 0.85, 0.2], rot: [0, 0, HALF_PI], mat: "copper", explode: [0.2, 0.35, 0.45] });
  add({ name: "vent_line", geo: "cyl", size: [0.03, 0.03, 0.85, 10], pos: [-0.1, 1.25, -0.05], mat: "steel", explode: [-0.15, 0.85, -0.2] });
  return root;
}

export function buildAssembly(THREE, assemblyId) {
  if (assemblyId === "brake_suspension") return buildBrake(THREE);
  if (assemblyId === "home_plumbing_hvac") return buildHome(THREE);
  return buildEngine(THREE);
}

export const ASSEMBLY_IDS = ["inline4_engine", "brake_suspension", "home_plumbing_hvac"];
