// Smoke plumes from the houses that an island cites up to the island. It
// imports nothing, so it runs without WebGL and a test can run it with node.
// It is decoration only: it copies positions from the sky JSON (`layout --sky`,
// schema 3) and the land JSON (`layout --land`) and stores nothing. A plume is
// a row of puffs on a gentle curve; all puffs of all plumes are one buffer.

export const MAX_PLUMES = 4000;
export const MAX_PUFFS = 8;
export const MIN_PUFFS = 3;
const ROCK_DEPTH = 0.8;
const LIFT = 0.4;

export const SMOKE_NORMAL = 0.75;
export const SMOKE_BRIGHT = 1;
export const SMOKE_DIM = 0.18;

function houseTop(house) {
  return 0.5 + Math.max(house.rooms.length, 1) * 0.35;
}

// More evidence (weight: one for the citation plus one for each note that
// cites the card) gives more puffs, so the plume is thicker and darker.
export function puffsFor(weight) {
  return Math.max(MIN_PUFFS, Math.min(MAX_PUFFS, MIN_PUFFS + Math.floor(Math.log2(Math.max(weight, 1)) * 2)));
}

// Returns null when there is no sky or no land. At most MAX_PLUMES plumes are
// drawn, in the order of the data; a missing card has no house and no plume.
export function smokeInput(sky, land) {
  if (!sky || sky.schema !== 3 || sky.kind !== 'sky' || !land) return null;
  const places = new Map();
  for (const house of land.houses ?? []) places.set(house.id, house);
  const plumes = [];
  for (const island of sky.islands) {
    for (const card of island.cards) {
      if (plumes.length >= MAX_PLUMES) break;
      const house = places.get(card.id);
      if (card.missing || !house) continue;
      plumes.push({ code: island.code, id: card.id, weight: card.weight, island, house });
    }
  }
  const puffCount = plumes.map((p) => puffsFor(p.weight));
  const total = puffCount.reduce((a, b) => a + b, 0);
  const positions = new Float32Array(total * 3);
  const plumeOf = new Uint16Array(total);
  let at = 0;
  plumes.forEach((plume, index) => {
    const { island, house } = plume;
    const x1 = house.x;
    const y1 = houseTop(house) + LIFT;
    const z1 = house.z;
    const x2 = island.center[0];
    const y2 = island.height - 0.2 - island.radius * ROCK_DEPTH;
    const z2 = island.center[1];
    const n = puffCount[index];
    const length = Math.hypot(x2 - x1, z2 - z1) || 1;
    const sx = -(z2 - z1) / length;
    const sz = (x2 - x1) / length;
    for (let k = 0; k < n; k++) {
      const t = (k + 0.5) / n;
      // The curve rises faster near the house, like a rising column.
      const rise = 1 - (1 - t) ** 2;
      const sway = Math.sin(t * Math.PI) * 0.5 * Math.sin(index * 1.7 + k * 2.1);
      positions[at * 3] = x1 + (x2 - x1) * t + sx * sway;
      positions[at * 3 + 1] = y1 + (y2 - y1) * rise;
      positions[at * 3 + 2] = z1 + (z2 - z1) * t + sz * sway;
      plumeOf[at] = index;
      at += 1;
    }
  });
  return {
    asOf: sky.as_of,
    plumes: plumes.map((p, i) => ({ code: p.code, id: p.id, weight: p.weight, puffs: puffCount[i] })),
    puffCount: total,
    positions,
    plumeOf,
  };
}

// The strength (0..1) of every puff for a focus: `{ island }` or `{ house }`,
// or null for no focus. A focused plume is bright, the others are faint.
export function smokeStrength(input, focus) {
  const out = new Float32Array(input.puffCount);
  for (let i = 0; i < input.puffCount; i++) {
    const plume = input.plumes[input.plumeOf[i]];
    let level = SMOKE_NORMAL;
    if (focus?.island !== undefined || focus?.house !== undefined) {
      const hit = focus.island !== undefined ? plume.code === focus.island : plume.id === focus.house;
      level = hit ? SMOKE_BRIGHT : SMOKE_DIM;
    }
    out[i] = level;
  }
  return out;
}
