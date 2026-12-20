import test from 'node:test'
import assert from 'node:assert/strict'
import { FILTERS, filterCounts, filterGroups, foldable, heroWords, progressModel, readinessModel, windowWords } from '../src/data/readiness.js'

const item = (key, state, extra = {}) => ({ key, group: 'x', title: key, state, detail: 'd', progress: null, source: 'computed', ...extra })
const data = {
  as_of: '2026-11-27T03:00:00+00:00', window_days: 14, disclaimer: 'Facts, not advice.',
  groups: [
    { key: 'machine', title: 'The bot as a machine', items: [item('uptime', 'not_yet', { progress: { have: 1, need: 14 } }), item('backups', 'done'), item('problems', 'attention')] },
    { key: 'evidence', title: 'The evidence', items: [item('evidence_hold', 'attention', { source: 'manual' })] },
    { key: 'owner', title: 'Your part', items: [item('live_key', 'weird')] },
  ],
}

test('the model counts what it shows and puts items that need a look first', () => {
  const m = readinessModel(data)
  assert.deepEqual(m.counts, { done: 1, not_yet: 2, attention: 2 }) // an unknown state counts as not yet
  assert.equal(m.total, 5)
  assert.deepEqual(m.groups[0].items.map((i) => i.key), ['problems', 'uptime', 'backups'])
  assert.equal(m.groups[2].look, 'yours'); assert.equal(m.groups[1].items[0].manual, true)
  assert.equal(readinessModel(null).ready, false); assert.deepEqual(readinessModel({ groups: [] }).groups, [])
})

test('hero words are plain counts in a fixed order', () => {
  assert.equal(heroWords({ done: 1, not_yet: 17, attention: 2 }), '1 met, 17 not yet, 2 need a look')
  assert.equal(heroWords({ done: 0, not_yet: 3, attention: 1 }), '0 met, 3 not yet, 1 needs a look')
  assert.equal(windowWords(14), 'Looks at the last 14 days'); assert.equal(windowWords(null), '')
})

test('a count shows have of need, never past the end, with ticks only for short counts', () => {
  const p = progressModel({ key: 'crypto_checks', progress: { have: 1, need: 20 } })
  assert.equal(p.text, '1 of 20 nightly checks'); assert.equal(p.ticks.length, 20); assert.equal(p.ticks.filter(Boolean).length, 1)
  assert.equal(progressModel({ key: 'hold_rebalances', progress: { have: 0, need: 2 } }).text, '0 of 2 monthly rebalances')
  assert.equal(progressModel({ key: 'daily_checks', progress: { have: 9, need: 5 } }).ticks.filter(Boolean).length, 5)
  assert.equal(progressModel({ key: 'unknown_key', progress: { have: 2, need: 4 } }).text, '2 of 4')
  assert.equal(progressModel({ key: 'big', progress: { have: 2, need: 90 } }).ticks, null)
  assert.equal(progressModel({ key: 'a', progress: null }), null); assert.equal(progressModel({ key: 'a', progress: { have: 1, need: 0 } }), null)
})

test('filters keep only one state and drop empty groups', () => {
  const m = readinessModel(data)
  assert.equal(filterGroups(m.groups, 'all').length, 3)
  const need = filterGroups(m.groups, 'attention')
  assert.deepEqual(need.map((g) => g.items.length), [1, 1])
  assert.equal(filterGroups(m.groups, 'done').length, 1)
  assert.deepEqual(FILTERS.map((f) => f.value), ['all', 'not_yet', 'attention', 'done'])
  assert.deepEqual(filterCounts(m.counts, m.total), { all: 5, not_yet: 2, attention: 2, done: 1 })
})

test('only long sentences fold, and never one that needs a look', () => {
  const long = 'x'.repeat(300)
  assert.equal(foldable({ state: 'not_yet', detail: long }), true)
  assert.equal(foldable({ state: 'attention', detail: long }), false)
  assert.equal(foldable({ state: 'not_yet', detail: 'short' }), false)
})
