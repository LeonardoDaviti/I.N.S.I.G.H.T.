import test from 'node:test';
import assert from 'node:assert/strict';

import { countsLabel, middleTruncate, plural, pluralOf } from './format.ts';

test('a noun\'s regular plural: never "entitys" (0308)', () => {
  assert.equal(plural(77120, 'entity'), '77,120 entities');
  assert.equal(plural(1, 'entity'), '1 entity');
  assert.equal(plural(3, 'day'), '3 days');
  assert.equal(plural(2, 'match'), '2 matches');
  assert.equal(plural(2, 'reply'), '2 replies');
  assert.equal(plural(2, 'story', 'stories'), '2 stories');
  assert.equal(pluralOf('post'), 'posts');
  assert.equal(pluralOf('box'), 'boxes');
  assert.equal(pluralOf('key'), 'keys');
});

test('plural and middleTruncate', () => {
  assert.equal(plural(1, 'source'), '1 source');
  assert.equal(plural(12847, 'post'), '12,847 posts');
  assert.equal(middleTruncate('abcdefghij', 7), 'abc…hij');
});

test('countsLabel: a Hacker News row\'s counts (issue 0070)', () => {
  assert.equal(countsLabel({ points: 1675, comments: 1628 }), '1,675 points · 1,628 comments');
  assert.equal(countsLabel({ points: 1, comments: 0 }), '1 point · 0 comments');
});
