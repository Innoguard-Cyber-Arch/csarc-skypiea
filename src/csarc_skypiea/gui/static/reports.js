// The report parts of an island (read only): the header line with the
// as-of date and the built-on islands, the revisions tab, and the claims
// tab. Every text from the data goes through textContent, never innerHTML.
// An island without the report fields shows none of these tabs.

import { claimAddForm, claimControls, reviseForm } from './edit.js';
import { el } from './panels.js';
import { staleCount, staleEvidence, staleLabel } from './stale.js';

const CLAIM_LABELS = { supported: '有支持', contested: '有爭議', open: '未決' };
const STANCE_LABELS = { for: '支持', against: '反對' };
const CLAIM_CHANGES = [
  ['added', '新增'],
  ['changed', '修改'],
  ['withdrawn', '撤回'],
];

const hasRevisions = (island) => (island.revisions ?? []).length > 0;
const hasClaims = (island) => (island.claims ?? []).length > 0;

// The extra tabs of an island: none for an island in the old format, unless
// the forms are on (`editable`): then both show, so the first revision or
// claim can be added.
export function reportTabs(island, editable = false) {
  const tabs = [];
  if (editable || hasRevisions(island)) tabs.push(['revisions', '修訂']);
  if (editable || hasClaims(island)) tabs.push(['claims', '主張']);
  return tabs;
}

// The header lines: as_of, status, and the islands it builds on (clickable).
export function reportHeader(island, statusLabel, known, onSelectIsland) {
  const builds = island.builds_on ?? [];
  if (!island.as_of && builds.length === 0) return null;
  const box = el('p', { className: 'meta report-line' });
  if (island.as_of) box.append(`報告時間點 ${island.as_of} · ${statusLabel}`);
  if (builds.length > 0) {
    box.append(' · 疊建在 ');
    builds.forEach((code, index) => {
      if (index > 0) box.append('、');
      box.append(el('button', {
        type: 'button',
        className: 'link',
        'data-builds-on': code,
        disabled: !known.has(code),
        onclick: () => onSelectIsland(code),
        text: code,
      }));
    });
  }
  return box;
}

function evidenceLabel(evidence) {
  const page = evidence.page ? ` p.${evidence.page}` : '';
  const stance = evidence.stance ? `（${STANCE_LABELS[evidence.stance] ?? evidence.stance}）` : '';
  return `${evidence.id}${page}${stance}`;
}

// The evidence of the island after each revision, from the log alone.
export function evidenceAfter(island, index) {
  const key = (e) => `${e.id}#${e.page ?? ''}`;
  const kept = new Map();
  for (const revision of island.revisions.slice(0, index + 1)) {
    for (const e of revision.added ?? []) kept.set(key(e), e);
    for (const e of revision.removed ?? []) kept.delete(key(e));
  }
  return [...kept.values()];
}

function evidenceRows(list, mark, ctx) {
  return list.map((e) => el('li', { className: 'line' },
    el('span', { className: 'meta', text: `${mark} ` }),
    el('button', {
      type: 'button',
      className: 'link',
      'data-evidence': e.id,
      onclick: () => ctx.onSelectHouse(workOf(e.id)),
      text: evidenceLabel(e),
    })));
}

function workOf(id) {
  return id.startsWith('v:') ? `w:${id.slice(2).split('@')[0]}` : id;
}

function claimChanges(revision) {
  const parts = [];
  for (const [key, label] of CLAIM_CHANGES) {
    const ids = revision.claims?.[key] ?? [];
    if (ids.length > 0) parts.push(`${label} ${ids.join('、')}`);
  }
  return parts.join(' · ');
}

// 修訂: by date, each with its evidence and claim ID changes; pick one to
// look back at.
export function revisionsTab(ctx) {
  const island = ctx.view.island;
  const box = el('div');
  (island.revisions ?? []).forEach((revision, index) => {
    const selected = ctx.replay === revision.date;
    const rows = el('ul', {},
      ...evidenceRows(revision.added ?? [], '＋', ctx),
      ...evidenceRows(revision.removed ?? [], '－', ctx));
    const changes = claimChanges(revision);
    box.append(
      el('h3', { text: revision.date }),
      el('button', {
        type: 'button',
        'data-revision': revision.date,
        'aria-pressed': String(selected),
        onclick: () => ctx.onReplay(selected ? null : revision.date),
        text: selected ? '回到目前' : '回看這一版',
      }),
      rows,
      changes ? el('p', { className: 'meta', text: `主張：${changes}` }) : null);
    if (selected) box.append(replayBox(ctx, evidenceAfter(island, index)));
  });
  if (ctx.edit) box.append(reviseForm(ctx.edit, island.code, ctx.draft ?? []));
  return box;
}

function replayBox(ctx, evidence) {
  const box = el('div', { className: 'room', 'data-replay': ctx.replay },
    el('p', {}, el('strong', { text: `${ctx.replay} 時的證據（${evidence.length}）` })));
  box.append(el('ul', {}, ...evidenceRows(evidence, '・', ctx)));
  if (ctx.replayLayout === null) {
    box.append(el('p', {
      className: 'meta',
      text: '畫面回看（layout --as-of）還不能用；只顯示由修訂紀錄算出的證據。',
    }));
  } else if (ctx.replayLayout) {
    box.append(el('p', { className: 'meta', text: `畫面資料已讀入（${ctx.replayLayout.islands.length} 座島）。` }));
  }
  return box;
}

// 主張: each claim with its status and evidence; a click opens the card.
export function claimsTab(ctx) {
  const box = el('div');
  for (const claim of ctx.view.island.claims ?? []) {
    const rows = el('ul');
    for (const evidence of claim.evidence ?? []) {
      const query = new URLSearchParams({ ref: evidence.id });
      if (evidence.page) query.set('page', String(evidence.page));
      rows.append(el('li', { className: 'line' },
        el('button', {
          type: 'button',
          className: 'link',
          'data-evidence': evidence.id,
          onclick: () => ctx.onSelectHouse(workOf(evidence.id)),
          text: evidenceLabel(evidence),
        }),
        ' ',
        el('a', {
          href: `/cite?${query}`,
          target: '_blank',
          rel: 'noopener',
          text: '開啟',
        })));
    }
    if (rows.children.length === 0) rows.append(el('li', { className: 'meta', text: '還沒有證據' }));
    box.append(
      el('h3', { text: `${claim.id} · ${CLAIM_LABELS[claim.status] ?? claim.status}` }),
      el('p', { className: `claim claim-${claim.status}`, text: claim.text }),
      rows);
    if (ctx.edit) box.append(claimControls(ctx.edit, ctx.view.island.code, claim));
  }
  if (ctx.edit) box.append(claimAddForm(ctx.edit, ctx.view.island.code, ctx.view.island.claims ?? []));
  return box;
}

// The marker on the town hall: the count, the list of new cards, and the
// button. `ctx.onNewRevision(lines)` opens the revision form with the lines.
export function staleBox(row, ctx) {
  if (staleCount(row) === 0) return null;
  const list = el('ul', { className: 'stale-list', hidden: true },
    ...row.cards.map((card) => el('li', { className: 'line' },
      el('button', {
        type: 'button',
        className: 'link',
        'data-stale-card': card.id,
        onclick: () => ctx.onSelectHouse(card.id),
        text: `${card.id} ${card.title}`,
      }),
      el('span', { className: 'meta', text: ` ${card.added}` }))));
  const toggle = el('button', {
    type: 'button',
    className: 'badge stale-badge',
    'data-stale': String(staleCount(row)),
    'aria-expanded': 'false',
    onclick: () => {
      list.hidden = !list.hidden;
      toggle.setAttribute('aria-expanded', String(!list.hidden));
    },
    text: `● ${staleLabel(row)}`,
  });
  const start = el('button', {
    type: 'button',
    'data-new-revision': row.code,
    disabled: !ctx.edit?.canWrite,
    title: ctx.edit?.canWrite ? undefined : '沒有指定工作區，不能儲存',
    onclick: () => ctx.onNewRevision(staleEvidence(row)),
    text: '開新一版',
  });
  return el('div', { className: 'stale', 'data-stale-island': row.code }, toggle, start, list);
}
