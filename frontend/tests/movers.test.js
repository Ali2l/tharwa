import test from 'node:test'
import assert from 'node:assert/strict'
import { moveRows } from '../src/pages/Reports/derive.js'
import { contextLine, moverList, moversModel, reasonWords } from '../src/pages/Reports/movers.js'

const m = (symbol, ret, extra = {}) => ({ symbol, ret_5d: ret, had_thesis: false, held_hunt: false, held_hold: false, why_not: 'not_seen', ...extra })
const REPORT = { missed_opportunities: [
  m('A', 0.3, { why_not: 'seen_not_chosen' }), m('B', 0.2), m('C', 0.25), m('D', 0.1, { held_hold: true, why_not: 'held' }),
  m('E', -0.1), m('F', -0.2, { held_hunt: true, why_not: 'held' }), m('G', 0.15, { had_thesis: true, why_not: 'thesis_waiting' }),
] }

test('three plain numbers: owned, not owned and rose, not owned and fell', () => {
  const t = moversModel(moveRows(REPORT))
  assert.equal(t.owned, 3) // D (Hold), F (Hunting), G (an idea waiting)
  assert.equal(t.notOwnedRose, 3); assert.equal(t.notOwnedFell, 1); assert.equal(t.total, 7)
})

test('the missed ones split by reason, in plain words', () => {
  const t = moversModel(moveRows(REPORT))
  assert.deepEqual(t.reasons.map((r) => [r.label, r.count]), [['Looked at, no idea written', 1], ['Never looked at', 2]])
  assert.deepEqual(moversModel([]).reasons, []); assert.equal(moversModel(null).total, 0)
})

test('context line: how often the analyst ran, with the caveat for none or one', () => {
  assert.equal(contextLine(1), 'The analyst ran once this week, so few or none could be caught.')
  assert.equal(contextLine(0), 'The analyst did not run this week, so few or none could be caught.')
  assert.equal(contextLine(5), 'The analyst ran 5 times this week.')
  assert.equal(contextLine(undefined), null); assert.equal(contextLine('x'), null)
})

test('the list: reason in plain words and a tone per stock', () => {
  const list = moverList(moveRows(REPORT))
  const by = Object.fromEntries(list.map((r) => [r.symbol, r]))
  assert.equal(by.A.words, 'Looked at, no idea written'); assert.equal(by.B.words, 'Never looked at'); assert.equal(by.D.words, 'Owned by Hold'); assert.equal(by.F.words, 'Owned by Hunting')
  assert.equal(by.G.words, 'Idea written'); assert.equal(by.A.tone, 'missed'); assert.equal(by.E.tone, 'avoided'); assert.equal(by.D.tone, 'owned')
  assert.equal(reasonWords({ hunt: true, hold: true, reason: { key: 'held' } }), 'Owned by Hunting and Hold')
})
