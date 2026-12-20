import test from 'node:test'
import assert from 'node:assert/strict'
import { coinCards, coinList, coinName, nextStep, ruleChips, ruleModel, slotCount, trendWords } from '../src/data/cryptoRule.js'

const FIXED = { mode: 'fixed_list', coins: ['BTC', 'ETH'], max_positions: 2, slot_pct: 50, entry: 'whenever the trend is up' }

test('coin names: Bitcoin and Ether by name, anything else by symbol', () => {
  assert.equal(coinName('BTC/USDT'), 'Bitcoin'); assert.equal(coinName('eth'), 'Ether'); assert.equal(coinName('SOL/USDT'), 'SOL')
  assert.equal(coinList(['BTC', 'ETH']), 'Bitcoin and Ether'); assert.equal(coinList(['BTC', 'ETH', 'SOL']), 'Bitcoin, Ether and SOL')
  assert.equal(coinList(['BTC']), 'Bitcoin'); assert.equal(coinList(null), '')
})

test('the rule describes itself from the data; a missing rule behaves like the top coins', () => {
  const m = ruleModel(FIXED)
  assert.equal(m.fixed, true); assert.equal(m.whenever, true); assert.equal(m.coinsText, 'Bitcoin and Ether')
  assert.deepEqual(ruleChips(m, 2, 20), ['Bitcoin and Ether', 'Held while the trend is up', '50% each'])
  assert.equal(m.buyWords, 'a coin whenever its trend is up')
  const top = ruleModel({ mode: 'top_coins', coins: [], max_positions: 10, slot_pct: 10, entry: 'on the day the trend turns up' })
  assert.deepEqual(ruleChips(top, 20, 20), ['Top 20 coins', '10 slots']); assert.equal(top.buyWords, 'a coin whose trend turns up')
  const old = ruleModel(undefined, { maxSlots: 10, slotPct: 10 })
  assert.equal(old.fixed, false); assert.equal(old.maxSlots, 10); assert.deepEqual(ruleChips(old, 0, 20), ['Top 20 coins', '10 slots'])
  assert.equal(ruleChips(ruleModel({ ...FIXED, slot_pct: 33.5 }), 2, 2)[2], '33.5% each')
})

test('slot count: the rule number, never below what is held', () => {
  assert.equal(slotCount(2, 0), 2); assert.equal(slotCount(2, 3), 3); assert.equal(slotCount(null, 1), 1); assert.equal(slotCount(undefined, undefined), 0)
})

test('trend and next-step sentences', () => {
  assert.equal(trendWords('bull', 12), 'Trend up for 12 days'); assert.equal(trendWords('bear', 1), 'Trend down for 1 day'); assert.equal(trendWords(null, 3), 'Trend not known yet')
  assert.equal(nextStep({ held: false, state: 'bear', whenever: true }), 'Waiting. The bot buys when the trend turns up.')
  assert.equal(nextStep({ held: true, state: 'bull', whenever: true }), 'Held. The bot sells when the trend turns down.')
  assert.equal(nextStep({ held: false, state: 'bull', whenever: true }), 'The trend is up. The bot buys at the next run.')
  assert.equal(nextStep({ held: false, state: 'bull', whenever: false }), 'Waiting. The bot buys when the trend turns up.')
  assert.match(nextStep({ held: true, state: 'bear', whenever: true }), /sells at the next run/)
  assert.match(nextStep({ held: false, state: null, whenever: true }), /no trend data/i)
})

test('cards follow the rule order, join positions, and survive a missing coin', () => {
  const cards = coinCards(ruleModel(FIXED),
    [{ pair: 'ETH/USDT', state: 'bear', days_since_flip: 49, held: false }, { pair: 'BTC/USDT', state: 'bull', days_since_flip: 6, held: true }],
    [{ pair: 'BTC/USDT', value: 1500 }])
  assert.deepEqual(cards.map((c) => [c.sym, c.name, c.held, c.state]), [['BTC', 'Bitcoin', true, 'bull'], ['ETH', 'Ether', false, 'bear']])
  assert.equal(cards[0].position.value, 1500); assert.equal(cards[0].next, 'Held. The bot sells when the trend turns down.')
  const lonely = coinCards(ruleModel(FIXED), [], [])
  assert.deepEqual(lonely.map((c) => [c.sym, c.state, c.held]), [['BTC', null, false], ['ETH', null, false]])
})
