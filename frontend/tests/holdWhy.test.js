import test from 'node:test'
import assert from 'node:assert/strict'
import { STATUS, flagWords, howPicks, isLeaving, statusOf, whyModel } from '../src/pages/Hold/why.js'

const RULE = { group_size: 60, holdings: 25, keep_rank: 40, quality: 'return on equity', trend: 'price change over 12 months, ignoring the latest month', next_rebalance: '2026-12-01' }
const WHY = {
  bought: { date: '2026-11-25', price: 120.5, rank: 3, of: 60, roe: 0.61, momentum: 3.25, quality_better_than_pct: 80, trend_better_than_pct: 97, reason: 'top_25' },
  now: { rank: 3, of: 60, roe: 0.62, momentum: 3.3, quality_better_than_pct: 81, trend_better_than_pct: 97, as_of: '2026-11-27' },
  status: 'keep_top', flags: [], sentence: 'Bought on 25 Nov at rank 3 of 60. Today it ranks 3, so it stays.',
}

test('statuses speak plainly, and only leaving stocks count as leaving', () => {
  assert.equal(STATUS.keep_band.label, 'Kept, but would not be bought today')
  assert.equal(STATUS.off_list.label, 'Left the halal list: will be sold at the next daily check')
  assert.equal(statusOf({ why: { status: 'keep_top' } }), 'keep_top'); assert.equal(statusOf({ why: { status: 'weird' } }), null); assert.equal(statusOf({}), null)
  assert.equal(isLeaving({ why: { status: 'leaving' } }), true); assert.equal(isLeaving({ why: { status: 'off_list' } }), true); assert.equal(isLeaving({ why: { status: 'keep_band' } }), false)
})

test('the reason panel: the sentence, two meters per moment, a rank strip', () => {
  const m = whyModel({ symbol: 'X', why: WHY }, RULE)
  assert.equal(m.hasWhy, true); assert.equal(m.sentence, WHY.sentence); assert.equal(m.statusInfo.tone, 'up')
  assert.equal(m.then.quality.words, 'Better than 80% of the 60'); assert.equal(m.then.trend.words, 'Better than 97% of the 60'); assert.equal(m.then.trend.value, '+325%'); assert.equal(m.then.quality.value, '61%')
  assert.equal(m.then.reason, 'Bought as one of the best-ranked'); assert.equal(m.now.rank, 3)
  assert.equal(m.strip.total, 60); assert.equal(m.strip.buy, 25); assert.equal(m.strip.keep, 40); assert.equal(m.strip.then, 2 / 59)
})

test('missing pieces stay missing, and a stock without `why` still gets a panel', () => {
  const nulls = whyModel({ why: { bought: { date: '2026-11-25', rank: 7, of: 60, roe: null, momentum: 0.2, quality_better_than_pct: null, trend_better_than_pct: 40 }, now: { rank: null, of: 60 }, status: 'unknown', flags: ['no_quality_data'], sentence: 'x' } }, RULE)
  assert.equal(nulls.then.quality.fill, null); assert.equal(nulls.then.quality.words, 'Not known'); assert.equal(nulls.then.trend.fill, 0.4); assert.equal(nulls.strip.now, null)
  assert.match(nulls.flags[0], /Ranked on trend alone/)
  const old = whyModel({ symbol: 'AAPL', rank: 9, roe: 1.18, momentum: 0.28, flags: [] }, null)
  assert.equal(old.hasWhy, false); assert.equal(old.then, null); assert.equal(old.status, null)
  assert.match(old.sentence, /Today it ranks 9/); assert.equal(old.now.quality.value, '118%'); assert.match(old.now.trend.words, /not known yet/); assert.equal(old.strip, null)
  assert.match(whyModel({}, null).sentence, /not recorded why/)
  assert.match(flagWords('no_trend_data'), /Ranked on quality alone/)
})

test('how Hold picks: written from the rule, nothing without one', () => {
  const s = howPicks(RULE)
  assert.deepEqual(s.map((x) => x.key), ['group', 'measures', 'buy', 'keep'])
  assert.equal(s[0].text, 'Each month Hold ranks the 60 largest halal stocks.'); assert.equal(s[2].text, 'The best 25 are bought.')
  assert.match(s[3].text, /ranks 40 or better/); assert.match(s[3].text, /Next rebalance: 1 Dec\./)
  assert.equal(howPicks(null), null); assert.equal(howPicks({ group_size: 60 }), null)
  assert.doesNotMatch(howPicks({ ...RULE, next_rebalance: 'soon' })[3].text, /Next rebalance/)
})
