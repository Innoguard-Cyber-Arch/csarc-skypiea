// The read-only front end of the login service. It only reads: every call is
// a GET to a path of the service, and nothing is written, stored or kept
// between visits (no cookie, no local storage; the chosen workspace lives in
// this page only). It draws what the server answered and nothing else, so a
// hidden island, card or note leaves no gap, no count and no word here: the
// server never sent it. Every text goes into a text node, never into markup.
//
// The element builder comes from the public demo (../public/public.js, served
// next to this file). The data differs: the demo reads exported files, this
// reads the answers of the service.

import { el } from './public.js';

export const TEXT = {
  signedIn: '登入身分：',
  roles: '角色：',
  ceiling: '可見等級上限：',
  stale: '內容可能已過期：自動更新沒有成功，畫面是上一次讀到的內容。',
  islands: '島',
  cards: '文獻',
  notes: '筆記',
  versions: '版本',
  original: '原文',
  bytes: '位元組',
  citedBy: '被這些筆記引用',
  claims: '主張',
  sources: '引用的來源',
  question: '問題：',
  conclusion: '結論：',
  classification: '分級：',
  signIn: '沒有登入或沒有權限。請從登入入口進入。',
  none: '找不到這份內容。',
  later: '服務暫時讀不到內容，請稍後再試。',
  slow: '要求太頻繁，請等幾秒再試。',
  failed: '讀取失敗。',
};

// Which message a status gets. The text the server sent is never shown.
export function failure(status, retryAfter) {
  if (status === 401 || status === 403) return TEXT.signIn;
  if (status === 404) return TEXT.none;
  if (status === 429) {
    const wait = Number(retryAfter);
    return Number.isFinite(wait) && wait > 0 ? `${TEXT.slow}（${wait} 秒）` : TEXT.slow;
  }
  if (status === 503) return TEXT.later;
  return TEXT.failed;
}

// One GET. A refused or failed answer is an error with one fixed message.
export async function getJson(fetchFn, path) {
  let response;
  try {
    response = await fetchFn(path, { method: 'GET', credentials: 'same-origin' });
  } catch {
    throw new Error(TEXT.failed);
  }
  if (!response.ok) {
    throw new Error(failure(response.status, response.headers?.get?.('Retry-After')));
  }
  try {
    return await response.json();
  } catch {
    throw new Error(TEXT.failed);
  }
}

// The paths this page may read. A name from the data is always one segment.
const segment = (value) => encodeURIComponent(String(value));
export const paths = {
  me: () => '/api/me',
  workspaces: () => '/api/workspaces',
  layout: (w) => `/api/w/${segment(w)}/layout`,
  cards: (w) => `/api/w/${segment(w)}/cards`,
  notes: (w) => `/api/w/${segment(w)}/notes`,
  islands: (w) => `/api/w/${segment(w)}/islands`,
  card: (w, id) => `/api/w/${segment(w)}/card/${segment(id)}`,
  original: (w, hex) => `/api/w/${segment(w)}/original/${hex}`,
  island: (w, code) => `/api/w/${segment(w)}/island/${segment(code)}`,
  // A note path has folders; each part is one encoded segment.
  note: (w, path) => `/api/w/${segment(w)}/note/${String(path).split('/').map(segment).join('/')}`,
};

// A heading with its list; nothing at all when the list is empty.
function section(doc, title, items) {
  if (items.length === 0) return [];
  return [el(doc, 'h2', { text: title }), el(doc, 'ul', {}, items)];
}

function row(doc, text, onClick) {
  const button = el(doc, 'button', { className: 'row', text, attrs: { type: 'button' } });
  button.addEventListener('click', onClick);
  return el(doc, 'li', {}, [button]);
}

// Who is signed in, with the roles and the ceiling of the chosen workspace.
export function renderWho(doc, me, ceiling) {
  const roles = (me.roles ?? []).join('、');
  const parts = [`${TEXT.signedIn}${me.user ?? ''}`, `${TEXT.roles}${roles}`];
  if (ceiling) parts.push(`${TEXT.ceiling}${ceiling}`);
  return parts.join('　');
}

// The warning shows only when the server says the content may be old.
export function staleText(stale) {
  return stale === true ? TEXT.stale : '';
}

export function renderList(doc, lists, on) {
  const islands = (lists.islands ?? []).map((i) => row(doc, `${i.code}　${i.title}`, () => on.island(i.code)));
  const cards = (lists.cards ?? []).map((c) => row(doc, `${c.id}　${c.title ?? ''}`, () => on.card(c.id)));
  const notes = (lists.notes ?? []).map((n) => row(doc, n.path, () => on.note(n.path)));
  return [
    ...section(doc, TEXT.islands, islands),
    ...section(doc, TEXT.cards, cards),
    ...section(doc, TEXT.notes, notes),
  ];
}

// The map of the layout the server computed for this user: each island is a
// circle, each card a point on it. Names are <title> texts.
export function renderMap(doc, layout, on) {
  const islands = layout.islands ?? [];
  const reach = islands.map((i) => Math.hypot(i.center[0], i.center[1]) + Number(i.radius || 0));
  const r = Math.max(10, ...reach);
  const svg = el(doc, 'svg', { svg: true, attrs: { viewBox: `${-r} ${-r} ${2 * r} ${2 * r}`, role: 'img' } });
  for (const island of islands) {
    const [cx, cy] = island.center;
    const body = el(doc, 'circle', {
      svg: true,
      className: 'island',
      attrs: { cx, cy, r: island.radius, tabindex: 0, 'stroke-width': 0.15 },
    }, [el(doc, 'title', { svg: true, text: island.code })]);
    body.addEventListener('click', () => on.island(island.code));
    svg.append(body);
    for (const house of island.houses ?? []) {
      const dot = el(doc, 'circle', {
        svg: true,
        className: 'house',
        attrs: { cx: cx + house.x, cy: cy + house.z, r: 0.6, tabindex: 0, 'stroke-width': 0.1 },
      }, [el(doc, 'title', { svg: true, text: house.id })]);
      dot.addEventListener('click', () => on.card(house.id));
      svg.append(dot);
    }
  }
  return svg;
}

function line(doc, text) {
  return el(doc, 'p', { text });
}

// The server names a file by "sha256:<64 hex digits>"; the original path takes
// the bare digits. Anything else is not a link.
const DIGEST = /^(?:sha256:)?([0-9a-f]{64})$/;

// One link per stored file of a version. The text names the kind and the size,
// never the digest; the link opens in a new tab and sends no referrer.
function originalLinks(doc, version, on) {
  if (!on.originalPath) return [];
  const links = [];
  for (const file of version.files ?? []) {
    const found = DIGEST.exec(String(file.sha256 ?? ''));
    if (!found) continue;
    const label = [file.media_type, file.size === undefined ? '' : `${file.size} ${TEXT.bytes}`]
      .filter((p) => p !== '' && p !== undefined && p !== null)
      .join('，');
    links.push(el(doc, 'a', {
      text: label ? `${TEXT.original}（${label}）` : TEXT.original,
      attrs: { href: on.originalPath(found[1]), target: '_blank', rel: 'noopener noreferrer' },
    }));
  }
  return links;
}

export function renderCard(doc, card, on) {
  const authors = (card.authors ?? []).join(', ');
  const versions = (card.versions ?? []).map((v) => el(doc, 'li', {
    text: [v.id, v.label, v.type].filter((p) => p).join('　'),
  }, originalLinks(doc, v, on).flatMap((link) => [doc.createTextNode('　'), link])));
  const cited = (card.cited_by ?? []).map((c) => row(doc, c.path, () => on.note(c.path)));
  return [
    el(doc, 'h2', { text: card.id }),
    el(doc, 'h3', { text: card.title ?? card.id }),
    line(doc, [authors, card.year ?? ''].filter((p) => p !== '').join(' ')),
    line(doc, `${TEXT.classification}${card.classification ?? ''}`),
    ...section(doc, TEXT.versions, versions),
    ...section(doc, TEXT.citedBy, cited),
  ];
}

export function renderIsland(doc, island, on) {
  const claims = (island.claims ?? []).map((c) => el(doc, 'li', { text: `${c.status}：${c.text}` }));
  const notes = (island.notes ?? []).map((path) => row(doc, path, () => on.note(path)));
  const sources = (island.sources ?? []).map((s) => el(doc, 'li', { text: s.id }));
  return [
    el(doc, 'h2', { text: island.code }),
    el(doc, 'h3', { text: island.title }),
    line(doc, `${TEXT.question}${island.question ?? ''}`),
    island.conclusion ? line(doc, `${TEXT.conclusion}${island.conclusion}`) : null,
    ...section(doc, TEXT.claims, claims),
    ...section(doc, TEXT.notes, notes),
    ...section(doc, TEXT.sources, sources),
  ];
}

export function renderNote(doc, note) {
  return [
    el(doc, 'h2', { text: note.path }),
    line(doc, `${TEXT.classification}${note.classification ?? ''}`),
    el(doc, 'pre', { text: note.text ?? '' }),
  ];
}

const fill = (node, children) => node.replaceChildren(...children.filter((c) => c));

// The page. `fetchFn(path, init)` is fetch; the document is passed in so a
// test can run this with a small fake.
export async function start(doc, fetchFn) {
  const errorBox = doc.getElementById('error');
  const detail = doc.getElementById('detail');
  const get = (path) => getJson(fetchFn, path);
  const fail = (error) => {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  };
  const show = async (path, render) => {
    try {
      fill(detail, render(await get(path)));
      errorBox.hidden = true;
    } catch (error) {
      fail(error);
    }
  };
  let workspace = null;
  const on = {
    card: (id) => show(paths.card(workspace, id), (c) => renderCard(doc, c, on)),
    originalPath: (hex) => paths.original(workspace, hex),
    island: (code) => show(paths.island(workspace, code), (i) => renderIsland(doc, i, on)),
    note: (path) => show(paths.note(workspace, path), (n) => renderNote(doc, n)),
  };
  const setStale = (answer) => {
    const text = staleText(answer.stale);
    doc.getElementById('stale').textContent = text;
    doc.getElementById('stale').hidden = text === '';
  };
  const load = async (grants, me, name) => {
    workspace = name;
    const [layout, islands, cards, notes] = await Promise.all([
      get(paths.layout(name)),
      get(paths.islands(name)),
      get(paths.cards(name)),
      get(paths.notes(name)),
    ]);
    const ceiling = grants.find((g) => g.name === name)?.ceiling;
    doc.getElementById('who').textContent = renderWho(doc, me, ceiling);
    setStale(layout);
    fill(doc.getElementById('list'), renderList(doc, { islands: islands.islands, cards: cards.cards, notes: notes.notes }, on));
    fill(doc.getElementById('map'), [renderMap(doc, layout, on)]);
    fill(detail, []);
  };
  try {
    const [me, listed] = await Promise.all([get(paths.me()), get(paths.workspaces())]);
    const grants = listed.workspaces ?? [];
    doc.getElementById('who').textContent = renderWho(doc, me, null);
    const choose = doc.getElementById('workspaces');
    if (grants.length > 1) {
      fill(choose, grants.map((g) => {
        const button = el(doc, 'button', { className: 'row', text: g.name, attrs: { type: 'button' } });
        button.addEventListener('click', () => load(grants, me, g.name).catch(fail));
        return button;
      }));
    }
    if (grants.length > 0) await load(grants, me, grants[0].name);
  } catch (error) {
    fail(error);
  }
}

if (typeof document !== 'undefined') start(document, (path, init) => fetch(path, init));
