import test from 'node:test'
import assert from 'node:assert/strict'
import { bpsToPct, costOrders, costShare, costsModel, measuredWords, pctWords, strategyLine, widestGaps } from '../src/pages/Reports/costs.js'

const S = { orders: 37, orders_with_reference: 12, unreadable_orders: 0, traded_usd: 73709.25, median_spread_bps: 4, value_weighted_expected_real_cost_bps: 5.6, expected_real_cost_usd: 41.3, paper_cost_vs_mid_usd: 12.5, worst: [{ symbol: 'ABC', spread_bps: 31 }, { symbol: 'XYZ', spread_bps: null }] }

test('basis points become percent', () => {
  assert.equal(bpsToPct(5), 0.05); assert.equal(bpsToPct(null), null); assert.equal(bpsToPct('x'), null)
  assert.equal(pctWords(0.056), '0.06%'); assert.equal(pctWords(0.001), '<0.01%'); assert.equal(pctWords(null), '–')
})

test('the share of money traded comes from the dollars, else from the weighted figure', () => {
  assert.ok(Math.abs(costShare(S) - 0.056) < 0.001)
  assert.equal(costShare({ value_weighted_expected_real_cost_bps: 7 }), 0.07); assert.equal(costShare({}), null)
})

test('a strategy line is known only when an order had a quote', () => {
  const l = strategyLine(S); assert.equal(l.known, true); assert.equal(Math.round(l.usd), 41); assert.equal(l.measured, 12)
  const none = strategyLine({ orders: 25, orders_with_reference: 0, traded_usd: 73709, expected_real_cost_usd: null })
  assert.equal(none.known, false); assert.equal(none.usd, null); assert.equal(none.pct, null)
  assert.equal(strategyLine(undefined).orders, 0)
})

test('plain words for how many orders were measured', () => {
  assert.equal(measuredWords(strategyLine(S)), '12 of 37 orders measured; older orders have no quote saved.')
  assert.equal(measuredWords(strategyLine({ orders: 5, orders_with_reference: 5 })), '5 of 5 orders measured.')
  assert.equal(measuredWords(strategyLine({ orders: 1, orders_with_reference: 0 })), '0 of 1 order measured; older orders have no quote saved.')
  assert.equal(measuredWords(strategyLine({ orders: 29, orders_with_reference: 3, orders_wide_quote: 1 })), '3 of 29 orders measured; 1 set aside because its quote was too wide to trust; older orders have no quote saved.')
  assert.equal(measuredWords(strategyLine({ orders: 4, orders_with_reference: 3, orders_wide_quote: 1 })), '3 of 4 orders measured; 1 set aside because its quote was too wide to trust.')
  assert.equal(measuredWords(strategyLine({ orders: 5, orders_with_reference: 3, orders_wide_quote: 2 })), '3 of 5 orders measured; 2 set aside because their quotes were too wide to trust.')
  assert.equal(measuredWords(strategyLine({})), 'No orders yet.')
})

test('widest gaps in percent, and orders from either response shape', () => {
  assert.deepEqual(widestGaps(S), [{ symbol: 'ABC', pct: 0.31 }])
  const flat = { at: '2026-11-28T15:00:00Z', strategy: 'hold', symbol: 'A', side: 'buy', fill_price: 10.02, traded_usd: 100, ref: { bid: 9.98, ask: 10.02, mid: 10, usable: true }, cost_vs_mid_usd: 0.2, cost_vs_mid_bps: 20 }
  const nested = { ...flat, cost_vs_mid_usd: undefined, cost_vs_mid_bps: undefined, cost: { cost_vs_mid_usd: 0.2, cost_vs_mid_bps: 20 } }
  for (const o of costOrders([flat, nested])) { assert.equal(o.measured, true); assert.equal(o.costUsd, 0.2); assert.equal(o.costPct, 0.2); assert.equal(o.bid, 9.98) }
  const un = costOrders([{ at: '2026-11-25T15:00:00Z', strategy: 'hunt', symbol: 'B', side: 'sell', fill_price: 5, traded_usd: 50, ref: null }])[0]
  assert.equal(un.measured, false); assert.equal(un.costUsd, null); assert.equal(un.strategy, 'hunt'); assert.equal(un.side, 'sell')
  assert.equal(costOrders({ ref: usable => 1 }).length, 0)
  assert.equal(costOrders([{ symbol: 'C', fill_price: 1, ref: { bid: 1, ask: 2, usable: false } }])[0].measured, false)
  const wide = costOrders([{ ...flat, symbol: 'EOG', ref: { bid: 144.92, ask: 162.75, usable: false, reason: 'wide_quote' } }])[0]
  assert.equal(wide.measured, false); assert.equal(wide.costUsd, null); assert.equal(wide.costPct, null)
  assert.equal(wide.bid, 144.92); assert.equal(wide.ask, 162.75); assert.equal(wide.unmeasuredLabel, 'quote too wide'); assert.equal(wide.unmeasuredTitle, 'This quote was too wide to trust')
  assert.equal(un.unmeasuredLabel, 'not measured'); assert.equal(un.unmeasuredTitle, 'No quote was saved for this order')
})

test('the model: a headline when measured, the empty words (with the real date) when not', () => {
  const m = costsModel({ summary: { overall: S, hold: S, hunt: { orders: 0 } }, orders: [] }, '2026-12-01')
  assert.equal(m.empty, false); assert.equal(m.headline, 'About $41 on $73,709 traded: 0.06%'); assert.deepEqual(m.strategies.map((x) => x.key), ['hold'])
  const e = costsModel({ summary: { overall: { orders: 25, orders_with_reference: 0, traded_usd: 73709 } }, orders: [] }, '2026-12-01')
  assert.equal(e.empty, true); assert.equal(e.headline, null); assert.equal(e.emptyWords, 'No measured orders yet. Measuring starts with the next orders (Hold’s monthly check on 1 Dec).')
  assert.equal(costsModel(null, null).emptyWords, 'No measured orders yet. Measuring starts with the next orders.')
})
