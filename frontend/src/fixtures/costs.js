// Sample for GET /api/v2/costs: 37 stock orders, the 12 newest with a saved quote. ?costs=unmeasured gives the real state today (no quote saved yet).
const SYMS = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'CSCO', 'AVGO', 'TSM', 'LIN', 'LLY', 'UNP', 'TJX', 'AMD', 'COP', 'MRVL', 'ABBV', 'ADI', 'JNJ', 'KLAC', 'QCOM', 'CSX']
const SPREAD = { AAPL: 1.5, MSFT: 1.8, NVDA: 2.2, GOOGL: 2.5, CSCO: 4, AVGO: 5, TSM: 6, LIN: 9, LLY: 8, UNP: 7, TJX: 6, AMD: 5, COP: 12, MRVL: 14, ABBV: 6, ADI: 9, JNJ: 3, KLAC: 18, QCOM: 7, CSX: 11 }

export function createCostsFixture(anchorIso, variant) {
  const anchor = Date.parse(anchorIso)
  const measuredCount = variant === 'unmeasured' ? 0 : 12
  const orders = Array.from({ length: 37 }, (_, i) => {
    const sym = SYMS[i % SYMS.length]
    const strategy = i % 4 === 3 ? 'hunt' : 'hold'
    const side = i % 5 === 4 ? 'sell' : 'buy'
    const mid = 40 + ((i * 37) % 260) + 0.37
    const qty = Math.max(1, Math.round(2600 / mid))
    const spreadBps = SPREAD[sym]
    const bid = mid * (1 - spreadBps / 20000), ask = mid * (1 + spreadBps / 20000)
    // a paper fill lands near the middle: sometimes a little inside, sometimes a little worse
    const slip = ((i % 3) - 1) * mid * 0.0004
    const fill = Number((mid + (side === 'buy' ? 1 : -1) * (mid * spreadBps / 40000) + slip).toFixed(4))
    const measured = i < measuredCount
    const costUsd = (side === 'buy' ? fill - mid : mid - fill) * qty
    return {
      at: new Date(anchor - i * 3.1 * 3_600_000).toISOString(), strategy, symbol: sym, side, quantity: qty, fill_price: fill, traded_usd: Number((qty * fill).toFixed(2)),
      ref: measured ? { bid: Number(bid.toFixed(4)), ask: Number(ask.toFixed(4)), mid: Number(mid.toFixed(4)), usable: true } : null,
      spread_bps: measured ? spreadBps : null, cost_vs_mid_bps: measured ? Number(((costUsd / (qty * mid)) * 10000).toFixed(2)) : null, cost_vs_mid_usd: measured ? Number(costUsd.toFixed(2)) : null,
      beyond_quote_bps: measured ? 0 : null, expected_real_cost_bps: measured ? spreadBps / 2 : null,
    }
  })
  const summarise = (list) => {
    const m = list.filter((o) => o.ref)
    const traded = list.reduce((a, o) => a + o.traded_usd, 0)
    const mTraded = m.reduce((a, o) => a + o.traded_usd, 0)
    const expUsd = m.reduce((a, o) => a + (o.traded_usd * o.expected_real_cost_bps) / 10000, 0)
    const widest = new Map()
    for (const o of m) widest.set(o.symbol, Math.max(widest.get(o.symbol) ?? 0, o.spread_bps))
    const sorted = [...m.map((o) => o.spread_bps)].sort((a, b) => a - b)
    return {
      orders: list.length, orders_with_reference: m.length, unreadable_orders: 0, traded_usd: Number(traded.toFixed(2)),
      median_spread_bps: m.length ? sorted[Math.floor(sorted.length / 2)] : null,
      value_weighted_expected_real_cost_bps: m.length ? Number(((expUsd / mTraded) * 10000).toFixed(2)) : null,
      // the API scales what the measured orders would cost to everything traded; here the measured orders' own share is enough for a sample
      expected_real_cost_usd: m.length ? Number(((expUsd / mTraded) * traded).toFixed(2)) : null,
      paper_cost_vs_mid_usd: m.length ? Number(m.reduce((a, o) => a + o.cost_vs_mid_usd, 0).toFixed(2)) : null,
      worst: [...widest].sort((a, b) => b[1] - a[1]).slice(0, 5).map(([symbol, spread_bps]) => ({ symbol, spread_bps })),
    }
  }
  return { as_of: anchorIso, summary: { overall: summarise(orders), hold: summarise(orders.filter((o) => o.strategy === 'hold')), hunt: summarise(orders.filter((o) => o.strategy === 'hunt')) }, orders }
}
