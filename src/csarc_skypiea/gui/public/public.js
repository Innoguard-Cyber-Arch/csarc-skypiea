// The read-only demo of the public tier. It loads the exported static JSON next to this
// page and shows it; there is no write control and no server call. Every text
// from the data goes into a text node (textContent), never into markup, so a
// label with "<script>" shows as text and cannot run. This file imports
// nothing, so a test can run it with node and a small fake document.

export const DATA = 'data';
const SVG = 'http://www.w3.org/2000/svg';

export const TEXT = {
  demo: '唯讀 demo',
  generated: '資料產生日期：',
  login: '完整內容在登入服務',
  needsLogin: '原文在登入服務',
  missing: '找不到資料：',
  islands: '島',
  cards: '文獻',
  claims: '主張',
  notes: '筆記',
  versions: '版本',
  original: '原文：',
};

// The file name of an ID such as "w:name", as the export writes it.
export const part = (id) => String(id).replace(':', '_');

// Only a plain web link is a link; anything else stays text.
export function safeLink(url) {
  return typeof url === 'string' && /^https?:\/\/[^\s]+$/i.test(url) ? url : null;
}

// Build an element; `text` becomes one text node, never markup.
export function el(doc, tag, options = {}, children = []) {
  const svg = options.svg === true;
  const node = svg ? doc.createElementNS(SVG, tag) : doc.createElement(tag);
  for (const [name, value] of Object.entries(options.attrs ?? {})) {
    node.setAttribute(name, String(value));
  }
  if (options.className) node.setAttribute('class', options.className);
  if (options.text !== undefined) node.append(doc.createTextNode(String(options.text)));
  for (const child of children) if (child) node.append(child);
  return node;
}

// Read one static JSON file. A missing or unreadable file is an error with a
// clear message; nothing else is tried.
export async function loadJson(fetchFn, path) {
  let response;
  try {
    response = await fetchFn(`${DATA}/${path}`);
  } catch {
    throw new Error(`${TEXT.missing}${DATA}/${path}`);
  }
  if (!response.ok) throw new Error(`${TEXT.missing}${DATA}/${path}`);
  try {
    return await response.json();
  } catch {
    throw new Error(`${TEXT.missing}${DATA}/${path}`);
  }
}

export async function loadAll(fetchFn) {
  const index = await loadJson(fetchFn, 'index.json');
  const [land, sky] = await Promise.all([loadJson(fetchFn, 'land.json'), loadJson(fetchFn, 'sky.json')]);
  return { index, land, sky };
}

export function header(doc, index) {
  const date = index && typeof index.generated === 'string' ? index.generated : '-';
  return {
    mark: TEXT.demo,
    generated: `${TEXT.generated}${date}`,
    login: TEXT.login,
  };
}

// The map: roads, houses and islands as SVG; every name is a <title> text.
export function renderMap(doc, land, sky, onCard, onIsland) {
  // Islands float over the rim, so the view reaches the farthest one too.
  const reach = (sky.islands ?? []).map(
    (i) => Math.hypot(i.center[0], i.center[1]) + Number(i.radius || 0),
  );
  const r = Math.max(Number(land.radius) || 10, ...reach);
  const svg = el(doc, 'svg', { svg: true, attrs: { viewBox: `${-r} ${-r} ${2 * r} ${2 * r}`, role: 'img' } });
  for (const road of land.roads ?? []) {
    const points = (road.points ?? []).map((p) => `${p[0]},${p[1]}`).join(' ');
    svg.append(el(doc, 'polyline', { svg: true, className: 'road', attrs: { points, 'stroke-width': 0.2 } }));
  }
  for (const house of land.houses ?? []) {
    const node = el(doc, 'circle', {
      svg: true,
      className: 'house',
      attrs: { cx: house.x, cy: house.z, r: 0.6, tabindex: 0, 'stroke-width': 0.1 },
    }, [el(doc, 'title', { svg: true, text: house.id })]);
    node.addEventListener('click', () => onCard(house.id));
    svg.append(node);
  }
  for (const island of sky.islands ?? []) {
    const node = el(doc, 'circle', {
      svg: true,
      className: 'island',
      attrs: { cx: island.center[0], cy: island.center[1], r: island.radius, tabindex: 0, 'stroke-width': 0.15 },
    }, [el(doc, 'title', { svg: true, text: island.code })]);
    node.addEventListener('click', () => onIsland(island.code));
    svg.append(node);
  }
  return svg;
}

function listButton(doc, text, onClick) {
  const button = el(doc, 'button', { className: 'row', text, attrs: { type: 'button' } });
  button.addEventListener('click', onClick);
  return el(doc, 'li', {}, [button]);
}

export function renderList(doc, index, onCard, onIsland) {
  const islands = (index.islands ?? []).map((i) => listButton(doc, `${i.code}　${i.title}`, () => onIsland(i.code)));
  const cards = (index.cards ?? []).map((id) => listButton(doc, id, () => onCard(id)));
  return [
    el(doc, 'h2', { text: TEXT.islands }),
    el(doc, 'ul', {}, islands),
    el(doc, 'h2', { text: TEXT.cards }),
    el(doc, 'ul', {}, cards),
  ];
}

function line(doc, text) {
  return el(doc, 'p', { text });
}

// An original with a public basis shows its link; any other shows only that
// login is needed: no link, no file name, no hash.
export function renderVersion(doc, version) {
  const parts = [el(doc, 'strong', { text: `${version.id}` }), doc.createTextNode(` ${version.label ?? ''} `)];
  const original = version.original;
  if (original) {
    const href = safeLink(original.link);
    parts.push(doc.createTextNode(TEXT.original));
    parts.push(href
      ? el(doc, 'a', { text: href, attrs: { href, rel: 'noopener noreferrer' } })
      : doc.createTextNode('-'));
  } else {
    parts.push(el(doc, 'span', { className: 'needs-login', text: `${TEXT.original}${TEXT.needsLogin}` }));
  }
  return el(doc, 'li', {}, parts);
}

export function renderCard(doc, card) {
  const authors = (card.authors ?? []).join(', ');
  return [
    el(doc, 'h2', { text: card.id }),
    el(doc, 'h3', { text: card.title ?? card.id }),
    line(doc, [authors, card.year ?? ''].filter((p) => p !== '').join(' ')),
    el(doc, 'h2', { text: TEXT.versions }),
    el(doc, 'ul', {}, (card.versions ?? []).map((v) => renderVersion(doc, v))),
  ];
}

export function renderIsland(doc, island, onNote) {
  const claims = (island.claims ?? []).map((c) => el(doc, 'li', { text: `${c.status}：${c.text}` }));
  const notes = (island.notes ?? []).map((path) => listButton(doc, path, () => onNote(path)));
  return [
    el(doc, 'h2', { text: island.code }),
    el(doc, 'h3', { text: island.title }),
    line(doc, island.question ?? ''),
    el(doc, 'h2', { text: TEXT.claims }),
    el(doc, 'ul', {}, claims),
    el(doc, 'h2', { text: TEXT.notes }),
    el(doc, 'ul', {}, notes),
  ];
}

export function renderNote(doc, note) {
  return [el(doc, 'h2', { text: note.path }), el(doc, 'pre', { text: note.text ?? '' })];
}

function fill(node, children) {
  node.replaceChildren(...children);
}

export async function start(doc, fetchFn) {
  const errorBox = doc.getElementById('error');
  const detail = doc.getElementById('detail');
  const show = async (path, render) => {
    try {
      fill(detail, render(await loadJson(fetchFn, path)));
      errorBox.hidden = true;
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    }
  };
  const onNote = (path) => show(`notes/${path}.json`, (n) => renderNote(doc, n));
  const onCard = (id) => show(`cards/${part(id)}.json`, (c) => renderCard(doc, c));
  const onIsland = (code) => show(`islands/${part(code)}.json`, (i) => renderIsland(doc, i, onNote));
  try {
    const { index, land, sky } = await loadAll(fetchFn);
    const head = header(doc, index);
    doc.getElementById('mark').textContent = head.mark;
    doc.getElementById('generated').textContent = head.generated;
    doc.getElementById('login-note').textContent = head.login;
    fill(doc.getElementById('list'), renderList(doc, index, onCard, onIsland));
    fill(doc.getElementById('map'), [renderMap(doc, land, sky, onCard, onIsland)]);
  } catch (error) {
    doc.getElementById('mark').textContent = TEXT.demo;
    doc.getElementById('login-note').textContent = TEXT.login;
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  }
}

// The login front end (gui/login) imports this file for its helpers; it
// marks its page, and then this file does not start the demo.
if (typeof document !== 'undefined' && document.documentElement?.dataset?.page !== 'login') {
  start(document, (path) => fetch(path));
}
