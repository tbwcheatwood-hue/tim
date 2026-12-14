/**
 * Telemetry and Interface Module (T.I.M.) — exploded-view mechanical lab.
 */
import * as THREE from "three";
import { OrbitControls } from "/static/vendor/three/OrbitControls.js";
import { GLTFLoader } from "/static/vendor/three/GLTFLoader.js";
import { buildAssembly } from "/static/js/lab3d_models.js";

const ALIASES = {
  fuel_injectors: ["injector_1", "injector_2", "injector_3", "injector_4", "fuel_rail"],
};

function meshesNamed(root, name) {
  const names = new Set([name, ...(ALIASES[name] || [])]);
  const found = [];
  root.traverse((obj) => {
    if (!obj.isMesh) return;
    if (names.has(obj.name) || (obj.userData.groups || []).includes(name)) found.push(obj);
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

export function createLab(canvas) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x0b0d10, 1);
  renderer.shadowMap.enabled = true;
  if ("SRGBColorSpace" in THREE) renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0x0b0d10, 8, 18);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.05, 50);
  camera.position.set(2.5, 1.45, 2.7);
  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.target.set(0, 0.25, 0);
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
  const highlightMap = new Map();
  const tags = [];
  const torqueSprites = [];
  const cool = new THREE.Color("#3d7ea6");
  const olive = new THREE.Color("#6f7d45");
  const copper = new THREE.Color("#d97742");
  const hot = new THREE.Color("#e53935");

  function resize() {
    const width = canvas.clientWidth || canvas.parentElement.clientWidth || 800;
    const height = canvas.clientHeight || 480;
    renderer.setSize(width, height, false);
    camera.aspect = width / Math.max(1, height);
    camera.updateProjectionMatrix();
  }

  function disposeObject(obj) {
    obj.traverse((child) => {
      if (child.geometry) child.geometry.dispose();
      const material = child.material;
      if (!material) return;
      const list = Array.isArray(material) ? material : [material];
      list.forEach((item) => {
        if (item.map) item.map.dispose();
        item.dispose();
      });
    });
  }

  function clearTags() {
    tags.forEach((sprite) => sprite.parent && sprite.parent.remove(sprite));
    tags.length = 0;
    highlightMap.clear();
  }

  function clearTorque() {
    torqueSprites.forEach((sprite) => sprite.parent && sprite.parent.remove(sprite));
    torqueSprites.length = 0;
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
    isolated = null;
    focusName = null;
    applyView();
    if (torqueOn) showTorque(true);
  }

  function setAssembly(id) {
    mount(buildAssembly(THREE, id));
  }

  function loadCustom(url) {
    return new Promise((resolve, reject) => {
      loader.load(
        url,
        (gltf) => {
          const group = gltf.scene;
          group.traverse((obj) => {
            if (!obj.isMesh) return;
            obj.userData.selectable = true;
            obj.userData.home = obj.position.clone();
            const dir = obj.position.clone();
            if (dir.lengthSq() < 1e-6) dir.set(0, 1, 0);
            obj.userData.explode = dir.normalize().multiplyScalar(0.6);
            if (obj.material) {
              const mat = obj.material.clone();
              mat.userData.base = mat.color ? mat.color.clone() : new THREE.Color("#cccccc");
              obj.material = mat;
            }
          });
          mount(group);
          resolve(group);
        },
        undefined,
        reject,
      );
    });
  }

  function applyView() {
    root.traverse((obj) => {
      if (!obj.isMesh || !obj.material) return;
      const mat = obj.material;
      mat.wireframe = viewMode === "wireframe";
      let opacity = 1;
      if (viewMode === "xray") {
        if (obj.userData.internal) opacity = 1;
        else if (obj.userData.shell) opacity = 0.16;
        else opacity = 0.4;
      }
      if (isolated) {
        const names = new Set([isolated, ...(ALIASES[isolated] || [])]);
        const keep = names.has(obj.name) || (obj.userData.groups || []).includes(isolated);
        opacity = keep ? 1 : 0.05;
      }
      mat.transparent = opacity < 0.99;
      mat.opacity = opacity;
      mat.depthWrite = opacity > 0.5;
    });
  }

  function showTorque(on) {
    torqueOn = on;
    clearTorque();
    if (!on) return;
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
      const meshes = meshesNamed(root, item.mesh);
      meshes.forEach((mesh, index) => {
        highlightMap.set(mesh.uuid, item.color || "#e53935");
        if (index === 0 && item.tag) {
          const tag = makeTag(THREE, item.tag, item.color || "#ffb300");
          tag.userData.follow = mesh;
          assembly.add(tag);
          tags.push(tag);
        }
      });
    });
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

  canvas.addEventListener("pointerdown", (event) => {
    if (event.detail > 1) return;
  });
  canvas.addEventListener("click", (event) => {
    const mesh = pick(event);
    if (!mesh) return;
    canvas.dispatchEvent(new CustomEvent("tim-part", { detail: { mesh: mesh.name } }));
  });
  canvas.addEventListener("dblclick", (event) => {
    const mesh = pick(event);
    isolated = mesh ? mesh.name : null;
    focusName = mesh ? mesh.name : null;
    applyView();
  });

  function heatColor(temp) {
    if (temp < 65) return cool.clone();
    if (temp < 95) return cool.clone().lerp(olive, (temp - 65) / 30);
    if (temp < 104) return olive.clone().lerp(copper, (temp - 95) / 9);
    return copper.clone().lerp(hot, Math.min(1, (temp - 104) / 16));
  }

  function animate() {
    const dt = Math.min(0.05, clock.getDelta());
    const rpm = Number(pids.rpm || 0);
    spin += (rpm / 60) * Math.PI * 2 * dt;
    explodeNow += (explodeTarget - explodeNow) * Math.min(1, dt * 6);
    const temp = Number(pids.coolant_temp_c ?? 90);
    const tint = heatColor(temp);
    const load = Number(pids.load_pct || 0) / 100;
    const o2 = Number(pids.o2_b1s1_v ?? 0.5);
    const misfire = (dtcs || []).includes("P0303");
    const pulse = 0.5 + 0.5 * Math.sin(clock.elapsedTime * 10);
    root.traverse((obj) => {
      if (!obj.isMesh || !obj.material) return;
      const home = obj.userData.home;
      const vector = obj.userData.explode;
      if (home && vector) obj.position.copy(home).addScaledVector(vector, explodeNow);
      if (obj.userData.spin && obj.userData.baseRot) {
        const speed = obj.userData.spin === "cam" ? 0.5 : 1;
        obj.rotation.copy(obj.userData.baseRot);
        obj.rotateOnAxis(new THREE.Vector3(0, 1, 0), spin * speed);
      }
      const base = obj.material.userData.base;
      if (base) obj.material.color.copy(base);
      if (obj.userData.role === "coolant") obj.material.color.copy(tint);
      if (obj.userData.role === "exhaust") {
        const glow = Math.min(1, load * 0.7 + Math.max(0, o2 - 0.45));
        obj.material.emissive = new THREE.Color("#d97742").multiplyScalar(glow * 0.45);
      } else if (!highlightMap.has(obj.uuid)) {
        obj.material.emissive = new THREE.Color(0x000000);
      }
      if (misfire && (obj.userData.role === "misfire" || obj.name === "injector_3" || obj.name === "spark_plug_3" || obj.name === "piston_3")) {
        obj.material.emissive = new THREE.Color("#e53935").multiplyScalar(0.2 + pulse * 0.8);
      }
      const highlighted = highlightMap.get(obj.uuid);
      if (highlighted) {
        obj.material.emissive = new THREE.Color(highlighted).multiplyScalar(0.25 + pulse * 0.75);
      }
    });
    tags.forEach((sprite) => {
      if (!sprite.userData.follow) return;
      const world = sprite.userData.follow.getWorldPosition(new THREE.Vector3());
      sprite.position.copy(world).add(new THREE.Vector3(0, 0.22, 0));
    });
    torqueSprites.forEach((sprite) => {
      if (!sprite.userData.follow) return;
      const world = sprite.userData.follow.getWorldPosition(new THREE.Vector3());
      sprite.position.copy(world).add(new THREE.Vector3(0, 0.16, 0));
    });
    if (focusName) {
      const targetMesh = meshesNamed(root, focusName)[0];
      if (targetMesh) {
        const center = targetMesh.getWorldPosition(new THREE.Vector3());
        controls.target.lerp(center, 0.08);
        const desired = center.clone().add(new THREE.Vector3(1.55, 0.95, 1.7));
        camera.position.lerp(desired, 0.05);
      }
    }
    controls.update();
    renderer.render(scene, camera);
    requestAnimationFrame(animate);
  }

  const observer = new ResizeObserver(resize);
  observer.observe(canvas.parentElement || canvas);
  resize();
  setAssembly("inline4_engine");
  requestAnimationFrame(animate);

  return {
    setAssembly,
    loadCustom,
    setExplode(value) {
      explodeTarget = Math.max(0, Math.min(1, Number(value) || 0));
    },
    setView(mode) {
      viewMode = mode;
      applyView();
    },
    isolate(name) {
      isolated = name || null;
      focusName = name || focusName;
      applyView();
    },
    focus(name) {
      focusName = name || null;
    },
    showTorque,
    highlight: applyHighlights,
    clearHighlights: clearTags,
    setTelemetry(nextPids, nextDtcs) {
      pids = nextPids || {};
      dtcs = nextDtcs || [];
    },
    applyScene(command) {
      if (!command) return;
      if (typeof command.explode === "number") explodeTarget = command.explode;
      if (command.view) {
        viewMode = command.view;
      }
      if (command.isolate) isolated = command.isolate;
      if (command.isolate === null) isolated = null;
      if (command.focus) focusName = command.focus;
      if (command.torque_sequence) showTorque(true);
      if (Array.isArray(command.highlight)) applyHighlights(command.highlight);
      applyView();
    },
  };
}
