// Turns the sky JSON of `layout --sky` (schema 3) and the land JSON of
// `layout --land` into the plain arrays that the 3D scene draws. It imports
// nothing, so it runs without WebGL and a test can run it with node. It only
// copies what the data says: no coordinate is moved or stored. The land is not
// read for anything but the place of each cited house. See
// schemas/sky.schema.json.

export const MAX_LINKS = 20000;
export const MAX_ISLANDS = 500;
export const BRIDGE_WIDTH = 0.6;
const LINK_LIFT = 0.4;

export function isSky(doc) {
  return Boolean(doc) && doc.schema === 3 && doc.kind === 'sky';
}

function houseTop(house) {
  return 0.5 + Math.max(house.rooms.length, 1) * 0.35;
}

// A flat ribbon between two points that may differ in height: two triangles,
// as x,y,z, with the width taken across the ground plane.
function ribbon(out, at, from, to, width) {
  const [x1, y1, z1] = from;
  const [x2, y2, z2] = to;
  const length = Math.hypot(x2 - x1, z2 - z1) || 1;
  const nx = (-(z2 - z1) / length) * (width / 2);
  const nz = ((x2 - x1) / length) * (width / 2);
  const corners = [
    [x1 + nx, y1, z1 + nz], [x1 - nx, y1, z1 - nz], [x2 + nx, y2, z2 + nz],
    [x2 + nx, y2, z2 + nz], [x1 - nx, y1, z1 - nz], [x2 - nx, y2, z2 - nz],
  ];
  for (const [x, y, z] of corners) {
    out[at++] = x;
    out[at++] = y;
    out[at++] = z;
  }
  return at;
}

// Returns null for any document that is not a sky. Each list is bounded: at
// most MAX_ISLANDS islands and MAX_LINKS links are drawn, in the order of the
// data. All links are one buffer of line segments, all bridges one buffer of
// triangles, so the number of islands does not change the number of draw calls.
export function skyInput(sky, land) {
  if (!isSky(sky)) return null;
  const places = new Map();
  for (const house of land?.houses ?? []) places.set(house.id, house);
  const drawn = sky.islands.slice(0, MAX_ISLANDS);
  const height = new Map(drawn.map((island) => [island.code, island.height]));

  const islands = drawn.map((island) => ({
    code: island.code,
    label: island.label,
    status: island.status,
    anchored: island.anchored,
    x: island.center[0],
    y: island.height,
    z: island.center[1],
    radius: island.radius,
  }));

  const linkList = [];
  const cited = new Set();
  let missing = 0;
  for (const island of drawn) {
    for (const card of island.cards) {
      const house = places.get(card.id);
      if (card.missing || !house) {
        missing += 1;
        continue;
      }
      cited.add(card.id);
      if (linkList.length < MAX_LINKS * 6) {
        linkList.push(
          island.center[0], island.height, island.center[1],
          house.x, houseTop(house) + LINK_LIFT, house.z);
      }
    }
  }

  const bridgeList = [];
  const spans = sky.bridges.filter((b) => height.has(b.newer) && height.has(b.older));
  const bridges = new Float32Array(spans.length * 18);
  let at = 0;
  spans.forEach((bridge) => {
    const from = [bridge.from[0], height.get(bridge.newer), bridge.from[1]];
    const to = [bridge.to[0], height.get(bridge.older), bridge.to[1]];
    at = ribbon(bridges, at, from, to, BRIDGE_WIDTH);
    bridgeList.push({ newer: bridge.newer, older: bridge.older });
  });

  return {
    asOf: sky.as_of,
    islands,
    links: Float32Array.from(linkList),
    linkCount: linkList.length / 6,
    bridges,
    bridgeList,
    // The houses that some island cites at this state. The scene marks them.
    cited: [...cited].sort(),
    missing,
  };
}

// Island names go into the page as text nodes only. `create` is
// `document.createElement`; the code is data from island.yaml names.
export function islandLabelNodes(islands, create) {
  return islands.map((island) => {
    const node = create('span');
    node.className = 'scene-label';
    node.textContent = island.label ?? island.code;
    node.hidden = true;
    return node;
  });
}

// The direction, on the ground plane, from the middle of the land to the
// default camera. The camera stands on the side away from the islands, so
// every island is behind the land and shows above it, never in front of it.
// The default is +z. When the islands fill every side (no half-plane holds
// them all) or there are none, the default stays. Otherwise the direction
// that puts the most forward island furthest behind the land is taken; among
// equal ones, the nearest the default.
export const DEFAULT_VIEW = [0, 1];
const VIEW_STEPS = 72;

export function overviewDirection(islands) {
  const spots = [];
  for (const island of islands ?? []) {
    const length = Math.hypot(island.x, island.z);
    if (length > 1e-6) spots.push([island.x / length, island.z / length]);
  }
  if (!spots.length) return DEFAULT_VIEW;
  let best = null;
  let bestScore = Infinity;
  for (let step = 0; step < VIEW_STEPS; step++) {
    // Walk outward from the default: 0, +1, -1, +2, -2, ...
    const turn = step % 2 ? (step + 1) / 2 : -step / 2;
    const angle = Math.PI / 2 + (turn * 2 * Math.PI) / VIEW_STEPS;
    const dir = turn === 0 ? DEFAULT_VIEW : [Math.cos(angle), Math.sin(angle)];
    // How far in front of the land the most forward island stands.
    const front = Math.max(...spots.map(([x, z]) => x * dir[0] + z * dir[1]));
    if (front < bestScore - 1e-9) {
      best = dir;
      bestScore = front;
    }
  }
  return bestScore < 0 ? best : DEFAULT_VIEW;
}
