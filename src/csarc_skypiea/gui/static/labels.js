// Which labels the land shows, and which islands the sky shows. It imports
// nothing, so it runs without WebGL and a test can run it with node. The
// functions only decide; the scene draws the result as text nodes.

export const NEAR = 28; // houses farther than this get no label
export const FADE = 14; // the labels fade in over this much distance
export const MAX_HOUSE_LABELS = 40;
// A label is about 19px tall in the page (11px text, 1px padding, line gap).
export const LABEL_HEIGHT = 20;
export const CHAR_WIDTH = 8;
export const MAX_TITLE = 24;

// 0 at `near` and beyond, 1 at `near - fade` and closer, linear between.
export function labelOpacity(dist, near = NEAR, fade = FADE) {
  if (!(dist < near)) return 0;
  if (dist <= near - fade) return 1;
  return (near - dist) / fade;
}

// The house label: first author, year, and a short title. Any field may be
// missing; the result is plain text for a text node.
export function houseLabelText(card, id) {
  if (!card) return id;
  const title = String(card.title ?? '');
  const short = title.length > MAX_TITLE ? `${title.slice(0, MAX_TITLE - 1)}…` : title;
  const first = Array.isArray(card.authors) && card.authors.length ? String(card.authors[0]) : '';
  const parts = [first, card.year ?? '', short].map(String).filter((part) => part !== '');
  return parts.length ? parts.join(' ') : id;
}

// The pixel width of a label's text: a guess from the characters, so no
// layout is read. Wide characters (CJK) count as twice a narrow one, and the
// padding of the label is added.
export function textWidth(text) {
  let width = 10;
  for (const char of String(text)) width += char.codePointAt(0) > 0x2e7f ? 12 : 7;
  return width;
}

export function boxesOverlap(a, b) {
  return a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
}

// The one rule every label follows: no label covers another and none leaves
// the view. `items` are { id, sx, sy, w } in the order of importance; a label
// is anchored at its bottom middle (sx, sy). `options.bounds` is { w, h }
// of the view: a label near the edge moves inward, and one wider than the
// view is dropped rather than cut. `options.taken` are boxes (from an earlier
// call) that this call must not cover; `options.max` limits how many are
// placed. Returns { placed, boxes }: the labels to show with their final
// (sx, sy), and the boxes they take.
export function placeLabelBoxes(items, options = {}) {
  const { bounds = null, taken = [], max = Infinity } = options;
  const boxes = [...taken];
  const placed = [];
  for (const item of items) {
    if (placed.length >= max) break;
    let { sx, sy } = item;
    if (bounds) {
      if (item.w > bounds.w) continue;
      sx = Math.min(Math.max(sx, item.w / 2), bounds.w - item.w / 2);
      sy = Math.min(Math.max(sy, LABEL_HEIGHT), bounds.h);
    }
    const box = [sx - item.w / 2, sy - LABEL_HEIGHT, sx + item.w / 2, sy];
    if (boxes.some((other) => boxesOverlap(box, other))) continue;
    boxes.push(box);
    placed.push({ id: item.id, sx, sy });
  }
  return { placed, boxes: boxes.slice(taken.length) };
}

// The names of districts and islands. `entries` are { id, sx, sy, w, depth }
// for the names in view; the ones in `first` (a Set of ids) win a clash, then
// the nearer to the camera (smaller depth), then the smaller id, so the
// result does not flicker. Same rule and result as placeLabelBoxes.
export function planRegionLabels(entries, options = {}) {
  const first = options.first ?? new Set();
  const order = [...entries].sort(
    (a, b) =>
      Number(first.has(b.id)) - Number(first.has(a.id)) ||
      a.depth - b.depth ||
      (a.id < b.id ? -1 : a.id > b.id ? 1 : 0),
  );
  return placeLabelBoxes(order, options);
}

// Picks the houses to label. `houses` are { id, x, z, h }; `camera` is
// { x, y, z }; `project(x, y, z)` gives { sx, sy, visible } in pixels. Only the
// houses in view and within `near` are looked at, nearest first, and a label
// that would cover an earlier one is dropped, so the result is never longer
// than `max` and never overlaps. `width(id)` is the pixel width of its text.
// `options.bounds` and `options.taken` are as in placeLabelBoxes, so house
// labels also stay clear of the district and island names placed before them.
export function planHouseLabels(houses, camera, project, options = {}) {
  const near = options.near ?? NEAR;
  const max = options.max ?? MAX_HOUSE_LABELS;
  const width = options.width ?? (() => 18 * CHAR_WIDTH);
  const found = [];
  for (const house of houses) {
    const dx = house.x - camera.x;
    const dy = house.h - camera.y;
    const dz = house.z - camera.z;
    const dist = Math.hypot(dx, dy, dz);
    if (dist >= near) continue;
    const at = project(house.x, house.h + 0.3, house.z);
    if (!at.visible) continue;
    found.push({ id: house.id, dist, sx: at.sx, sy: at.sy });
  }
  found.sort((a, b) => a.dist - b.dist || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const items = found.map((item) => ({ id: item.id, sx: item.sx, sy: item.sy, w: width(item.id) }));
  const { placed } = placeLabelBoxes(items, { max, bounds: options.bounds, taken: options.taken });
  const dists = new Map(found.map((item) => [item.id, item.dist]));
  return placed.map((item) => ({ ...item, opacity: labelOpacity(dists.get(item.id), near) }));
}

export const ISLAND_STATUSES = ['active', 'concluded', 'archived'];
export const ISLAND_KINDS = ['once', 'long'];

// The filter starts with every status and kind shown and no topic chosen.
export function defaultFilter() {
  return { statuses: new Set(ISLAND_STATUSES), kinds: new Set(ISLAND_KINDS), topic: '' };
}

// The topic ids that an island cites: the topic of each card it stands on,
// from the land. Cards that are missing or unclassified add nothing.
export function islandTopics(island, land) {
  const topicOf = new Map((land?.houses ?? []).map((h) => [h.id, h.topic]));
  const ids = new Set();
  for (const card of island.cards ?? []) {
    const index = topicOf.get(card.id);
    const topic = index === null || index === undefined ? null : land.topics[index];
    if (topic) ids.add(topic.id);
  }
  return ids;
}

export function islandVisible(island, filter, land) {
  if (!filter.statuses.has(island.status)) return false;
  if (!filter.kinds.has(island.kind)) return false;
  if (filter.topic && !islandTopics(island, land).has(filter.topic)) return false;
  return true;
}

// The sky document with the hidden islands taken out, and the bridges that
// touch them. Everything drawn from the result (islands, links, bridges,
// rings, names) follows, so a hidden island leaves nothing behind. The land
// is not read except for the topics of cited cards, and is never changed.
export function filterSky(sky, filter, land) {
  if (!sky || !Array.isArray(sky.islands)) return sky;
  const islands = sky.islands.filter((island) => islandVisible(island, filter, land));
  const codes = new Set(islands.map((island) => island.code));
  const bridges = (sky.bridges ?? []).filter((b) => codes.has(b.newer) && codes.has(b.older));
  return { ...sky, islands, bridges };
}

// The topics a filter can pick: the ones some island cites, sorted.
export function filterTopics(sky, land) {
  const all = new Set();
  for (const island of sky?.islands ?? []) {
    for (const id of islandTopics(island, land)) all.add(id);
  }
  return [...all].sort();
}

// The point a click on a district name flies to: the middle of its houses, or
// the end of its road when it has none. Returns { x, z, radius } or null.
export function topicFocus(land, name) {
  const index = land.topics.findIndex((t) => t.id === name);
  if (index < 0) return null;
  const spots = land.houses.filter((h) => h.topic === index).map((h) => [h.x, h.z]);
  if (spots.length === 0) {
    const road = land.roads.find((r) => r.topic === index);
    const end = road?.points[road.points.length - 1];
    if (end) spots.push(end);
  }
  if (spots.length === 0) return null;
  const x = spots.reduce((sum, p) => sum + p[0], 0) / spots.length;
  const z = spots.reduce((sum, p) => sum + p[1], 0) / spots.length;
  const radius = Math.max(...spots.map((p) => Math.hypot(p[0] - x, p[1] - z)), 4);
  return { x, z, radius, houses: land.houses.filter((h) => h.topic === index).length };
}
