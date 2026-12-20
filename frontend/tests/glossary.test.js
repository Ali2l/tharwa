import test from 'node:test'
import assert from 'node:assert/strict'
import { BANNED, COMPARED_WITH, TERMS, bannedIn, comparedWith, hint, label } from '../src/data/glossary.js'

test('no label or hint in the glossary uses a word a non-specialist would not know', () => {
  for (const [key, t] of Object.entries(TERMS)) {
    assert.deepEqual(bannedIn(t.label), [], `label of ${key}`)
    assert.deepEqual(bannedIn(t.hint), [], `hint of ${key}`)
  }
  for (const v of Object.values(COMPARED_WITH)) assert.deepEqual(bannedIn(v), [])
})

test('the ban list catches the jargon, whole words only', () => {
  assert.deepEqual(bannedIn('Beat the benchmark'), ['benchmark']); assert.deepEqual(bannedIn('By conviction, and a thesis'), ['thesis', 'conviction'])
  assert.deepEqual(bannedIn('Mixed up, flipped, an intention'), []) // not the whole words flip or intent
  assert.ok(BANNED.includes('sleeve') && BANNED.includes('ledger'))
})

test('every strategy has a name for what it is compared with', () => {
  assert.equal(comparedWith('hold'), 'the halal list'); assert.equal(comparedWith('hunt'), 'the S&P 500'); assert.equal(comparedWith('crypto'), 'holding Bitcoin'); assert.equal(comparedWith('x'), 'its comparison')
  assert.equal(label('compared'), 'Compared with'); assert.equal(label('worstDrop'), 'Worst drop'); assert.match(hint('worstDrop'), /biggest fall/); assert.equal(label('nope'), '')
})

import { plainWords } from '../src/data/derive.js'
test('text from the bot is cleaned of jargon before it reaches the screen', () => {
  assert.equal(plainWords('AI judge ok'), 'the analyst ok')
  assert.deepEqual(bannedIn(plainWords('Thesis opened. Sleeve paused. Judge: trigger not yet. High conviction, a drawdown and momentum vs the benchmark in the universe.')), [])
})
