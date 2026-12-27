// Stale islands (no imports, so node can run it): the marker for new documents since the last revision, the
// list behind it, and the button that starts a new revision from that list.
// It only reads /api/stale (island stale --json) and fills the revision form;
// it writes nothing and never edits a claim. Every text goes through
// textContent, never innerHTML.

export const staleOf = (doc, code) => (doc?.islands ?? []).find((row) => row.code === code) ?? null;

export const staleCount = (row) => (row?.cards ?? []).length;

// 自 r<N> 以來有 <M> 張新文獻
export const staleLabel = (row) => `自 r${row.revision} 以來有 ${staleCount(row)} 張新文獻`;

// The evidence lines a new revision starts with: one version per new card.
export function staleEvidence(row) {
  return (row?.cards ?? []).map((card) => card.evidence).filter(Boolean);
}

// The name of a floating island with its marker (a dot and the count).
export function markedLabel(island, doc) {
  const count = staleCount(staleOf(doc, island.code));
  const name = island.label ?? island.code;
  return count > 0 ? `● ${name}（${count} 張新文獻）` : name;
}

// The sky with the marker on each stale island; the input is not changed.
export function markSky(sky, doc) {
  if (!sky || !Array.isArray(sky.islands) || !doc) return sky;
  return { ...sky, islands: sky.islands.map((island) => ({ ...island, label: markedLabel(island, doc) })) };
}
