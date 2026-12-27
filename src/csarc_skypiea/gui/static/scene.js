// The 3D archipelago. It only draws the layout JSON of `layout --all`; it
// does no layout. The scene has no text: titles go to the HTML tooltip and
// the panels. See src/csarc_skypiea/schemas/layout.schema.json.

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const SKY = 0xb9d4ee;
const STATE_STYLE = {
  stored: { color: 0xf2c94c, emissive: 0x6b4f00 },
  empty: { color: 0x9aa3ad, opacity: 0.5 },
  queued: { color: 0xe07b28, wireframe: true },
  warning: { color: 0xc93a32, emissive: 0x5a0d0a },
};
const FLY_MS = 900;
const DRAG_PX = 5;
const MAX_MARKS = 5;

function material(style, faded) {
  const opacity = (style.opacity ?? 1) * (faded ? 0.35 : 1);
  return new THREE.MeshStandardMaterial({
    color: style.color,
    emissive: style.emissive ?? 0x000000,
    wireframe: style.wireframe ?? false,
    transparent: opacity < 1,
    opacity,
    flatShading: style.flat ?? false,
  });
}

function segment(from, to, width, mat) {
  const [x1, z1] = from;
  const [x2, z2] = to;
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(Math.hypot(x2 - x1, z2 - z1) + width, 0.04, width), mat);
  mesh.position.set((x1 + x2) / 2, 0.03, (z1 + z2) / 2);
  mesh.rotation.y = -Math.atan2(z2 - z1, x2 - x1);
  return mesh;
}

function houseHeight(house) {
  return 0.5 + Math.max(house.rooms.length, 1) * 0.35;
}

// One InstancedMesh for each house state, so large islands stay cheap,
// and one for the citation marks on the roofs.
function houses(island, sizes, faded) {
  const box = new THREE.BoxGeometry(sizes.house, 1, sizes.house);
  box.translate(0, 0.5, 0);
  const matrix = new THREE.Matrix4();
  const meshes = [];
  for (const [state, style] of Object.entries(STATE_STYLE)) {
    const list = island.houses.filter((h) => h.state === state);
    if (list.length === 0) continue;
    const mesh = new THREE.InstancedMesh(box, material(style, faded), list.length);
    list.forEach((house, i) => {
      matrix.makeRotationY(-house.angle);
      matrix.scale(new THREE.Vector3(1, houseHeight(house), 1));
      matrix.setPosition(house.x, 0, house.z);
      mesh.setMatrixAt(i, matrix);
    });
    mesh.userData = { code: island.code, houses: list };
    meshes.push(mesh);
  }
  const marks = island.houses.flatMap((house) => Array.from(
    { length: Math.min(house.citing_notes, MAX_MARKS) },
    (_, n) => [house, n]));
  let markMesh = null;
  if (marks.length) {
    const disc = new THREE.CylinderGeometry(sizes.house * 0.3, sizes.house * 0.3, 0.06, 12);
    markMesh = new THREE.InstancedMesh(disc, material({ color: 0x2f6fb3 }, faded), marks.length);
    marks.forEach(([house, n], i) => {
      matrix.makeTranslation(house.x, houseHeight(house) + 0.08 + n * 0.12, house.z);
      markMesh.setMatrixAt(i, matrix);
    });
  }
  return { meshes, markMesh };
}

function islandGroup(island, sizes) {
  const faded = island.status === 'archived';
  const group = new THREE.Group();
  const [cx, cz] = island.center;
  group.position.set(cx, 0, cz);
  const r = island.radius;
  const rock = new THREE.Mesh(
    new THREE.CylinderGeometry(r, r * 0.3, r * 0.8, 40, 1),
    material({ color: 0x7b6a58, flat: true }, faded));
  rock.position.y = -r * 0.4 - 0.2;
  const top = new THREE.Mesh(
    new THREE.CylinderGeometry(r, r, 0.4, 40),
    material({ color: 0x78b35a }, faded));
  top.position.y = -0.2;
  top.userData = { code: island.code };
  const hallRadius = sizes.town_hall;
  const hall = new THREE.Mesh(
    new THREE.CylinderGeometry(hallRadius * 0.8, hallRadius, hallRadius * 1.2, 8),
    material({ color: 0xf4f1ea }, faded));
  hall.position.y = hallRadius * 0.6;
  hall.userData = { code: island.code };
  const roof = new THREE.Mesh(
    new THREE.ConeGeometry(hallRadius * 1.05, hallRadius * 0.7, 8),
    material({ color: 0x3f6f9f }, faded));
  roof.position.y = hallRadius * 1.55;
  const pave = material({ color: 0xd8cfb8 }, faded);
  const ring = new THREE.Mesh(
    new THREE.RingGeometry(
      island.ring_road - sizes.road / 2, island.ring_road + sizes.road / 2, 64),
    pave);
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.02;
  group.add(rock, top, hall, roof, ring);
  for (const road of island.roads) {
    for (let i = 1; i < road.points.length; i++) {
      group.add(segment(road.points[i - 1], road.points[i], sizes.road, pave));
    }
  }
  const built = houses(island, sizes, faded);
  group.add(...built.meshes);
  if (built.markMesh) group.add(built.markMesh);
  return { group, pickable: [top, hall, ...built.meshes], island };
}

function bridge(link) {
  const [x1, z1] = link.from;
  const [x2, z2] = link.to;
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(Math.hypot(x2 - x1, z2 - z1) + 1, 0.3, 1 + Math.min(link.cards.length, 6) * 0.2),
    material({ color: 0x8b5a2b }, false));
  mesh.position.set((x1 + x2) / 2, -0.1, (z1 + z2) / 2);
  mesh.rotation.y = -Math.atan2(z2 - z1, x2 - x1);
  return mesh;
}

export function createScene(container, layout, handlers) {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(window.devicePixelRatio);
  container.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(SKY);
  scene.fog = new THREE.Fog(SKY, 160, 520);
  const camera = new THREE.PerspectiveCamera(50, 1, 0.2, 2000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI * 0.48;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x55667a, 1.3));
  const sun = new THREE.DirectionalLight(0xffffff, 1.5);
  sun.position.set(60, 120, 40);
  scene.add(sun);

  const byCode = new Map();
  const pickable = [];
  layout.islands.forEach((island, index) => {
    const built = islandGroup(island, layout.sizes);
    built.phase = index;
    byCode.set(island.code, built);
    scene.add(built.group);
    pickable.push(...built.pickable);
  });
  for (const link of layout.bridges) scene.add(bridge(link));

  const marker = new THREE.Mesh(
    new THREE.TorusGeometry(layout.sizes.house * 0.8, 0.06, 8, 24),
    new THREE.MeshBasicMaterial({ color: 0x2f6fb3 }));
  marker.rotation.x = -Math.PI / 2;
  marker.visible = false;
  scene.add(marker);

  // Camera flights between the archipelago, an island, and a house.
  let flight = null;
  function flyTo(target, offset) {
    flight = {
      start: performance.now(),
      fromTarget: controls.target.clone(),
      fromCamera: camera.position.clone(),
      toTarget: target.clone(),
      toCamera: target.clone().add(offset),
    };
  }
  function overview(instant = false) {
    const box = new THREE.Box3();
    for (const { group } of byCode.values()) box.expandByObject(group);
    if (box.isEmpty()) box.setFromCenterAndSize(new THREE.Vector3(), new THREE.Vector3(20, 1, 20));
    const center = box.getCenter(new THREE.Vector3()).setY(0);
    const size = Math.max(box.getSize(new THREE.Vector3()).length(), 20);
    const offset = new THREE.Vector3(0, size * 0.55, size * 0.75);
    if (instant) {
      controls.target.copy(center);
      camera.position.copy(center).add(offset);
    } else {
      flyTo(center, offset);
    }
  }
  function showIsland(code) {
    const built = byCode.get(code);
    if (!built) return;
    marker.visible = false;
    const r = built.island.radius;
    flyTo(built.group.position.clone().setY(0), new THREE.Vector3(0, r * 1.3, r * 1.7));
  }
  function showHouse(code, id) {
    const built = byCode.get(code);
    const house = built?.island.houses.find((h) => h.id === id);
    if (!house) return;
    const at = new THREE.Vector3(house.x, 0, house.z).add(built.group.position).setY(0);
    marker.userData.built = built;
    marker.userData.offset = [house.x, houseHeight(house) + 0.05, house.z];
    marker.visible = true;
    flyTo(at, new THREE.Vector3(0, 5, 7));
  }

  // Pointer: hover shows a tooltip; a click (not a drag) selects.
  const ray = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  function pick(event) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(
      ((event.clientX - rect.left) / rect.width) * 2 - 1,
      -((event.clientY - rect.top) / rect.height) * 2 + 1);
    ray.setFromCamera(pointer, camera);
    const hit = ray.intersectObjects(pickable, false)[0];
    if (!hit) return { rect };
    const data = hit.object.userData;
    if (hit.instanceId !== undefined && data.houses) {
      return { rect, code: data.code, house: data.houses[hit.instanceId] };
    }
    return { rect, code: data.code };
  }
  let down = null;
  renderer.domElement.addEventListener('pointerdown', (event) => {
    down = { x: event.clientX, y: event.clientY };
  });
  renderer.domElement.addEventListener('pointermove', (event) => {
    const { rect, code, house } = pick(event);
    renderer.domElement.style.cursor = code ? 'pointer' : '';
    handlers.onHover(code, house, event.clientX - rect.left, event.clientY - rect.top);
  });
  renderer.domElement.addEventListener('pointerleave', () => handlers.onHover());
  renderer.domElement.addEventListener('click', (event) => {
    if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) > DRAG_PX) return;
    const { code, house } = pick(event);
    if (house) handlers.onSelectHouse(code, house.id);
    else if (code) handlers.onSelectIsland(code);
  });

  function resize() {
    const { clientWidth: w, clientHeight: h } = container;
    if (w === 0 || h === 0) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();
  overview(true);

  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  renderer.setAnimationLoop((now) => {
    if (!still) {
      for (const built of byCode.values()) {
        built.group.position.y = Math.sin(now / 1600 + built.phase) * 0.3;
      }
    }
    if (marker.visible) {
      const { built, offset } = marker.userData;
      marker.position.set(
        built.group.position.x + offset[0],
        built.group.position.y + offset[1],
        built.group.position.z + offset[2]);
    }
    if (flight) {
      const t = Math.min((now - flight.start) / (still ? 1 : FLY_MS), 1);
      const ease = t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2;
      controls.target.lerpVectors(flight.fromTarget, flight.toTarget, ease);
      camera.position.lerpVectors(flight.fromCamera, flight.toCamera, ease);
      if (t === 1) flight = null;
    }
    controls.update();
    renderer.render(scene, camera);
  });

  return {
    showArchipelago() {
      marker.visible = false;
      overview();
    },
    showIsland,
    showHouse,
    // Stop drawing and remove the canvas; the caller builds a new scene.
    dispose() {
      renderer.setAnimationLoop(null);
      observer.disconnect();
      controls.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    },
  };
}
