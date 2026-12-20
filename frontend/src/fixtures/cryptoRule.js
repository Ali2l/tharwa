// Sample Crypto rule states. `top` is the existing 20-coin fixture, unchanged except for its `rule`; `fixed` follows Bitcoin and Ether.
// ?crypto=fixed | top picks one (default: the full sample is `top`, the empty sample just-launched `fixed` with both coins waiting).
export function applyCryptoRule(data, variant) {
  const crypto = data.crypto
  if (variant !== 'fixed') {
    crypto.rule = { mode: 'top_coins', coins: [], max_positions: 10, slot_pct: 10, entry: 'on the day the trend turns up' }
    return
  }
  const held = variant === 'fixed' && data.overview.sleeves.find((s) => s.name === 'crypto')?.value > 20000 // the empty sample starts in cash
  const btc = (crypto.positions ?? []).find((p) => p.pair === 'BTC/USDT')
  crypto.rule = { mode: 'fixed_list', coins: ['BTC', 'ETH'], max_positions: 2, slot_pct: 50, entry: 'whenever the trend is up' }
  const keep = Boolean(btc) || held
  crypto.positions = keep && btc ? [btc] : []
  crypto.universe = [
    { pair: 'BTC/USDT', state: keep && btc ? 'bull' : 'bear', days_since_flip: keep && btc ? 6 : 40, held: keep && Boolean(btc), volume_rank: null },
    { pair: 'ETH/USDT', state: 'bear', days_since_flip: 49, held: false, volume_rank: null },
  ]
  const s = data.overview.sleeves.find((x) => x.name === 'crypto')
  if (s) s.positions_count = crypto.positions.length
}
