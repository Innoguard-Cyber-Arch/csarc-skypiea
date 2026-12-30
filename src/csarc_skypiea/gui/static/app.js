// Entry point: load the API documents, draw the panels, and start the 3D
// scene when the browser has WebGL. Every action in the scene also works
// from the lists, so the page is usable without WebGL.

import { savedNotice } from './edit.js';
import {
  el,
  markCurrent,
  renderArchipelago,
  renderCheck,
  renderDetail,
  renderInventory,
  renderIslandNav,
  renderQueue,
  renderTownHall,
  renderWorkspace,
  showTooltip,
  STATE_LABELS,
} from './panels.js';
import { renderDocuments } from './documents.js';
import { renderLocations } from './locations.js';
import { selectLandHouse } from './land_click.js';
import { filterSky, filterTopics, houseLabelText, topicFocus } from './labels.js';
import { mountIslandFilter } from './island_filter.js';
import { markSky } from './stale.js';
import { readQuery, renderMounts, workspacesQuery } from './workspaces.js';

const state = {
  islands: null, // island list --all --json
  layout: null, // layout --all
  land: null, // layout --land of the chosen topic tree
  tree: null, // the id of the chosen topic tree, or null for the default
  sky: null, // layout --sky; null if the server has none
  smoke: true, // draw smoke plumes instead of link lines
  views: new Map(), // island show --json, by code
  check: null, // check --json
  island: null,
  house: null,
  tab: 'sources',
  filter: '',
  stateFilter: '',
  queue: null,
  inventory: null,
  replay: null, // the revision date being looked at, or null
  replayLayout: undefined, // layout --as-of document; null if not available
  scene: null,
  skyFilter: null, // the island filter of labels.js
  workspace: null, // the one write target, from /api/workspace
  topics: null, // topics --json
  stale: null, // island stale --json; null if the server has none
  draft: [], // evidence lines to start a new revision with
  makeScene: null,
};
const panel = () => document.getElementById('panel');

// The land of the chosen topic tree; the tree is the owner's choice.
// The sky floats over the land of the chosen tree, so it is asked with it.
function skyPath(asOf = null) {
  const parts = [];
  if (state.tree) parts.push(`tree=${encodeURIComponent(state.tree)}`);
  if (asOf !== null) parts.push(`as_of=${encodeURIComponent(asOf)}`);
  return `/api/sky${parts.length ? `?${parts.join('&')}` : ''}`;
}

function landPath() {
  return state.tree ? `/api/land?tree=${encodeURIComponent(state.tree)}` : '/api/land';
}

// Reads carry the chosen workspace, so every document is from that one.
function api(path) {
  const query = readQuery();
  if (!query) return path;
  return `${path}${path.includes('?') ? '&' : '?'}${query}`;
}

async function getJson(path) {
  const response = await fetch(api(path), { credentials: 'same-origin' });
  if (!response.ok) {
    throw new Error(`${path}: HTTP ${response.status} ${(await response.text()).trim()}`);
  }
  return response.json();
}

// One write request. The body names the one workspace of this page; the
// cookie goes with it. A refusal throws the reason the server gave.
async function writeRequest(endpoint, body) {
  const response = await fetch(`/api/write/${endpoint}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...body, workspace: state.workspace }),
  });
  const text = await response.text();
  let doc = null;
  try {
    doc = JSON.parse(text);
  } catch {
    doc = null;
  }
  if (!response.ok) {
    const error = new Error(doc?.error ?? `HTTP ${response.status} ${text.trim()}`);
    error.problems = doc?.problems ?? [];
    throw error;
  }
  return doc;
}

// After a save: show the files, then read everything again, so the lists,
// the panels and the scene follow the files.
async function saved(doc) {
  const notice = document.getElementById('save-notice');
  notice.replaceChildren(savedNotice(doc));
  notice.hidden = false;
  state.views.clear();
  state.check = null;
  const [islands, layout, topics, land, sky, stale] = await Promise.all([
    getJson('/api/islands'),
    getJson('/api/layout'),
    getJson('/api/topics'),
    getJson(landPath()),
    getJson(skyPath()).catch(() => null),
    getJson('/api/stale').catch(() => null),
  ]);
  Object.assign(state, { islands, layout, topics, land, sky, stale, draft: [] });
  renderIslandNav(islands, (code) => selectIsland(code).catch(showError), stale);
  if (state.makeScene) {
    state.scene?.dispose();
    state.scene = state.makeScene(layout, land);
    state.scene.setSmoke(state.smoke);
  }
  if (state.island) {
    markCurrent('#islands [data-island]', 'data-island', state.island);
    await drawTownHall();
    if (state.house) await refreshDetail(state.island, state.house);
  } else if (document.getElementById('view-title').textContent === '群島') {
    showArchipelago();
  }
}

const edit = {
  get canWrite() { return Boolean(state.workspace); },
  write: writeRequest,
  onSaved: saved,
};
const editing = () => ({ edit, topics: state.topics });

function hasWebGL() {
  try {
    const canvas = document.createElement('canvas');
    return Boolean(canvas.getContext('webgl2') || canvas.getContext('webgl'));
  } catch {
    return false;
  }
}

function islandTitle(code) {
  return state.islands.islands.find((i) => i.code === code)?.title ?? code;
}

function layoutIsland(code) {
  return state.layout.islands.find((i) => i.code === code) ?? null;
}

function houses(code) {
  return new Map((layoutIsland(code)?.houses ?? []).map((h) => [h.id, h]));
}

async function view(code) {
  if (!state.views.has(code)) {
    state.views.set(code, getJson(`/api/island/${encodeURIComponent(code)}`));
  }
  return state.views.get(code);
}

function check() {
  state.check ??= getJson('/api/check');
  return state.check;
}

function showError(error) {
  panel().replaceChildren(el('p', { className: 'notice', text: `讀取失敗：${error.message}` }));
}

function setTitle(text, showBack) {
  document.getElementById('view-title').textContent = text;
  document.getElementById('show-archipelago').hidden = !showBack;
}

function showArchipelago() {
  state.island = null;
  state.house = null;
  setTitle('群島', false);
  markCurrent('#islands [data-island]', 'data-island', null);
  markCurrent('.workspace-views [data-view]', 'data-view', null);
  renderDetail(null, null, null);
  renderArchipelago(panel(), state.islands, selectIsland);
  state.scene?.showArchipelago();
  state.scene?.setSmokeFocus(null);
}

async function drawTownHall() {
  const code = state.island;
  const [islandView, checkDoc] = await Promise.all([view(code), check()]);
  if (state.island !== code) return;
  renderTownHall(panel(), {
    view: islandView,
    houses: houses(code),
    queue: state.queue,
    inventory: state.inventory,
    check: checkDoc,
    edit,
    islands: state.islands.islands,
    tab: state.tab,
    house: state.house,
    replay: state.replay,
    replayLayout: state.replayLayout,
    stale: state.stale,
    draft: state.draft,
    knownIslands: new Set(state.islands.islands.map((i) => i.code)),
    onSelectIsland: (target) => selectIsland(target).catch(showError),
    onReplay: (date) => replay(code, date).catch(showError),
    set filter(value) { state.filter = value; },
    get filter() { return state.filter; },
    set stateFilter(value) { state.stateFilter = value; },
    get stateFilter() { return state.stateFilter; },
    onTab(tab) {
      state.tab = tab;
      drawTownHall().catch(showError);
    },
    onNewRevision(lines) {
      state.draft = lines;
      state.tab = 'revisions';
      drawTownHall().catch(showError);
    },
    onSelectHouse: (id) => selectHouse(code, id),
  });
}

// Look back at one revision. The layout of that revision comes from
// /api/layout?as_of=; until the server has it, the panel says so.
async function replay(code, date) {
  state.replay = date;
  state.replayLayout = undefined;
  if (date !== null) {
    const response = await fetch(api(`/api/layout?as_of=${encodeURIComponent(`${code}@${date}`)}`), {
      credentials: 'same-origin',
    });
    if (state.island !== code || state.replay !== date) return;
    state.replayLayout = response.ok ? await response.json() : null;
  }
  await showSky(date === null ? null : `${code}@${date}`);
  await drawTownHall();
}

// Show the sky at one revision, or the latest sky. The land does not change;
// only the islands, links, and marked houses are replaced.
async function showSky(asOf) {
  const response = await fetch(api(skyPath(asOf)), { credentials: 'same-origin' });
  if (response.ok) {
    state.sky = await response.json();
    drawSky();
  }
}

// The sky as the filter lets it be seen. A hidden island leaves the scene
// whole (its links, rings and bridges too); the land does not change.
function visibleSky(doc) {
  const shown = state.skyFilter ? filterSky(doc, state.skyFilter.filter, state.land) : doc;
  return markSky(shown, state.stale);
}
function drawSky() {
  state.skyFilter?.setTopics(filterTopics(state.sky, state.land));
  state.scene?.setSky(visibleSky(state.sky));
}

async function selectIsland(code, { fly = true } = {}) {
  if (state.island !== code) {
    if (state.replay !== null) showSky(null).catch(showError);
    state.replay = null;
    state.replayLayout = undefined;
    state.island = code;
    state.draft = [];
    state.house = null;
    state.queue = null;
    state.inventory = null;
    state.filter = '';
    state.stateFilter = '';
    renderDetail(null, null, null);
    const query = `?island=${encodeURIComponent(code)}`;
    Promise.all([getJson(`/api/queue${query}`), getJson(`/api/inventory${query}`)])
      .then(([queue, inventory]) => {
        if (state.island !== code) return;
        state.queue = queue;
        state.inventory = inventory;
        if (state.tab === 'queue' || state.tab === 'progress') drawTownHall().catch(showError);
      })
      .catch(showError);
  }
  setTitle(islandTitle(code), true);
  markCurrent('#islands [data-island]', 'data-island', code);
  markCurrent('.workspace-views [data-view]', 'data-view', null);
  if (fly) state.scene?.showIsland(code);
  state.scene?.setSmokeFocus({ island: code });
  await drawTownHall();
}

async function selectHouse(code, id) {
  if (state.island !== code) await selectIsland(code, { fly: false });
  state.house = id;
  markCurrent('#panel [data-house]', 'data-house', id);
  state.scene?.showHouse(code, id);
  await refreshDetail(code, id);
}

async function refreshDetail(code, id) {
  const house = houses(code).get(id) ?? null;
  const response = await fetch(api(`/api/card/${encodeURIComponent(id)}`), { credentials: 'same-origin' });
  if (state.house !== id) return;
  if (response.status === 404) {
    renderDetail(null, house, id);
    return;
  }
  if (!response.ok) throw new Error(`card ${id}: HTTP ${response.status}`);
  renderDetail(await response.json(), house, null, editing());
}

async function showWorkspaceView(kind) {
  state.island = null;
  state.house = null;
  markCurrent('#islands [data-island]', 'data-island', null);
  markCurrent('.workspace-views [data-view]', 'data-view', kind);
  renderDetail(null, null, null);
  const titles = { inventory: '全部來源', queue: '佇列', check: '檢查', documents: '文獻', locations: '位置' };
  setTitle(titles[kind], true);
  panel().replaceChildren(el('p', { className: 'empty', text: '讀取中' }));
  const selectCard = (id) => showCard(id);
  if (kind === 'documents') {
    panel().replaceChildren(renderDocuments(() => { state.queue = null; state.inventory = null; }));
    return;
  }
  if (kind === 'locations') {
    panel().replaceChildren(renderLocations());
    return;
  }
  let body;
  if (kind === 'inventory') body = renderInventory(await getJson('/api/inventory'), selectCard);
  else if (kind === 'queue') body = renderQueue(await getJson('/api/queue'), selectCard);
  else body = renderCheck(await check());
  panel().replaceChildren(body);
}

// A card outside the island view: show its detail only.
async function showCard(id) {
  const response = await fetch(api(`/api/card/${encodeURIComponent(id)}`), { credentials: 'same-origin' });
  if (response.status === 404) renderDetail(null, null, id);
  else if (response.ok) renderDetail(await response.json(), null, null, editing());
}

function setListOnly(listOnly) {
  document.getElementById('scene').hidden = listOnly;
  const toggle = document.getElementById('toggle-view');
  toggle.textContent = listOnly ? '顯示場景' : '只看清單';
  toggle.setAttribute('aria-pressed', String(listOnly));
}

async function hoverText(code, house) {
  if (!code) return '';
  if (!house) return islandTitle(code);
  const card = (await view(code)).cards.find((c) => c.id === house.id);
  const title = card?.title ?? `${house.id}（找不到來源卡）`;
  return `${title}（${STATE_LABELS[house.state] ?? house.state}）`;
}

// The mounted workspaces and the topic tree. A change reloads the page, so
// every panel and the scene start again from the chosen workspace; the
// choice is kept for the tab, never on the server.
async function showMounts() {
  let treeError = '';
  const land = async (tree) => {
    state.tree = tree;
    const response = await fetch(landPath(), { credentials: 'same-origin' });
    if (response.ok) {
      state.land = await response.json();
      return;
    }
    state.land = null;
    treeError = response.status === 403
      ? (await response.json()).error
      : `主題樹讀取失敗：HTTP ${response.status}`;
  };
  const query = workspacesQuery();
  let response = await fetch(`/api/workspaces${query ? `?${query}` : ''}`, { credentials: 'same-origin' });
  if (!response.ok) {
    // A refused tree: show why, then show the default tree.
    treeError = response.status === 403 ? (await response.json()).error : '';
    sessionStorage.removeItem('skypiea.tree');
    response = await fetch(`/api/workspaces${choiceQuery()}`, { credentials: 'same-origin' });
  }
  const doc = await response.json();
  await land(doc.active_tree?.id ?? null);
  // A write goes to the one chosen workspace; none chosen, no write.
  state.workspace = doc.write.writable ? doc.write.target : null;
  renderMounts(doc, {
    onChange: () => location.reload(),
    onTree: () => changeTree().catch(showError),
    treeError,
  });
}

// A new topic tree: read its land, build the scene again from it and draw the
// sky over it, so the links end at the new places. Nothing is moved or kept:
// every place comes from the data of the chosen tree.
async function changeTree() {
  await showMounts();
  cardLabels.clear();
  if (!state.makeScene) return;
  state.scene?.dispose();
  state.scene = state.makeScene(state.layout, state.land);
  // The islands are placed over the land: ask for the sky of the new tree.
  state.replay = null;
  await showSky(null);
  if (state.island) state.scene.showIsland(state.island);
}

function choiceQuery() {
  const query = workspacesQuery();
  return query ? `?${query}` : '';
}

// The cards of the land belong to the workspace that owns the chosen tree.
const landFetch = (path, options) => fetch(
  `${path}?workspace=${encodeURIComponent(state.land.workspace)}`, options,
);

const landHouseState = (id) => state.land.houses.find((h) => h.id === id)?.state;

async function landText(id) {
  const response = await landFetch(`/api/card/${encodeURIComponent(id)}`, { credentials: 'same-origin' });
  const title = response.ok ? (await response.json()).title ?? id : id;
  const label = STATE_LABELS[landHouseState(id)] ?? landHouseState(id) ?? '';
  return label ? `${title}（${label}）` : title;
}

// House labels come from the card API, one request per card, only for the
// houses the scene asks about (near and in view). Returns null until known.
const cardLabels = new Map();
function cardLabel(id) {
  if (cardLabels.has(id)) return cardLabels.get(id);
  cardLabels.set(id, null);
  landFetch(`/api/card/${encodeURIComponent(id)}`, { credentials: 'same-origin' })
    .then((response) => (response.ok ? response.json() : null))
    .then((card) => cardLabels.set(id, houseLabelText(card, id)))
    .catch(() => cardLabels.delete(id));
  return null;
}

// A click on a district name: fly there and show the district on the right.
function focusTopic(name) {
  state.scene?.focusTopic(name);
  const focus = state.land?.topics ? topicFocus(state.land, name) : null;
  const pane = document.getElementById('detail');
  pane.replaceChildren(
    el('h2', { text: '詳細資料' }),
    el('h3', { text: name }),
    el('p', { text: focus ? `街區：${focus.houses} 張卡` : '街區' }));
}

async function main() {
  await showMounts();
  const [workspaceDoc, islands, layout, topics, sky, stale] = await Promise.all([
    getJson('/api/workspace'),
    getJson('/api/islands'),
    getJson('/api/layout'),
    getJson('/api/topics'),
    getJson(skyPath()).catch(() => null),
    getJson('/api/stale').catch(() => null),
  ]);
  const land = state.land;
  Object.assign(state, { islands, layout, topics, sky, stale });
  renderWorkspace(workspaceDoc);
  state.skyFilter = mountIslandFilter(document.getElementById('island-filter'), drawSky);
  state.skyFilter.setTopics(filterTopics(state.sky, state.land));
  renderIslandNav(islands, (code) => selectIsland(code).catch(showError), stale);
  for (const button of document.querySelectorAll('.workspace-views [data-view]')) {
    button.addEventListener('click', () => showWorkspaceView(button.dataset.view).catch(showError));
  }
  document.getElementById('show-archipelago').addEventListener('click', showArchipelago);
  showArchipelago();

  if (!hasWebGL()) {
    document.getElementById('toggle-view').hidden = true;
    document.getElementById('no-webgl').hidden = false;
    setListOnly(true);
    return;
  }
  const { createScene } = await import('./scene.js');
  let hovered = 0;
  state.makeScene = (doc, landDoc) => createScene(document.getElementById('scene'), doc, {
    onHover(code, house, x, y) {
      const ticket = ++hovered;
      hoverText(code, house).then((text) => {
        if (ticket === hovered) showTooltip(text, x, y);
      }).catch(() => showTooltip('', 0, 0));
    },
    onSelectIsland: (code) => selectIsland(code).catch(showError),
    onSelectHouse: (code, id) => selectHouse(code, id).catch(showError),
    onSelectSkyIsland(code) {
      selectIsland(code, { fly: false })
        .then(() => state.scene?.showSkyIsland(code))
        .catch(showError);
    },
    onHoverLand(id, x, y) {
      const ticket = ++hovered;
      landText(id).then((text) => {
        if (ticket === hovered) showTooltip(text, x, y);
      }).catch(() => showTooltip('', 0, 0));
    },
    cardLabel: (id) => cardLabel(id),
    onFocusTopic: (name) => focusTopic(name),
    onSelectLandHouse(id) {
      state.scene?.setSmokeFocus({ house: id });
      selectLandHouse(id, { land: state.land, scene: state.scene, fetchJson: landFetch }).catch(showError);
    },
  }, landDoc, visibleSky(state.sky));
  state.scene = state.makeScene(layout, land);
  // The smoke switch: off brings back the plain link lines of the sky.
  const smokeButton = document.getElementById('toggle-smoke');
  smokeButton.hidden = false;
  smokeButton.addEventListener('click', () => {
    state.smoke = !state.smoke;
    smokeButton.setAttribute('aria-pressed', String(state.smoke));
    smokeButton.textContent = state.smoke ? '關閉煙霧' : '開啟煙霧';
    state.scene?.setSmoke(state.smoke);
  });
  let listOnly = false;
  document.getElementById('toggle-view').addEventListener('click', () => {
    listOnly = !listOnly;
    setListOnly(listOnly);
  });
  setListOnly(false);
}

main().catch((error) => {
  const message = document.createElement('p');
  message.className = 'notice';
  message.textContent = `GUI 載入失敗：${error.message}。請重新啟動 csarc-skypiea gui。`;
  document.getElementById('center').append(message);
});
