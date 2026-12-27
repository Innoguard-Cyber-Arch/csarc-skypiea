// Turns the land JSON of `layout --land` (schema 2) into the plain arrays that
// the 3D scene draws. It imports nothing, so it runs without WebGL and a
// test can run it with node. It only copies what the data says: no
// coordinate is moved, rounded, or stored. See schemas/land.schema.json.

export const HOUSE_STATES = ['stored', 'empty', 'queued', 'warning'];
export const MAX_MARKS = 5;
export const MAX_LABELS = 200;

export function houseHeight(house) {
  return 0.5 + Math.max(house.rooms.length, 1) * 0.35;
}

export function isLand(doc) {
  return Boolean(doc) && doc.schema === 2 && doc.kind === 'land';
}

// One flat triangle list for all roads: two triangles per segment, as x,z.
function roadTriangles(roads, width) {
  let count = 0;
  for (const road of roads) count += Math.max(road.points.length - 1, 0);
  const out = new Float64Array(count * 12);
  const half = width / 2;
  let at = 0;
  for (const road of roads) {
    for (let i = 1; i < road.points.length; i++) {
      const [x1, z1] = road.points[i - 1];
      const [x2, z2] = road.points[i];
      const length = Math.hypot(x2 - x1, z2 - z1) || 1;
      const nx = (-(z2 - z1) / length) * half;
      const nz = ((x2 - x1) / length) * half;
      const corners = [
        [x1 + nx, z1 + nz], [x1 - nx, z1 - nz], [x2 + nx, z2 + nz],
        [x2 + nx, z2 + nz], [x1 - nx, z1 - nz], [x2 - nx, z2 - nz],
      ];
      for (const [x, z] of corners) {
        out[at++] = x;
        out[at++] = z;
      }
    }
  }
  return out;
}

// Returns null for any document that is not a land (old data still draws as
// islands). Houses are grouped by state, in the order of the data, so that
// each state is one instanced mesh and `ids[i]` names instance i.
export function landInput(doc) {
  if (!isLand(doc)) return null;
  const groups = new Map(HOUSE_STATES.map((state) => [state, []]));
  for (const house of doc.houses) (groups.get(house.state) ?? groups.get('empty')).push(house);
  const houses = [];
  for (const [state, list] of groups) {
    if (list.length === 0) continue;
    const x = new Float64Array(list.length);
    const z = new Float64Array(list.length);
    const angle = new Float64Array(list.length);
    const height = new Float64Array(list.length);
    list.forEach((house, i) => {
      x[i] = house.x;
      z[i] = house.z;
      angle[i] = house.angle;
      height[i] = houseHeight(house);
    });
    houses.push({ state, count: list.length, x, z, angle, height, ids: list.map((h) => h.id) });
  }
  const marks = [];
  for (const house of doc.houses) {
    const n = Math.min(house.citing_notes, MAX_MARKS);
    for (let k = 0; k < n; k++) marks.push([house.x, houseHeight(house) + 0.08 + k * 0.12, house.z]);
  }
  const labels = [];
  for (const road of doc.roads) {
    const topic = doc.topics[road.topic];
    const end = road.points[road.points.length - 1];
    if (topic && end && labels.length < MAX_LABELS) {
      labels.push({ text: topic.id, x: end[0], z: end[1] });
    }
  }
  return {
    sizes: doc.sizes,
    radius: doc.radius,
    ringRoad: doc.ring_road,
    roads: roadTriangles(doc.roads, doc.sizes.road),
    houses,
    marks: Float64Array.from(marks.flat()),
    labels,
    houseCount: doc.houses.length,
  };
}

// District names go into the page as text nodes only. `create` is
// `document.createElement`; the labels come from topics.yaml, so they are data.
export function labelNodes(labels, create) {
  return labels.map((label) => {
    const node = create('span');
    node.className = 'scene-label';
    node.textContent = label.text;
    node.hidden = true;
    return node;
  });
}
