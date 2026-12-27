// The mounted workspaces and the topic tree (left column). The choices live
// in sessionStorage so a reload keeps them; the server never stores them.
// Every text from the data is set as a text node.

import { el } from './panels.js';

const KEYS = { workspace: 'skypiea.workspace', tree: 'skypiea.tree', write: 'skypiea.write' };

export function choice(name) {
  return sessionStorage.getItem(KEYS[name]) || null;
}

function choose(name, value) {
  if (value) sessionStorage.setItem(KEYS[name], value);
  else sessionStorage.removeItem(KEYS[name]);
}

// The query that every read request carries: which workspace answers.
export function readQuery() {
  const workspace = choice('workspace');
  return workspace ? `workspace=${encodeURIComponent(workspace)}` : '';
}

export function workspacesQuery() {
  const parts = [];
  for (const name of ['tree', 'write']) {
    const value = choice(name);
    if (value) parts.push(`${name}=${encodeURIComponent(value)}`);
  }
  return parts.join('&');
}

function picker(label, name, rows, current, onPick) {
  const list = el('ul', { className: 'mount-list', 'aria-label': label });
  for (const row of rows) {
    list.append(el('li', {}, el('button', {
      type: 'button',
      className: 'row',
      'data-choice': `${name}:${row.id}`,
      'aria-pressed': String(row.id === current),
      title: row.reason ?? '',
      onclick: () => onPick(row.id),
    },
    el('span', { className: 'grow', text: row.label }),
    row.reason ? el('span', { className: 'badge', text: '不允許' }) : null)));
  }
  return list;
}

// Draw the mounts. `onChange` runs after a choice is saved (`onTree` for the
// tree choice, when the page need not start again); `treeError`
// tells why a tree was refused, or '' when it is shown.
export function renderMounts(doc, { onChange, onTree = onChange, treeError }) {
  const box = document.getElementById('mounts');
  const names = doc.mounted.map((m) => m.name);
  const reading = names.includes(choice('workspace')) ? choice('workspace') : names[0];
  box.replaceChildren(el('h2', { text: '掛載的工作區' }));
  box.append(picker('讀取的工作區', 'workspace',
    doc.mounted.map((m) => ({ id: m.name, label: m.name })), reading,
    (id) => { choose('workspace', id); onChange(); }));
  // Every document says which workspace it comes from.
  box.append(el('p', { className: 'mount-source', id: 'mount-source', text: `目前資料來自：${reading}` }));

  box.append(el('h2', { text: '主題樹' }));
  const active = doc.active_tree;
  box.append(el('p', {
    className: 'active-tree',
    id: 'active-tree',
    text: active ? `目前主題樹：${active.name}` : '目前沒有主題樹',
  }));
  if (doc.trees.length > 0) {
    box.append(picker('主題樹', 'tree',
      doc.trees.map((t) => ({ id: t.id, label: t.name, reason: t.reason })),
      active?.id ?? null, (id) => { choose('tree', id); onTree(); }));
  }
  if (treeError) box.append(el('p', { className: 'notice', role: 'alert', text: treeError }));

  box.append(el('h2', { text: '寫入目標' }));
  const write = doc.write;
  if (doc.mounted.length > 1) {
    box.append(picker('寫入目標', 'write',
      doc.mounted.map((m) => ({ id: m.name, label: m.name })), write.target,
      (id) => { choose('write', id); onChange(); }));
  }
  box.append(el('p', {
    className: write.writable ? 'write-state' : 'write-state blocked',
    id: 'write-state',
    text: write.writable ? `寫入目標：${write.target}` : `不能寫入：${write.reason}`,
  }));
}
