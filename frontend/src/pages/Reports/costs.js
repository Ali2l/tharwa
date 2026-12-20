// Pure logic for "What trading costs": the bot saves the price buyers offered and sellers asked when it sends an order. The gap is a real cost
// of trading, and a real-money order typically pays about half of it. Costs are shown in dollars and percent, never in basis points.
import { finiteNumber, parseDate } from '../../utils/format.js'
import { dayMonth } from '../../utils/figures.js'

/** 1 basis point = 0.01 percent. */
export const bpsToPct = (bps) => { const v = finiteNumber(bps); return v == null ? null : v / 100 }

/** The share of the money traded, in percent, from the dollars; the API's value-weighted figure when the dollars cannot say. */
export function costShare(s) {
  const usd = finiteNumber(s?.expected_real_cost_usd), traded = finiteNumber(s?.traded_usd)
  if (usd != null && traded != null && traded > 0) return (usd / traded) * 100
  return bpsToPct(s?.value_weighted_expected_real_cost_bps)
}

/** One strategy's line: what it traded, how many orders were measured, the likely real cost. `known` is false when no order had a quote. */
export function strategyLine(s) {
  const orders = finiteNumber(s?.orders) ?? 0, measured = finiteNumber(s?.orders_with_reference) ?? 0
  const known = measured > 0 && finiteNumber(s?.expected_real_cost_usd) != null
  return {
    orders, measured, known, traded: finiteNumber(s?.traded_usd), usd: known ? finiteNumber(s.expected_real_cost_usd) : null, pct: known ? costShare(s) : null,
    paperUsd: finiteNumber(s?.paper_cost_vs_mid_usd), unreadable: finiteNumber(s?.unreadable_orders) ?? 0, wideQuotes: finiteNumber(s?.orders_wide_quote) ?? 0,
    gapPct: bpsToPct(s?.median_spread_bps),
  }
}

/** Explain measured orders, quotes set aside, and older orders without saved quotes. */
export function measuredWords(line) {
  if (!line.orders) return 'No orders yet.'
  const base = `${line.measured} of ${line.orders} ${line.orders === 1 ? 'order' : 'orders'} measured`
  const wide = line.wideQuotes ?? 0
  const setAside = wide > 0 ? `; ${wide} set aside because ${wide === 1 ? 'its quote was' : 'their quotes were'} too wide to trust` : ''
  const missing = line.measured + wide < line.orders ? '; older orders have no quote saved' : ''
  return `${base}${setAside}${missing}.`
}

/** The stocks with the widest gaps between what buyers offered and sellers asked. */
export const widestGaps = (s) => (Array.isArray(s?.worst) ? s.worst : []).map((w) => ({ symbol: w.symbol, pct: bpsToPct(w.spread_bps) })).filter((w) => w.pct != null)

/** Orders for the table, newest first. The cost block may sit under `cost` or directly on the order. */
export function costOrders(orders) {
  return (Array.isArray(orders) ? orders : []).map((o, i) => {
    const c = o?.cost ?? o ?? {}
    const ref = o?.ref
    const usable = Boolean(ref) && ref.usable !== false
    const wide = ref?.reason === 'wide_quote'
    const usd = finiteNumber(c.cost_vs_mid_usd)
    return {
      id: `${o?.at ?? ''}|${o?.symbol ?? ''}|${i}`, at: parseDate(o?.at), strategy: o?.strategy === 'hunt' ? 'hunt' : 'hold', symbol: o?.symbol ?? '–', side: o?.side === 'sell' ? 'sell' : 'buy',
      price: finiteNumber(o?.fill_price), traded: finiteNumber(o?.traded_usd), bid: finiteNumber(ref?.bid), ask: finiteNumber(ref?.ask),
      costUsd: usable ? usd : null, costPct: usable ? bpsToPct(c.cost_vs_mid_bps) : null, measured: usable && usd != null,
      unmeasuredLabel: wide ? 'quote too wide' : 'not measured', unmeasuredTitle: wide ? 'This quote was too wide to trust' : 'No quote was saved for this order',
    }
  })
}

/** Everything the section needs. `nextRebalance` ('YYYY-MM-DD') only words the empty state. */
export function costsModel(data, nextRebalance) {
  const s = data?.summary ?? {}
  const overall = strategyLine(s.overall), hold = strategyLine(s.hold), hunt = strategyLine(s.hunt)
  const when = /^\d{4}-\d{2}-\d{2}$/.test(String(nextRebalance ?? '')) ? ` (Hold’s monthly check on ${dayMonth(nextRebalance)})` : ''
  return {
    overall, strategies: [{ key: 'hold', ...hold }, { key: 'hunt', ...hunt }].filter((x) => x.orders > 0), gaps: widestGaps(s.overall), orders: costOrders(data?.orders),
    empty: !overall.known, emptyWords: `No measured orders yet. Measuring starts with the next orders${when}.`,
    headline: overall.known ? `About ${usdWords(overall.usd)} on ${usdWords(overall.traded)} traded: ${pctWords(overall.pct)}` : null,
  }
}
const usdWords = (v) => (v == null ? '–' : `$${Math.round(v).toLocaleString('en-US')}`)
/** 0.06 -> "0.06%". Small costs keep two decimals. */
export const pctWords = (p) => (p == null ? '–' : `${p < 0.005 && p > 0 ? '<0.01' : p.toFixed(2)}%`)
