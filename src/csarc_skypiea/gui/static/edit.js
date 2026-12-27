// The forms that change the notes repository: a card's topic, a new topic,
// a revision, a claim, and the island it builds on. Each form sends one
// JSON request to a write endpoint of the server and shows the answer as
// text. There is no commit button: a save only changes files, and the
// answer lists them so the user can commit them with git. Every text from
// the data or from the server goes through textContent, never innerHTML.

import { el } from './panels.js';

export const CLAIM_STATUS_LABELS = { open: '未決', supported: '有支持', contested: '有爭議' };
const GIT_REMINDER = '這些檔案還沒有提交。請用 git 提交，再開 PR；這個畫面不會提交，也不會推送。';

// The lines of a textarea as a list: one evidence per line, empty lines out.
export function lines(text) {
  return String(text).split('\n').map((line) => line.trim()).filter(Boolean);
}

// What a save shows: the files that changed and the reminder to commit.
export function savedNotice(doc) {
  const files = doc.files ?? [];
  const box = el('div', { className: 'saved', 'data-saved': 'true' });
  box.append(el('p', {
    text: files.length > 0 ? `已儲存，改了 ${files.length} 個檔案：` : '已儲存：沒有檔案改變。',
  }));
  if (files.length > 0) {
    box.append(el('ul', {}, ...files.map((file) => el('li', { className: 'line', text: file }))));
  }
  box.append(el('p', { className: 'meta', text: GIT_REMINDER }));
  return box;
}

// The error of a failed save: the reason the server gave, as text.
export function errorNotice(error) {
  const box = el('div', { className: 'notice', role: 'alert', 'data-error': 'true' },
    el('p', { text: `沒有儲存：${error.message}` }));
  if ((error.problems ?? []).length > 0) {
    box.append(el('ul', {}, ...error.problems.map((line) => el('li', { className: 'line', text: line }))));
  }
  return box;
}

function field(spec) {
  let input;
  if (spec.options) {
    input = el('select', { name: spec.name, 'aria-label': spec.label },
      ...spec.options.map(([value, text]) => el('option', { value, text })));
    input.value = spec.value ?? spec.options[0]?.[0] ?? '';
  } else if (spec.rows) {
    input = el('textarea', {
      name: spec.name,
      rows: String(spec.rows),
      placeholder: spec.placeholder,
      'aria-label': spec.label,
    });
    input.value = spec.value ?? '';
  } else {
    input = el('input', {
      name: spec.name,
      type: spec.type ?? 'text',
      placeholder: spec.placeholder,
      readonly: spec.readonly,
      'aria-label': spec.label,
    });
    input.value = spec.value ?? '';
  }
  return { input, label: el('label', { className: 'field' }, el('span', { className: 'meta', text: spec.label }), input) };
}

// One form. `fields` are {name, label, ...}; `build(values)` makes the JSON
// body; `edit` is {canWrite, write(endpoint, body), onSaved(doc)}.
export function editForm(edit, { endpoint, title, submit, fields, build, className = '' }) {
  const parts = fields.map(field);
  const result = el('div', { className: 'save-result', 'aria-live': 'polite' });
  const button = el('button', {
    type: 'submit',
    disabled: !edit.canWrite,
    title: edit.canWrite ? undefined : '沒有指定工作區，不能儲存',
    text: submit,
  });
  const form = el('form', { className: `edit-form ${className}`.trim(), 'data-endpoint': endpoint },
    title ? el('h3', { text: title }) : null,
    ...parts.map((part) => part.label),
    button,
    result);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!edit.canWrite) return;
    const values = Object.fromEntries(fields.map((spec, index) => [spec.name, parts[index].input.value]));
    button.setAttribute('disabled', '');
    result.replaceChildren();
    try {
      const doc = await edit.write(endpoint, build(values));
      await edit.onSaved(doc);
    } catch (error) {
      result.replaceChildren(errorNotice(error));
    } finally {
      if (edit.canWrite) button.removeAttribute('disabled');
    }
  });
  return form;
}

const flatten = (nodes, depth = 0) => nodes.flatMap((node) => [
  [node.id, `${'　'.repeat(depth)}${node.name}（${node.id}）`],
  ...flatten(node.children ?? [], depth + 1),
]);

// The topic of a card, from the topics document (topics --json).
export function topicOf(topics, cardId) {
  const find = (nodes) => {
    for (const node of nodes) {
      if (node.cards.includes(cardId)) return node.id;
      const found = find(node.children ?? []);
      if (found) return found;
    }
    return null;
  };
  return find(topics?.topics ?? []);
}

// The right column of a card: pick its topic from the tree, or add a topic.
export function topicForms(edit, topics, cardId) {
  const box = el('div', { className: 'edit', 'data-edit': 'topic' }, el('h3', { text: '主題' }));
  if (!topics) {
    box.append(el('p', { className: 'empty', text: '主題讀取中' }));
    return box;
  }
  const options = [['', '（未歸類）'], ...flatten(topics.topics)];
  box.append(editForm(edit, {
    endpoint: 'topic-assign',
    submit: '儲存主題',
    fields: [{ name: 'topic', label: '主題', options, value: topicOf(topics, cardId) ?? '' }],
    build: ({ topic }) => ({ card: cardId, topics: topic ? [topic] : [] }),
  }));
  box.append(editForm(edit, {
    endpoint: 'topic-add',
    title: '新增子主題',
    submit: '新增主題',
    fields: [
      { name: 'parent', label: '放在哪個主題下', options: [['', '（最上層）'], ...flatten(topics.topics)] },
      { name: 'id', label: '主題 ID', placeholder: 'injection' },
      { name: 'name', label: '名稱', placeholder: 'Injection' },
    ],
    build: ({ parent, id, name }) => (parent ? { parent, id, name } : { id, name }),
  }));
  return box;
}

const EVIDENCE_HINT = '每行一筆：v:作者年份@標籤#頁碼';

// 修訂 tab: add a revision. The date is the day of the save, set by the
// server; evidence is added and removed by version ID and page.
export function reviseForm(edit, code, prefill = []) {
  return editForm(edit, {
    endpoint: 'island-revise',
    title: '新增修訂',
    submit: '儲存修訂',
    className: 'revise-form',
    fields: [
      { name: 'date', label: '日期（儲存當天，由伺服器記錄）', value: new Date().toISOString().slice(0, 10), readonly: true },
      { name: 'add', label: '增加的證據', rows: 3, placeholder: EVIDENCE_HINT, value: prefill.join('\n') },
      { name: 'remove', label: '移除的證據', rows: 2, placeholder: EVIDENCE_HINT },
    ],
    build: ({ add, remove }) => ({ code, add: lines(add), remove: lines(remove) }),
  });
}

const STATUS_OPTIONS = Object.entries(CLAIM_STATUS_LABELS);

const nextClaimId = (claims) => {
  const used = new Set(claims.map((claim) => claim.id));
  let n = claims.length + 1;
  while (used.has(`c${n}`)) n += 1;
  return `c${n}`;
};

// 主張 tab: add a claim.
export function claimAddForm(edit, code, claims) {
  return editForm(edit, {
    endpoint: 'island-claim-add',
    title: '新增主張',
    submit: '新增主張',
    className: 'claim-add-form',
    fields: [
      { name: 'claim_id', label: '主張 ID', value: nextClaimId(claims) },
      { name: 'text', label: '主張內容', rows: 2 },
      { name: 'status', label: '狀態', options: STATUS_OPTIONS, value: 'open' },
      { name: 'for', label: '支持的證據（卡版本與頁碼）', rows: 2, placeholder: EVIDENCE_HINT },
      { name: 'against', label: '反對的證據（卡版本與頁碼）', rows: 2, placeholder: EVIDENCE_HINT },
    ],
    build: (v) => ({
      code, claim_id: v.claim_id.trim(), text: v.text, status: v.status,
      for: lines(v.for), against: lines(v.against),
    }),
  });
}

// The controls of one claim: change status, attach evidence, retract.
export function claimControls(edit, code, claim) {
  const box = el('div', { className: 'edit claim-edit', 'data-claim': claim.id });
  box.append(editForm(edit, {
    endpoint: 'island-claim-set',
    submit: '改狀態',
    className: 'inline',
    fields: [{ name: 'status', label: '狀態', options: STATUS_OPTIONS, value: claim.status }],
    build: ({ status }) => ({ code, claim_id: claim.id, status }),
  }));
  box.append(editForm(edit, {
    endpoint: 'island-claim-set',
    submit: '附上證據',
    className: 'evidence-form',
    fields: [
      { name: 'for', label: '支持的證據', rows: 2, placeholder: EVIDENCE_HINT },
      { name: 'against', label: '反對的證據', rows: 2, placeholder: EVIDENCE_HINT },
    ],
    build: (v) => ({ code, claim_id: claim.id, for: lines(v.for), against: lines(v.against) }),
  }));
  box.append(editForm(edit, {
    endpoint: 'island-claim-retract',
    submit: '撤回主張',
    className: 'inline retract-form',
    fields: [],
    build: () => ({ code, claim_id: claim.id }),
  }));
  return box;
}

// Header: set the older island that this one builds on (a cycle is an error).
export function buildOnForm(edit, code, islands, builds) {
  const choices = islands.filter((other) => other.code !== code && !builds.includes(other.code))
    .map((other) => [other.code, `${other.title}（${other.code}）`]);
  if (choices.length === 0) return null;
  return editForm(edit, {
    endpoint: 'island-build-on',
    submit: '設定疊建',
    className: 'inline build-on-form',
    fields: [{ name: 'older', label: '疊建在哪座舊島', options: choices }],
    build: ({ older }) => ({ code, older }),
  });
}
