// The HTML panels: workspace, islands, town hall, workspace views, and the
// card detail. Every text from the data goes through textContent, never
// innerHTML. The panels only show the API documents; they compute nothing
// that the CLI does not print.

import { buildOnForm, topicForms } from './edit.js';
import { staleCount, staleOf } from './stale.js';
import { claimsTab, reportHeader, staleBox, reportTabs, revisionsTab } from './reports.js';

export const STATE_LABELS = {
  stored: '有檔案',
  empty: '空屋',
  queued: '施工中',
  warning: '警示',
};
const STATUS_LABELS = {
  active: '進行中',
  concluded: '已結案',
  archived: '已封存',
};
const KIND_LABELS = { once: '一次性', long: '長期' };
const RING_ROAD = '環形大道';
export const TABS = [
  ['sources', '來源'],
  ['notes', '筆記'],
  ['queue', '佇列'],
  ['citations', '引用'],
  ['progress', '進度'],
];

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'className') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function stateMark(state) {
  return el('span', {
    className: `state state-${state ?? 'none'}`,
    title: STATE_LABELS[state] ?? '',
  });
}

function definitions(rows) {
  const list = el('dl');
  for (const [term, value] of rows) {
    if (value === null || value === undefined || value === '') continue;
    list.append(el('dt', { text: term }), el('dd', {}, value instanceof Node ? value : String(value)));
  }
  return list;
}

function hex(digest) {
  return digest.replace(/^sha256:/, '');
}

// A link to a citation: the server opens the cited PDF at the page.
function citeLink(id, page, text) {
  const query = new URLSearchParams({ ref: id });
  if (page) query.set('page', String(page));
  return el('a', {
    href: `/cite?${query}`,
    target: '_blank',
    rel: 'noopener',
    text,
  });
}

function pages(citation) {
  if (citation.first_page === null) return '';
  if (citation.last_page !== null && citation.last_page !== citation.first_page) {
    return `p.${citation.first_page}-${citation.last_page}`;
  }
  return `p.${citation.first_page}`;
}

function emptyText(text) {
  return el('p', { className: 'empty', text });
}

// Workspace and islands (left column).

export function renderWorkspace(doc) {
  const levels = doc.classification;
  document.getElementById('workspace-name').textContent = doc.workspace;
  document.getElementById('level-cap').textContent = levels.at(-1) ?? '-';
  document.getElementById('levels').textContent = levels.join(' < ');
}

export function renderIslandNav(listDoc, onSelect, staleDoc = null) {
  const nav = document.getElementById('islands');
  nav.replaceChildren(el('h2', { text: '群島' }));
  if (listDoc.islands.length === 0) {
    nav.append(emptyText('這個工作區還沒有島。用 csarc-skypiea island new 建一座。'));
    return;
  }
  for (const status of Object.keys(STATUS_LABELS)) {
    const islands = listDoc.islands.filter((i) => i.status === status);
    if (islands.length === 0) continue;
    const list = el('ul');
    for (const island of islands) {
      list.append(el('li', {}, el('button', {
        type: 'button',
        className: 'row',
        'data-island': island.code,
        onclick: () => onSelect(island.code),
      },
      el('span', { className: 'grow', text: island.title }),
      island.review_due ? el('span', { className: 'badge', text: '該檢視了' }) : null,
      staleCount(staleOf(staleDoc, island.code)) > 0
        ? el('span', { className: 'badge', text: `● ${staleCount(staleOf(staleDoc, island.code))} 張新文獻` })
        : null,
      el('span', {
        className: 'meta',
        text: `${KIND_LABELS[island.kind] ?? island.kind} · ${island.cards}`,
      }))));
    }
    const group = el('details', {},
      el('summary', { text: `${STATUS_LABELS[status]}（${islands.length}）` }),
      list);
    group.open = status !== 'archived';
    nav.append(group);
  }
}

export function markCurrent(selector, attribute, value) {
  for (const node of document.querySelectorAll(selector)) {
    node.setAttribute('aria-current', String(node.getAttribute(attribute) === value));
  }
}

// The archipelago overview: one row per island.

export function renderArchipelago(panel, listDoc, onSelect) {
  panel.replaceChildren(el('h2', { text: '每座島的進度' }));
  const list = el('ul');
  for (const island of listDoc.islands) {
    list.append(el('li', {}, el('button', {
      type: 'button',
      className: 'row',
      onclick: () => onSelect(island.code),
    },
    el('span', { className: 'grow', text: island.title }),
    island.review_due ? el('span', { className: 'badge', text: '該檢視了' }) : null,
    el('span', {
      className: 'meta',
      text: `${STATUS_LABELS[island.status] ?? island.status} · ${KIND_LABELS[island.kind] ?? island.kind} · 卡 ${island.cards}`,
    }))));
  }
  panel.append(list);
}

// The town hall of one island.

function progressBar(progress) {
  const done = progress.stored ?? 0;
  const bar = el('progress', {
    max: String(Math.max(progress.cards, 1)),
    value: String(done),
    'aria-label': '已存檔的卡',
  });
  return el('span', { className: 'progress' }, bar,
    el('span', { className: 'meta', text: ` 已存檔 ${done}/${progress.cards}` }));
}

function header(view, ctx) {
  const island = view.island;
  const progress = view.progress;
  const box = el('header', { className: 'town-hall' },
    el('p', { className: 'question', text: island.question }),
    el('p', {
      className: 'meta',
      text: `${KIND_LABELS[island.kind] ?? island.kind} · ${STATUS_LABELS[island.status] ?? island.status} · 建立於 ${island.created}`,
    }),
    reportHeader(island, STATUS_LABELS[island.status] ?? island.status,
      ctx.knownIslands, ctx.onSelectIsland),
    progressBar(progress),
    island.status === 'active' ? staleBox(staleOf(ctx.stale, island.code), ctx) : null);
  const buildOn = ctx.edit
    ? buildOnForm(ctx.edit, island.code, ctx.islands ?? [], island.builds_on ?? [])
    : null;
  if (buildOn) box.append(buildOn);
  if (progress.review_due) {
    box.append(el('p', { className: 'badge', text: `該檢視了（下次 ${progress.next_review}）` }));
  }
  return box;
}

function tabBar(current, onTab, extra) {
  const bar = el('div', { className: 'tabs', role: 'tablist' });
  for (const [key, label] of [...TABS, ...extra]) {
    bar.append(el('button', {
      type: 'button',
      role: 'tab',
      'aria-selected': String(key === current),
      onclick: () => onTab(key),
      text: label,
    }));
  }
  return bar;
}

// The work ID of a cited work or version ID, as cited_work() returns.
function workId(cited) {
  return cited.startsWith('v:') ? `w:${cited.slice(2).split('@')[0]}` : cited;
}

function cardTitle(view, cited) {
  return view.cards.find((card) => card.id === workId(cited))?.title ?? cited;
}

// 來源: the cards grouped by street (topic), with a search box.
function sourcesTab(ctx) {
  const box = el('div');
  const search = el('input', {
    type: 'search',
    placeholder: '搜尋短碼或標題',
    'aria-label': '搜尋來源',
    value: ctx.filter,
  });
  const states = el('select', { 'aria-label': '依狀態篩選' },
    el('option', { value: '', text: '全部狀態' }),
    ...Object.entries(STATE_LABELS).map(([value, text]) => el('option', { value, text })));
  states.value = ctx.stateFilter;
  const list = el('div');
  const draw = () => {
    ctx.filter = search.value;
    ctx.stateFilter = states.value;
    const words = search.value.trim().toLowerCase();
    const streets = new Map();
    for (const card of ctx.view.cards) {
      const house = ctx.houses.get(card.id);
      if (states.value && house?.state !== states.value) continue;
      const text = `${card.id} ${card.title ?? ''}`.toLowerCase();
      if (words && !text.includes(words)) continue;
      const street = card.topic ?? RING_ROAD;
      if (!streets.has(street)) streets.set(street, []);
      streets.get(street).push(card);
    }
    const names = [...streets.keys()].sort((a, b) => {
      if (a === RING_ROAD) return 1;
      if (b === RING_ROAD) return -1;
      return a.localeCompare(b);
    });
    list.replaceChildren();
    if (names.length === 0) list.append(emptyText('沒有符合的來源。'));
    for (const name of names) {
      const rows = el('ul');
      for (const card of streets.get(name)) {
        const house = ctx.houses.get(card.id);
        const files = card.missing ? '找不到來源卡' : `檔案 ${card.stored ?? '?'}/${card.files}`;
        rows.append(el('li', {}, el('button', {
          type: 'button',
          className: 'row',
          'data-house': card.id,
          'aria-current': String(card.id === ctx.house),
          onclick: () => ctx.onSelectHouse(card.id),
        },
        stateMark(house?.state),
        el('span', { className: 'grow', text: card.title ?? card.id }),
        el('span', {
          className: 'meta',
          text: `${card.id} · ${card.classification ?? '-'} · ${files} · 引用 ${card.cited_by.length}`,
        }))));
      }
      list.append(el('h3', { text: `${name}（${streets.get(name).length}）` }), rows);
    }
  };
  search.addEventListener('input', draw);
  states.addEventListener('change', draw);
  box.append(el('div', { className: 'filters' }, search, states), list);
  draw();
  return box;
}

// 筆記: the island notes and the citations in each.
function notesTab(ctx) {
  const view = ctx.view;
  const box = el('div');
  box.append(definitions([
    ['筆記數', view.progress.notes],
    ['沒有引用的段落', view.progress.uncited_paragraphs],
    ['結論筆記', view.island.conclusion],
  ]));
  const byNote = new Map();
  for (const citation of view.citations) {
    if (!byNote.has(citation.note)) byNote.set(citation.note, []);
    byNote.get(citation.note).push(citation);
  }
  if (byNote.size === 0) box.append(emptyText('島上的筆記還沒有引用任何來源。'));
  for (const [note, citations] of byNote) {
    const rows = el('ul');
    for (const citation of citations) {
      rows.append(el('li', { className: 'line' },
        el('span', { className: 'meta', text: `第 ${citation.line} 行 ` }),
        el('button', {
          type: 'button',
          className: 'link',
          onclick: () => ctx.onSelectHouse(workId(citation.id)),
          text: cardTitle(view, citation.id),
        }),
        ' ',
        citeLink(citation.id, citation.first_page, pages(citation) || '開啟'),
        citation.on_island ? null : el('span', { className: 'badge', text: '不在島上' })));
    }
    box.append(el('h3', { text: note }), rows);
  }
  return box;
}

// 佇列: the manual-download queue of the island (queue --island --json).
export function renderQueue(doc, onSelectCard) {
  const box = el('div');
  if (!doc) return emptyText('讀取中');
  if (doc.groups.length === 0 && doc.blocked.length === 0) {
    return emptyText('沒有卡在等人工下載。');
  }
  for (const group of doc.groups) {
    const rows = el('ul');
    for (const card of group.cards) {
      rows.append(el('li', {}, el('button', {
        type: 'button',
        className: 'row',
        onclick: () => onSelectCard(card.id),
      },
      el('span', { className: 'grow', text: card.title }),
      el('span', { className: 'meta', text: `${card.id} · 存成 ${card.file_name}` }))));
      if (card.note) rows.append(el('li', { className: 'meta', text: `備註：${card.note}` }));
    }
    box.append(el('h3', { text: `${group.reason}：${group.description}` }), rows);
  }
  if (doc.blocked.length) {
    const rows = el('ul');
    for (const version of doc.blocked) {
      rows.append(el('li', { className: 'line' },
        el('span', { className: 'grow', text: `${version.title}（${version.id}）` }),
        el('span', { className: 'meta', text: ` ${version.fetch_status}：${version.description}` })));
    }
    box.append(el('h3', { text: '抓不到的版本' }), rows);
  }
  return box;
}

// 引用: every citation of the island notes, by card.
function citationsTab(ctx) {
  const view = ctx.view;
  if (view.citations.length === 0) return emptyText('島上的筆記還沒有引用任何來源。');
  const sorted = [...view.citations].sort((a, b) => a.id.localeCompare(b.id) || a.note.localeCompare(b.note) || a.line - b.line);
  const rows = el('ul');
  for (const citation of sorted) {
    rows.append(el('li', { className: 'line' },
      el('span', { className: 'grow', text: `${cardTitle(view, citation.id)}（${citation.id}）` }),
      el('span', { className: 'meta', text: ` ${citation.note}:${citation.line} ` }),
      citeLink(citation.id, citation.first_page, pages(citation) || '開啟'),
      citation.on_island ? null : el('span', { className: 'badge', text: '不在島上' })));
  }
  return rows;
}

export function islandProblems(check, code, cards) {
  if (!check) return null;
  const ids = cards.map((card) => card.id);
  const related = (line) => line.includes(`islands/${code}/`)
    || ids.some((id) => line.includes(`'${id}'`) || line.includes(`sources/${id.slice(2)}.yaml`));
  return {
    errors: check.errors.filter(related),
    warnings: check.warnings.filter(related),
  };
}

function problemList(title, lines) {
  if (lines.length === 0) return null;
  return el('div', {}, el('h3', { text: `${title}（${lines.length}）` }),
    el('ul', {}, ...lines.map((line) => el('li', { className: 'line', text: line }))));
}

// 進度: the counts of island show and the check problems of the island.
function progressTab(ctx) {
  const view = ctx.view;
  const p = view.progress;
  const box = el('div', {}, definitions([
    ['卡數', p.cards],
    ['已存檔', p.stored ?? '沒有檢查'],
    ['已抽全文', p.extracted ?? '沒有檢查'],
    ['被引用的卡', p.cited],
    ['筆記數', p.notes],
    ['沒有引用的段落', p.uncited_paragraphs],
    ['檢視週期', view.island.review_every ? `${view.island.review_every} 天` : null],
    ['上次檢視', view.island.last_reviewed],
    ['下次檢視', p.next_review],
    ['檔案總數', ctx.inventory ? ctx.inventory.cards.reduce((n, c) => n + c.files, 0) : null],
    ['版本總數', ctx.inventory ? ctx.inventory.cards.reduce((n, c) => n + c.versions, 0) : null],
  ]));
  const problems = islandProblems(ctx.check, view.island.code, view.cards);
  if (!problems) {
    box.append(emptyText('檢查讀取中'));
  } else if (problems.errors.length === 0 && problems.warnings.length === 0) {
    box.append(emptyText('check 對這座島沒有錯誤或警告。'));
  } else {
    box.append(...[problemList('錯誤', problems.errors), problemList('警告', problems.warnings)].filter(Boolean));
  }
  return box;
}

export function renderTownHall(panel, ctx) {
  const extra = reportTabs(ctx.view.island, Boolean(ctx.edit));
  // A tab that this island does not have falls back to the first one.
  const tab = [...TABS, ...extra].some(([key]) => key === ctx.tab) ? ctx.tab : TABS[0][0];
  const body = {
    revisions: revisionsTab,
    claims: claimsTab,
    sources: sourcesTab,
    notes: notesTab,
    queue: (c) => renderQueue(c.queue, c.onSelectHouse),
    citations: citationsTab,
    progress: progressTab,
  }[tab](ctx);
  panel.replaceChildren(header(ctx.view, ctx), tabBar(tab, ctx.onTab, extra),
    el('div', { className: 'tab-body', role: 'tabpanel' }, body));
}

// Workspace views: inventory and check.

export function renderInventory(doc, onSelectCard) {
  if (doc.cards.length === 0) return emptyText('沒有來源卡。');
  const rows = el('ul');
  for (const card of doc.cards) {
    const files = card.files_in_store === null ? `${card.files}` : `${card.files_in_store}/${card.files}`;
    rows.append(el('li', {}, el('button', {
      type: 'button',
      className: 'row',
      onclick: () => onSelectCard(card.id),
    },
    el('span', { className: 'grow', text: card.id }),
    el('span', {
      className: 'meta',
      text: `${card.status} · ${card.classification} · 版本 ${card.versions} · 檔案 ${files}`,
    }))));
  }
  return rows;
}

export function renderCheck(doc) {
  const box = el('div', {}, el('p', {
    text: `${doc.ok ? '通過' : '有錯誤'}：檢查了 ${doc.cards} 張卡、${doc.notes} 則筆記、${doc.islands} 座島。`,
  }));
  box.append(...[problemList('錯誤', doc.errors), problemList('警告', doc.warnings)].filter(Boolean));
  return box;
}

// The card detail (right column).

export function renderDetail(card, house, missingId, editing = null) {
  const pane = document.getElementById('detail');
  pane.replaceChildren(el('h2', { text: '詳細資料' }));
  if (!card && !missingId) {
    pane.append(emptyText('點一棟房子或清單裡的一列，這裡會顯示那張卡。'));
    return;
  }
  if (!card) {
    pane.append(el('h3', { text: missingId }),
      emptyText('找不到這張來源卡：卡被刪掉或改名了。執行 csarc-skypiea check 看細節。'));
    return;
  }
  pane.append(el('h3', { text: card.title }), definitions([
    ['卡 ID', card.id],
    ['作者', card.authors.join('、')],
    ['年份', card.year],
    ['狀態', card.status],
    ['分級', card.classification],
    ['TLP', card.tlp],
    ['房子', house ? (STATE_LABELS[house.state] ?? house.state) : null],
    ['佇列原因', card.manual_reason ?? house?.queue],
    ['check 問題', house?.warnings || null],
  ]));
  pane.append(el('h3', { text: `版本（${card.versions.length}）` }));
  for (const version of card.versions) {
    const files = el('ul');
    for (const file of version.files) {
      const label = `${hex(file.sha256).slice(0, 12)}… · ${file.media_type} · ${file.size} bytes`;
      files.append(el('li', { className: 'line' },
        el('span', { className: 'meta', text: label, title: file.sha256 }),
        ' ',
        file.stored
          ? el('a', {
            href: `/files/${hex(file.sha256)}`,
            target: '_blank',
            rel: 'noopener',
            text: file.media_type === 'application/pdf' ? '開啟 PDF' : '下載',
          })
          : el('span', { className: 'badge', text: '不在 store' })));
    }
    if (version.files.length === 0) files.append(el('li', { className: 'meta', text: '沒有檔案' }));
    pane.append(el('div', { className: 'room' },
      el('p', {}, el('strong', { text: version.label }),
        el('span', { className: 'meta', text: ` ${version.type} · ${version.id}` })),
      version.fetch_status ? el('p', { className: 'badge', text: version.fetch_status }) : null,
      files));
  }
  if (editing) pane.append(topicForms(editing.edit, editing.topics, card.id));
  pane.append(el('h3', { text: `引用它的筆記（${card.cited_by.length}）` }));
  if (card.cited_by.length === 0) pane.append(emptyText('還沒有筆記引用它。'));
  const rows = el('ul');
  for (const citation of card.cited_by) {
    rows.append(el('li', { className: 'line' },
      el('span', { text: `${citation.note}:${citation.line} ` }),
      citeLink(citation.id, citation.first_page, pages(citation) || '開啟')));
  }
  pane.append(rows);
}

export function showTooltip(text, x, y) {
  const tip = document.getElementById('tooltip');
  if (!text) {
    tip.hidden = true;
    return;
  }
  tip.textContent = text;
  tip.style.left = `${x + 14}px`;
  tip.style.top = `${y + 14}px`;
  tip.hidden = false;
}

export { STATUS_LABELS, KIND_LABELS };
