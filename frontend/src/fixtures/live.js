// Sample answer of GET /api/v2/live. Unlike the rest of the sample data it is dated "now" (a live estimate is only ever a minute old).
// ?live=open (default) | losses | closed | pre | pending | stale | missing
const round = (n, d = 2) => Math.round(n * 10 ** d) / 10 ** d

export function createLiveFixture(data, variant, nowMs = Date.now()) {
  if (variant === 'missing') return null
  const sleeves = Object.fromEntries(data.overview.sleeves.map((s) => [s.name, s]))
  const market = variant === 'closed' ? 'closed' : variant === 'pre' ? 'pre' : 'open'
  const sign = variant === 'losses' ? -1 : 1
  // the share each strategy moved, in % (a gain day: Hold +1.4, Hunting +0.9, Crypto +0.6)
  const moves = market === 'open' ? { hold: 1.4 * sign, hunt: 0.9 * sign, crypto: 0.6 * sign } : variant === 'pre' ? { hold: 0, hunt: 0, crypto: 0.4 } : { hold: 0, hunt: 0, crypto: 0 }
  const staleSymbols = variant === 'losses' ? data.hold.positions.slice(-2).map((p) => p.symbol).sort() : []
  const strategies = {}
  for (const k of ['hold', 'hunt', 'crypto']) {
    const s = sleeves[k]
    const official = s.value
    const usd = round(official * moves[k] / 100)
    const positions = variant === 'closed' && k === 'crypto' ? 0 : s.positions_count
    const stale = k === 'hold' ? staleSymbols : []
    strategies[k] = {
      official_value: official, live_value: round(official + usd), change_usd: usd, change_pct: round(usd / official * 100, 3),
      priced: market === 'open' || k === 'crypto' ? positions - stale.length : 0, positions, stale_symbols: stale,
    }
  }
  const total = (key) => round(Object.values(strategies).reduce((n, s) => n + s[key], 0))
  const official = data.overview.total.value
  const usd = round(Object.values(strategies).reduce((n, s) => n + s.change_usd, 0))
  const prices = data.hold.positions.filter((p) => !staleSymbols.includes(p.symbol))
    .map((p, i) => {
      const change = ((i * 37) % 19 - 8) / 4 * sign
      return { symbol: p.symbol, strategy: 'hold', change_pct: round(change, 2), change_usd: round(p.value * change / 100) }
    })
  const asOf = variant === 'pending' ? null : new Date(nowMs - (variant === 'stale' ? 12 * 60_000 : 40_000)).toISOString()
  return {
    as_of: asOf, market,
    total: { official_value: official, live_value: round(official + usd), change_usd: usd, change_pct: round(usd / official * 100, 3) },
    strategies,
    movers: market === 'open' && variant !== 'pending' ? {
      best: prices.filter((r) => r.change_pct > 0).sort((a, b) => b.change_pct - a.change_pct).slice(0, 5),
      worst: prices.filter((r) => r.change_pct < 0).sort((a, b) => a.change_pct - b.change_pct).slice(0, 5),
    } : { best: [], worst: [] },
    prices_at: Object.fromEntries(prices.map((p) => [p.symbol, asOf])),
    note: 'Estimate from current prices. Missing or stale prices keep their recorded close; crypto trades around the clock.',
  }
}
