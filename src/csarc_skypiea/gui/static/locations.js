// The locations panel: where the notes repository, each store and the
// cache are, which stores hold each card version's file, and which levels
// a take-in cannot use. It asks /api/locations only and shows every value
// as a text node; the server never sends a credential.

import { el } from './panels.js';

const WHERE = {
  local: '只在本機',
  remote: '只在線上',
  both: '本機和線上都有',
  none: '沒有檔案',
};

function formatSize(bytes) {
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

function section(title, ...children) {
  return el('section', { className: 'documents-section' }, el('h3', { text: title }), ...children);
}

function storeLines(store) {
  const place = store.kind === 'local'
    ? store.path
    : `${store.endpoint}（bucket ${store.bucket}）`;
  const credentials = store.credentials ? `；憑證在 ${store.credentials}` : '';
  const role = store.primary ? '主要' : '只讀';
  const opened = store.opened ? '' : '；沒有開啟';
  return `${store.name}：${store.kind}，${place}；分級上限 ${store.max_level}；${role}${credentials}${opened}`;
}

function notesLine(notes) {
  const remote = notes.remote ? `；遠端 ${notes.remote_name} ${notes.remote}` : '；沒有設定遠端';
  return `${notes.path}${remote}`;
}

function limitLines(doc) {
  if (doc.level_limits.length === 0) return [el('p', { className: 'empty', text: '所有分級都能存入。' })];
  return [
    el('p', { text: `收錄新檔案可選：${doc.writable_levels.join('、') || '沒有'}。` }),
    el('ul', {}, ...doc.level_limits.map((item) => el('li', {
      text: `${item.level}：${item.refused_by.join('、')} 的分級上限比它低，不能存入。`,
    }))),
  ];
}

function versionRow(item) {
  const stores = item.stores.length > 0 ? item.stores.join('、') : '沒有 store';
  const unreachable = item.unreachable.length > 0 ? `；連不上：${item.unreachable.join('、')}` : '';
  return el('li', {
    text: `${item.card} ${item.version}（${formatSize(item.size)}）：${WHERE[item.where] || item.where}（${stores}）${unreachable}`,
  });
}

function draw(host, doc) {
  const cache = doc.cache;
  host.replaceChildren(
    section('筆記 repo', el('p', { text: notesLine(doc.notes) })),
    section('Store', el('ul', {}, ...doc.stores.map((store) => el('li', { text: storeLines(store) })))),
    section('快取', el('p', {
      text: `${cache.path}；已用 ${formatSize(cache.used_bytes)} / 上限 ${formatSize(cache.limit_bytes)}`,
    })),
    section('分級限制', ...limitLines(doc)),
    section(
      '每個版本的檔案在哪',
      doc.versions.length === 0
        ? el('p', { className: 'empty', text: '沒有帶檔案的卡片。' })
        : el('ul', {}, ...doc.versions.map(versionRow)),
    ),
  );
}

export function renderLocations() {
  const host = el('div', { className: 'documents' });
  const reload = el('button', { type: 'button', text: '重新讀取' });
  const body = el('div', {}, el('p', { className: 'empty', text: '讀取中' }));
  async function load() {
    body.replaceChildren(el('p', { className: 'empty', text: '讀取中' }));
    try {
      const response = await fetch('/api/locations', { credentials: 'same-origin' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      draw(body, await response.json());
    } catch (error) {
      body.replaceChildren(el('p', { className: 'error', text: `讀取失敗：${error.message}` }));
    }
  }
  reload.addEventListener('click', load);
  host.append(el('p', {}, reload), body);
  load();
  return host;
}
