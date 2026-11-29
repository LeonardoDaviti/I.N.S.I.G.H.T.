import assert from 'node:assert/strict';
import test from 'node:test';

import { batchYears, lateBatches } from './lateBatches.ts';

const found = '2026-11-29T04:15:00Z';
const row = (id: string, source: string, published: string | null, sort = found) => ({
  id, source_id: source, source_display_name: source === 's' ? 'Stripe Newsroom' : 'Other', sort_at: sort, published_at: published,
});

test('three or more old finds of one source in a row fold; a fresh post or another source breaks the run (0286)', () => {
  const items = [
    row('new', 'o', found),
    row('a', 's', '2023-02-23T00:00:00Z'), row('b', 's', '2023-01-27T00:00:00Z'), row('c', 's', '2022-11-30T00:00:00Z'),
    row('fresh', 's', found),
    row('d', 's', '2023-05-03T00:00:00Z'), row('e', 's', '2023-05-04T00:00:00Z'),   // two: no fold
  ];
  const batches = lateBatches(items);
  assert.equal(batches.length, 1);
  assert.deepEqual(batches[0].ids, ['a', 'b', 'c']);
  assert.equal(batches[0].source, 'Stripe Newsroom');
  assert.equal(batchYears(batches[0]), '2022–2023');
  assert.equal(batchYears({ from: '2023-01-01', to: '2023-05-01' }), '2023');
});
