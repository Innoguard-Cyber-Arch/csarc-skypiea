// The filter box for the islands: status, kind, and the topic an island
// cites. It only builds controls (text nodes) and calls `onChange(filter)`;
// the sky is filtered by labels.js, and the land is never touched.

import { ISLAND_KINDS, ISLAND_STATUSES, defaultFilter } from './labels.js';

const TEXT = {
  active: '進行中', concluded: '已結案', archived: '已封存', once: '一次性', long: '長期',
};

function check(name, set, onChange) {
  const input = document.createElement('input');
  input.type = 'checkbox';
  input.checked = set.has(name);
  input.addEventListener('change', () => {
    if (input.checked) set.add(name);
    else set.delete(name);
    onChange();
  });
  const label = document.createElement('label');
  label.className = 'filter-option';
  const text = document.createElement('span');
  text.textContent = TEXT[name];
  label.append(input, text);
  return label;
}

// Fills `box`, returns { filter, setTopics(ids) }. `filter` is changed in place.
export function mountIslandFilter(box, onChange) {
  const filter = defaultFilter();
  const heading = document.createElement('h2');
  heading.textContent = '篩選島';
  const status = document.createElement('div');
  status.append(...ISLAND_STATUSES.map((s) => check(s, filter.statuses, () => onChange(filter))));
  const kind = document.createElement('div');
  kind.append(...ISLAND_KINDS.map((k) => check(k, filter.kinds, () => onChange(filter))));
  const select = document.createElement('select');
  select.setAttribute('aria-label', '引用的主題');
  select.addEventListener('change', () => {
    filter.topic = select.value;
    onChange(filter);
  });
  box.replaceChildren(heading, status, kind, select);
  function setTopics(ids) {
    const first = document.createElement('option');
    first.value = '';
    first.textContent = '所有主題';
    select.replaceChildren(first, ...ids.map((id) => {
      const option = document.createElement('option');
      option.value = id;
      option.textContent = id;
      return option;
    }));
    select.value = ids.includes(filter.topic) ? filter.topic : '';
    filter.topic = select.value;
  }
  return { filter, setTopics };
}
