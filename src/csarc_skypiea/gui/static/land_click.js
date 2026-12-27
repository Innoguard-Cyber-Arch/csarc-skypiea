// What a click on a house of the land does: fly to the house, ask the API for
// the card, and show it in the right column. It imports no WebGL code, so a
// test can run it with node and a fake page.

import { renderDetail } from './panels.js';

export async function selectLandHouse(id, { land, scene, fetchJson = fetch, render = renderDetail }) {
  scene?.showLandHouse(id);
  const house = land?.houses.find((h) => h.id === id) ?? null;
  const response = await fetchJson(`/api/card/${encodeURIComponent(id)}`, {
    credentials: 'same-origin',
  });
  if (response.status === 404) render(null, house, id);
  else if (response.ok) render(await response.json(), house, null);
  else throw new Error(`card ${id}: HTTP ${response.status}`);
}
