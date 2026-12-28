// The 3D scene. It only draws the layout JSON of `layout --all` and the land
// JSON of `layout --land`; it does no layout. The scene has no text: titles go to the HTML tooltip and
// the panels. See src/csarc_skypiea/schemas/layout.schema.json.

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { landInput, labelNodes } from './scene_input.js';
import { skyInput, islandLabelNodes, overviewDirection } from './sky_input.js';
import { smokeInput, smokeStrength } from './smoke.js';
import { houseLabelText, planHouseLabels, planRegionLabels, textWidth, topicFocus, MAX_HOUSE_LABELS, CHAR_WIDTH } from './labels.js';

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

// The land: one InstancedMesh per house state, one merged road buffer, one
// ring road. Every position is the number in the data.
function landGroup(input) {
  const group = new THREE.Group();
  const pave = material({ color: 0xd8cfb8 }, false);
  const ground = new THREE.Mesh(
    new THREE.CylinderGeometry(input.radius, input.radius, 0.4, 64),
    material({ color: 0x8fbf6a }, false));
  ground.position.y = -0.2;
  const ring = new THREE.Mesh(
    new THREE.RingGeometry(
      input.ringRoad - input.sizes.road / 2, input.ringRoad + input.sizes.road / 2, 64),
    pave);
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.02;
  const hallRadius = input.sizes.town_hall;
  const hall = new THREE.Mesh(
    new THREE.CylinderGeometry(hallRadius * 0.8, hallRadius, hallRadius * 1.2, 8),
    material({ color: 0xf4f1ea }, false));
  hall.position.y = hallRadius * 0.6;
  group.add(ground, ring, hall);
  if (input.roads.length) {
    const flat = new Float32Array(input.roads.length / 2 * 3);
    for (let i = 0; i < input.roads.length / 2; i++) {
      flat[i * 3] = input.roads[i * 2];
      flat[i * 3 + 2] = input.roads[i * 2 + 1];
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(flat, 3));
    geometry.computeVertexNormals();
    const roads = new THREE.Mesh(
      geometry, new THREE.MeshStandardMaterial({ color: 0xd8cfb8, side: THREE.DoubleSide }));
    roads.position.y = 0.03;
    group.add(roads);
  }
  const box = new THREE.BoxGeometry(input.sizes.house, 1, input.sizes.house);
  box.translate(0, 0.5, 0);
  const matrix = new THREE.Matrix4();
  const scale = new THREE.Vector3();
  const pickable = [];
  for (const entry of input.houses) {
    const mesh = new THREE.InstancedMesh(
      box, material(STATE_STYLE[entry.state] ?? STATE_STYLE.empty, false), entry.count);
    for (let i = 0; i < entry.count; i++) {
      matrix.makeRotationY(-entry.angle[i]);
      matrix.scale(scale.set(1, entry.height[i], 1));
      matrix.setPosition(entry.x[i], 0, entry.z[i]);
      mesh.setMatrixAt(i, matrix);
    }
    mesh.userData = { land: true, ids: entry.ids };
    group.add(mesh);
    pickable.push(mesh);
  }
  const markCount = input.marks.length / 3;
  if (markCount) {
    const disc = new THREE.CylinderGeometry(input.sizes.house * 0.3, input.sizes.house * 0.3, 0.06, 12);
    const marks = new THREE.InstancedMesh(disc, material({ color: 0x2f6fb3 }, false), markCount);
    for (let i = 0; i < markCount; i++) {
      matrix.makeTranslation(input.marks[i * 3], input.marks[i * 3 + 1], input.marks[i * 3 + 2]);
      marks.setMatrixAt(i, matrix);
    }
    group.add(marks);
  }
  return { group, pickable };
}

// The islands that float over the land: one InstancedMesh for the rock and one
// for the top, all links as one line-segment buffer, all bridges as one
// triangle buffer. Every position is the number in the data. The houses cited
// at this state get a ring (one InstancedMesh); the land itself is not touched.
function skyGroup(input, houseSize, places, smoke) {
  const group = new THREE.Group();
  const pickable = [];
  const matrix = new THREE.Matrix4();
  let lines = null;
  const count = input.islands.length;
  if (count) {
    const rockGeometry = new THREE.CylinderGeometry(1, 0.3, 0.8, 24);
    const topGeometry = new THREE.CylinderGeometry(1, 1, 0.4, 24);
    const rocks = new THREE.InstancedMesh(
      rockGeometry, material({ color: 0x7b6a58, flat: true }, false), count);
    const tops = new THREE.InstancedMesh(
      topGeometry, material({ color: 0x78b35a }, false), count);
    input.islands.forEach((island, i) => {
      const r = island.radius;
      matrix.makeScale(r, r, r).setPosition(island.x, island.y - r * 0.4 - 0.2, island.z);
      rocks.setMatrixAt(i, matrix);
      matrix.makeScale(r, 1, r).setPosition(island.x, island.y - 0.2, island.z);
      tops.setMatrixAt(i, matrix);
    });
    tops.userData = { sky: true, codes: input.islands.map((island) => island.code) };
    rocks.userData = tops.userData;
    group.add(rocks, tops);
    pickable.push(tops, rocks);
  }
  if (input.linkCount) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(input.links, 3));
    lines = new THREE.LineSegments(
      geometry, new THREE.LineBasicMaterial({ color: 0xe8590c }));
    group.add(lines);
  }
  // Smoke: all puffs of all plumes are one Points buffer; the color of each
  // puff (grey toward the sky color) carries the focus. It is decoration.
  let puffs = null;
  if (smoke && smoke.puffCount) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(smoke.positions, 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(new Float32Array(smoke.puffCount * 3), 3));
    puffs = new THREE.Points(geometry, new THREE.PointsMaterial({
      size: 1.3, sizeAttenuation: true, vertexColors: true, fog: true,
    }));
    group.add(puffs);
  }
  if (input.bridges.length) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(input.bridges, 3));
    geometry.computeVertexNormals();
    group.add(new THREE.Mesh(
      geometry,
      new THREE.MeshStandardMaterial({ color: 0x8b5a2b, side: THREE.DoubleSide })));
  }
  const rings = input.cited.map((id) => places.get(id)).filter(Boolean);
  if (rings.length) {
    const ring = new THREE.InstancedMesh(
      new THREE.TorusGeometry(houseSize * 0.8, 0.06, 6, 16),
      new THREE.MeshBasicMaterial({ color: 0xf2c94c }), rings.length);
    rings.forEach((house, i) => {
      matrix.makeRotationX(-Math.PI / 2).setPosition(house.x, house.h + 0.15, house.z);
      ring.setMatrixAt(i, matrix);
    });
    group.add(ring);
  }
  return { group, pickable, lines, puffs };
}

const SMOKE_TINT = new THREE.Color(0x6e747c);
const SMOKE_SKY = new THREE.Color(SKY);

// Paint the puffs for one focus (null for none); strength 1 is full smoke,
// lower strength fades the puff toward the sky color.
function paintSmoke(puffs, smoke, focus) {
  const strength = smokeStrength(smoke, focus);
  const color = puffs.geometry.getAttribute('color');
  const mixed = new THREE.Color();
  strength.forEach((level, i) => {
    mixed.copy(SMOKE_SKY).lerp(SMOKE_TINT, level);
    color.setXYZ(i, mixed.r, mixed.g, mixed.b);
  });
  color.needsUpdate = true;
}

export function createScene(container, layout, handlers, land = null, sky = null) {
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
  controls.minDistance = 2;
  controls.maxDistance = 900;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x55667a, 1.3));
  const sun = new THREE.DirectionalLight(0xffffff, 1.5);
  sun.position.set(60, 120, 40);
  scene.add(sun);

  const byCode = new Map();
  const pickable = [];
  // The land stands at the origin.
  const input = landInput(land);
  const dx = 0;
  const labels = [];
  const labelLayer = document.createElement('div');
  const landHouses = new Map();
  let landBuilt = null;
  if (input) {
    landBuilt = landGroup(input);
    scene.add(landBuilt.group);
    pickable.push(...landBuilt.pickable);
    for (const entry of input.houses) {
      entry.ids.forEach((id, i) => landHouses.set(id, { x: entry.x[i], z: entry.z[i], h: entry.height[i] }));
    }
    const nodes = labelNodes(input.labels, (tag) => document.createElement(tag));
    nodes.forEach((node, i) => {
      const name = input.labels[i].text;
      node.classList.add('scene-label-link');
      node.addEventListener('click', () => handlers.onFocusTopic?.(name));
      labelLayer.append(node);
      labels.push({ node, id: `district:${name}`, at: new THREE.Vector3(input.labels[i].x, 1.5, input.labels[i].z) });
    });
    container.append(labelLayer);
  }
  // The sky floats over the land at its own place; it does not move with the
  // old islands that stand beside the land.
  let skyBuilt = null;
  let skyLabels = [];
  // Smoke on: plumes replace the link lines. Off: the lines of #162 again.
  let smokeOn = true;
  let smokeFocus = null;
  function applySmoke() {
    if (!skyBuilt) return;
    const { lines, puffs, smoke } = skyBuilt;
    // Without smoke data (no plumes) the lines stay, so no link is lost.
    const smoking = smokeOn && Boolean(puffs);
    if (lines) lines.visible = !smoking;
    if (puffs) {
      puffs.visible = smoking;
      if (smoking) paintSmoke(puffs, smoke, smokeFocus);
    }
  }
  const skyHouse = input ? input.sizes.house : layout.sizes.house;
  function setSky(doc) {
    if (skyBuilt) {
      scene.remove(skyBuilt.group);
      for (const item of skyBuilt.group.children) {
        item.geometry?.dispose();
        item.material?.dispose();
      }
      for (const entry of skyBuilt.pickable) {
        const at = pickable.indexOf(entry);
        if (at >= 0) pickable.splice(at, 1);
      }
      for (const { node } of skyLabels) node.remove();
      for (const entry of labels) if (skyLabels.includes(entry)) labels.splice(labels.indexOf(entry), 1);
    }
    skyBuilt = null;
    skyLabels = [];
    const skyData = skyInput(doc, land);
    if (!skyData) return;
    const smoke = smokeInput(doc, land);
    skyBuilt = skyGroup(skyData, skyHouse, landHouses, smoke);
    skyBuilt.input = skyData;
    skyBuilt.smoke = smoke;
    scene.add(skyBuilt.group);
    applySmoke();
    pickable.push(...skyBuilt.pickable);
    const nodes = islandLabelNodes(skyData.islands, (tag) => document.createElement(tag));
    nodes.forEach((node, i) => {
      labelLayer.append(node);
      const at = skyData.islands[i];
      const entry = { node, id: `island:${at.code}`, code: at.code, at: new THREE.Vector3(at.x, at.y + at.radius * 0.5 + 1, at.z) };
      skyLabels.push(entry);
      labels.push(entry);
    });
  }
  if (!input) container.append(labelLayer);
  // The workspace is the land and the sky islands. The old "a document is an
  // island" scene is only a fallback when there is no land to draw.
  if (!input) {
    layout.islands.forEach((island, index) => {
      const built = islandGroup(island, layout.sizes);
      built.phase = index;
      built.group.position.x += dx;
      byCode.set(island.code, built);
      scene.add(built.group);
      pickable.push(...built.pickable);
    });
    for (const link of layout.bridges) {
      const span = bridge(link);
      span.position.x += dx;
      scene.add(span);
    }
  }

  setSky(sky);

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
    if (landBuilt) box.expandByObject(landBuilt.group);
    if (skyBuilt) box.expandByObject(skyBuilt.group);
    if (box.isEmpty()) box.setFromCenterAndSize(new THREE.Vector3(), new THREE.Vector3(20, 1, 20));
    const center = box.getCenter(new THREE.Vector3()).setY(0);
    const size = Math.max(box.getSize(new THREE.Vector3()).length(), 20);
    // The camera stands away from the islands, so they show above the land.
    const [toX, toZ] = overviewDirection(skyBuilt?.input.islands);
    const offset = new THREE.Vector3(toX * size * 0.75, size * 0.55, toZ * size * 0.75);
    if (instant) {
      controls.target.copy(center);
      camera.position.copy(center).add(offset);
    } else {
      flyTo(center, offset);
    }
  }
  function showIsland(code) {
    const built = byCode.get(code);
    // With a land the old document islands are not drawn: fly to the sky island.
    if (!built) {
      showSkyIsland(code);
      return;
    }
    marker.visible = false;
    const r = built.island.radius;
    flyTo(built.group.position.clone().setY(0), new THREE.Vector3(0, r * 1.3, r * 1.7));
  }
  function showSkyIsland(code) {
    const at = skyBuilt?.input.islands.find((island) => island.code === code);
    if (!at) return;
    marker.visible = false;
    flyTo(new THREE.Vector3(at.x, at.y, at.z),
      new THREE.Vector3(0, at.radius * 1.3 + 3, at.radius * 1.7 + 4));
  }
  // A click on a district name: fly to the middle of its houses.
  function focusTopic(name) {
    const focus = land ? topicFocus(land, name) : null;
    if (!focus) return;
    marker.visible = false;
    flyTo(new THREE.Vector3(focus.x, 0, focus.z),
      new THREE.Vector3(0, focus.radius * 1.2 + 6, focus.radius * 1.4 + 8));
  }
  function showLandHouse(id) {
    const house = landHouses.get(id);
    if (!house) return;
    marker.userData.built = null;
    marker.userData.offset = [house.x, house.h + 0.05, house.z];
    marker.visible = true;
    flyTo(new THREE.Vector3(house.x, 0, house.z), new THREE.Vector3(0, 5, 7));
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
    if (data.sky) return { rect, skyCode: data.codes[hit.instanceId] };
    if (data.land) return { rect, landId: data.ids[hit.instanceId] };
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
    const { rect, code, house, landId, skyCode } = pick(event);
    renderer.domElement.style.cursor = code || landId || skyCode ? 'pointer' : '';
    if (skyCode) handlers.onHover(skyCode, undefined, event.clientX - rect.left, event.clientY - rect.top);
    else if (landId) handlers.onHoverLand(landId, event.clientX - rect.left, event.clientY - rect.top);
    else handlers.onHover(code, house, event.clientX - rect.left, event.clientY - rect.top);
  });
  renderer.domElement.addEventListener('pointerleave', () => handlers.onHover());
  renderer.domElement.addEventListener('click', (event) => {
    if (down && Math.hypot(event.clientX - down.x, event.clientY - down.y) > DRAG_PX) return;
    const { code, house, landId, skyCode } = pick(event);
    if (skyCode) handlers.onSelectSkyIsland(skyCode);
    else if (landId) handlers.onSelectLandHouse(landId);
    else if (house) handlers.onSelectHouse(code, house.id);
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

  // District names: text nodes laid over the canvas, moved with the camera.
  const projected = new THREE.Vector3();
  // House labels: a fixed pool of text nodes, filled each frame with the
  // nearest houses in view, so a land of any size draws at most
  // MAX_HOUSE_LABELS labels.
  const pool = [];
  const landList = input ? [...landHouses].map(([id, at]) => ({ id, ...at })) : [];
  const texts = new Map();
  function placeHouseLabels(w, h, taken) {
    if (landList.length === 0 || !handlers.cardLabel) return;
    const project = (x, y, z) => {
      projected.set(x, y, z).project(camera);
      return {
        visible: projected.z < 1 && Math.abs(projected.x) < 1 && Math.abs(projected.y) < 1,
        sx: ((projected.x + 1) / 2) * w,
        sy: ((1 - projected.y) / 2) * h,
      };
    };
    const width = (id) => ((texts.get(id) ?? id).length + 1) * CHAR_WIDTH;
    const plan = planHouseLabels(landList, camera.position, project, { width, bounds: { w, h }, taken });
    for (let i = 0; i < MAX_HOUSE_LABELS; i++) {
      if (!pool[i]) {
        const node = document.createElement('span');
        node.className = 'scene-label scene-label-link';
        node.hidden = true;
        node.addEventListener('click', () => {
          if (node.dataset.id) handlers.onSelectLandHouse(node.dataset.id);
        });
        labelLayer.append(node);
        pool[i] = node;
      }
      const node = pool[i];
      const item = plan[i];
      if (!item) {
        node.hidden = true;
        continue;
      }
      if (node.dataset.id !== item.id) {
        node.dataset.id = item.id;
        const known = handlers.cardLabel(item.id);
        node.textContent = known ?? item.id;
        if (known !== null) texts.set(item.id, known);
      } else if (!texts.has(item.id)) {
        const known = handlers.cardLabel(item.id);
        if (known !== null) {
          texts.set(item.id, known);
          node.textContent = known;
        }
      }
      node.hidden = false;
      node.style.opacity = String(item.opacity);
      node.style.transform = `translate(${item.sx}px, ${item.sy}px) translate(-50%, -100%)`;
    }
  }
  // District and island names are placed first, by the same rule as the
  // house labels (labels.js): none covers another or leaves the view, a name
  // of the focused island wins a clash, then the nearer one. The house labels
  // then keep clear of the names that were placed.
  function placeLabels() {
    const { clientWidth: w, clientHeight: h } = container;
    const entries = [];
    for (const entry of labels) {
      projected.copy(entry.at).project(camera);
      const visible = projected.z < 1 && Math.abs(projected.x) < 1 && Math.abs(projected.y) < 1;
      entry.node.hidden = true;
      if (!visible) continue;
      entry.width ??= textWidth(entry.node.textContent);
      entries.push({
        id: entry.id,
        sx: ((projected.x + 1) / 2) * w,
        sy: ((1 - projected.y) / 2) * h,
        w: entry.width,
        depth: projected.z,
      });
    }
    const first = new Set(
      smokeFocus?.island ? [`island:${smokeFocus.island}`] : [],
    );
    const { placed, boxes } = planRegionLabels(entries, { bounds: { w, h }, first });
    const byId = new Map(labels.map((entry) => [entry.id, entry]));
    for (const item of placed) {
      const { node } = byId.get(item.id);
      node.hidden = false;
      node.style.transform = `translate(${item.sx}px, ${item.sy}px) translate(-50%, -100%)`;
    }
    placeHouseLabels(w, h, boxes);
  }

  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  renderer.setAnimationLoop((now) => {
    if (!still) {
      for (const built of byCode.values()) {
        built.group.position.y = Math.sin(now / 1600 + built.phase) * 0.3;
      }
    }
    if (marker.visible) {
      const { built, offset } = marker.userData;
      const base = built ? built.group.position : { x: 0, y: 0, z: 0 };
      marker.position.set(base.x + offset[0], base.y + offset[1], base.z + offset[2]);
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
    placeLabels();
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
    showLandHouse,
    focusTopic,
    showSkyIsland,
    setSky,
    // Focus the smoke: `{ island: code }`, `{ house: id }`, or null.
    setSmokeFocus(focus) {
      smokeFocus = focus;
      applySmoke();
    },
    setSmoke(on) {
      smokeOn = Boolean(on);
      applySmoke();
    },
  };
}
