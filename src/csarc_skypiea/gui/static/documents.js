// The documents panel: add documents, fetch their files, mark a card for
// manual download, and scan dropped PDFs. Every answer is shown as text
// nodes only. A network action first asks the server which hosts it will
// contact, shows them, and connects only after the user presses the
// second button.

import { el } from './panels.js';

const REASONS = [
  ['', '未指定'],
  ['paywall', '付費牆'],
  ['login-required', '需要登入'],
  ['not-found', '找不到'],
  ['fetch-blocked', '網站擋下自動下載'],
];
const END_STATES = { done: '完成', failed: '失敗', cancelled: '已取消', timeout: '逾時' };
const POLL_MS = 700;

async function post(endpoint, body) {
  const response = await fetch(`/api/write/${endpoint}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const text = await response.text();
  let document;
  try {
    document = JSON.parse(text);
  } catch {
    document = { error: text.trim() };
  }
  if (!response.ok) throw new Error(document.error || `HTTP ${response.status}`);
  return document;
}

function lines(items) {
  return items.length === 0
    ? [el('p', { className: 'empty', text: '沒有項目。' })]
    : [el('ul', {}, ...items.map((text) => el('li', { text })))];
}

function intakeLines(cards) {
  return cards.map((card) => {
    if (card.error) return `${card.input}：失敗：${card.error}`;
    if (card.created) return `${card.input}：已加入 ${card.id}（${card.title}）`;
    return `${card.input}：已存在 ${card.id}，沒有重複建卡`;
  });
}

function fetchLines(cards) {
  return cards.map((card) => {
    const notes = (card.notes ?? []).join(' ');
    if (card.outcome === 'downloaded') return `${card.id}：已存入 ${card.address}`;
    if (card.outcome === 'restored') return `${card.id}：已補回 ${card.restored.join(', ')}`;
    return `${card.id}：${card.outcome}${notes ? `：${notes}` : ''}`;
  });
}

function scanLines(files) {
  return files.map((file) => {
    const target = file.card ? ` → ${file.card}` : '';
    return `${file.file}：${file.outcome}${target}`;
  });
}

function summary(answer) {
  const result = answer.result;
  const items = [];
  if (result?.cards) {
    const mapper = result.cards.some((c) => 'created' in c) ? intakeLines : fetchLines;
    items.push(...mapper(result.cards));
  }
  if (result?.files) items.push(...scanLines(result.files));
  for (const blocked of answer.blocked ?? []) {
    items.push(`${blocked.version}：${blocked.fetch_status}（網站擋下，可由人工取得）`);
  }
  return items;
}

export function renderDocuments(onChange = () => {}) {
  const status = el('p', { className: 'notice', role: 'status', text: '' });
  const output = el('div', { 'aria-live': 'polite' });
  let pollTimer = null;

  function show(answer, title) {
    const files = answer.files ?? [];
    const head = title ? `${title}：` : '';
    const state = END_STATES[answer.state] ?? answer.state ?? '完成';
    status.textContent = `${head}${state}`;
    const parts = [
      el('h3', { text: '改了哪些檔案' }),
      ...lines(files),
      el('h3', { text: '結果' }),
      ...lines(summary(answer)),
    ];
    if (answer.error) parts.push(el('p', { className: 'notice', text: `原因：${answer.error}` }));
    output.replaceChildren(...parts);
    if (files.length > 0) onChange();
  }

  function fail(error) {
    status.textContent = `失敗：${error.message}`;
  }

  async function follow(job) {
    clearTimeout(pollTimer);
    const answer = await post('document-job', { job });
    if (answer.state === 'running' || answer.state === 'cancelling') {
      const label = answer.state === 'running' ? '進行中' : '正在取消';
      status.textContent = `${label}：連線到 ${answer.hosts.join(', ') || '（不連線）'}`;
      output.replaceChildren(
        el('button', {
          type: 'button',
          text: '取消',
          onclick: () => post('document-cancel', { job }).then(() => follow(job)).catch(fail),
        }),
      );
      pollTimer = setTimeout(() => follow(job).catch(fail), POLL_MS);
      return;
    }
    show(answer, '網路動作');
  }

  // Ask for the hosts, show them, and start only after the second press.
  function networkAction(endpoint, action, body, area) {
    return async () => {
      try {
        const plan = await post('document-plan', { action, ...body });
        const hosts = plan.hosts.length > 0 ? plan.hosts.join(', ') : '（不連線）';
        const go = el('button', {
          type: 'button',
          text: `連線到 ${hosts} 並執行`,
          onclick: async () => {
            go.disabled = true;
            try {
              const started = await post(endpoint, { ...body, confirm_hosts: plan.hosts });
              await follow(started.job);
            } catch (error) {
              fail(error);
            }
          },
        });
        area.replaceChildren(el('p', { text: `將連到：${hosts}` }), go);
      } catch (error) {
        fail(error);
      }
    };
  }

  function localAction(endpoint, body, title) {
    return async () => {
      try {
        show(await post(endpoint, body), title);
      } catch (error) {
        fail(error);
      }
    };
  }

  const inputs = el('textarea', { rows: 3, 'aria-label': 'DOI、arXiv ID 或網址，一行一個' });
  const addArea = el('div');
  const addPlan = el('button', { type: 'button', text: '查看將連到哪裡' });
  addPlan.addEventListener('click', () => {
    const list = inputs.value.split('\n').map((s) => s.trim()).filter(Boolean);
    networkAction('document-add', 'add', { inputs: list }, addArea)();
  });

  const fetchArea = el('div');
  const fetchPlan = el('button', { type: 'button', text: '下載候選來源的檔案' });
  fetchPlan.addEventListener('click', () => {
    networkAction('document-fetch', 'fetch', { missing: false }, fetchArea)();
  });
  const missingPlan = el('button', { type: 'button', text: '補齊本機缺的檔案' });
  missingPlan.addEventListener('click', () => {
    networkAction('document-fetch', 'fetch', { missing: true }, fetchArea)();
  });

  const card = el('input', { type: 'text', 'aria-label': '來源卡 ID', placeholder: 'w:作者-年份-題目' });
  const reason = el('select', { 'aria-label': '原因' }, ...REASONS.map(([value, text]) => el('option', { value, text })));
  const note = el('input', { type: 'text', 'aria-label': '備註' });
  const mark = el('button', { type: 'button', text: '標成人工下載' });
  mark.addEventListener('click', () => {
    const body = { card: card.value.trim() };
    if (reason.value) body.reason = reason.value;
    if (note.value.trim()) body.note = note.value.trim();
    localAction('document-mark-manual', body, '標成人工下載')();
  });

  const folder = el('input', { type: 'text', value: 'inbox', 'aria-label': '放 PDF 的資料夾（筆記庫內）' });
  const scan = el('button', { type: 'button', text: '掃描' });
  scan.addEventListener('click', () => {
    localAction('document-scan', { folder: folder.value.trim() }, '掃描')();
  });

  return el(
    'section',
    { className: 'documents' },
    el('h2', { text: '文獻' }),
    el('h3', { text: '加入文獻' }),
    el('p', { text: '貼 DOI、arXiv ID 或網址，一行一個。按下按鈕前不會連線。' }),
    inputs,
    addPlan,
    addArea,
    el('h3', { text: '補齊缺的檔案' }),
    fetchPlan,
    missingPlan,
    fetchArea,
    el('h3', { text: '標成人工下載' }),
    card,
    reason,
    note,
    mark,
    el('h3', { text: '掃描' }),
    el('p', { text: '把 PDF 放進筆記庫裡的資料夾，再掃描比對來源卡。' }),
    folder,
    scan,
    status,
    output,
  );
}
