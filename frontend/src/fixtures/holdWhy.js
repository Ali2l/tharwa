// Sample for the Hold "why" data: the top-level `rule` and a `why` on every position. Most stocks stay; the last three show the other
// statuses (kept in the band, leaving at the next rebalance, left the halal list). Percentiles come from the sample's own 60-stock ranking.
const pctBetter = (list, v) => (v == null ? null : Math.round((list.filter((x) => x != null && x < v).length / Math.max(1, list.filter((x) => x != null).length - 1)) * 100))
const WORDS = (s) => s.charAt(0).toUpperCase() + s.slice(1)

export function applyHoldWhy(data) {
  const hold = data.hold
  if (!hold?.positions?.length) return
  const ranking = hold.ranking ?? []
  const roes = ranking.map((r) => r.roe ?? null), moms = ranking.map((r) => r.momentum ?? null)
  const of = ranking.length || 60
  hold.rule = { group_size: of, holdings: 25, keep_rank: 40, quality: 'return on equity', trend: 'price change over 12 months, ignoring the latest month', next_rebalance: hold.next_rebalance_date ?? '2026-12-01' }
  const date = hold.last_rebalance?.date ?? '2026-11-25'
  const day = (iso) => new Date(`${iso}T12:00:00Z`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })
  const ordered = [...hold.positions].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99))
  const tail = ordered.slice(-3).map((p) => p.symbol)
  for (const p of hold.positions) {
    const bq = pctBetter(roes, p.roe), bt = pctBetter(moms, p.momentum)
    const special = p.symbol === tail[0] ? 'keep_band' : p.symbol === tail[1] ? 'leaving' : p.symbol === tail[2] ? 'off_list' : 'keep_top'
    const nowRank = special === 'keep_band' ? 31 : special === 'leaving' ? 47 : special === 'off_list' ? null : p.rank
    const boughtRank = special === 'keep_top' ? p.rank : Math.min(25, p.rank ?? 20)
    const flags = p.roe == null ? ['no_quality_data'] : p.momentum == null ? ['no_trend_data'] : []
    const asPct = (v) => (v == null ? null : Math.round(v * 100))
    const roeText = p.roe == null ? 'it had no usable return on equity' : `its return on equity (${asPct(p.roe)}%) beat ${bq}% of the group`
    const trendText = p.momentum == null ? 'it had too little price history for a trend' : `its 12-month trend (${p.momentum >= 0 ? '+' : ''}${asPct(p.momentum)}%) beat ${bt}%`
    const todayText = special === 'keep_top' ? `Today it ranks ${nowRank}, so it stays.`
      : special === 'keep_band' ? `Today it ranks ${nowRank}: still kept, but it would not be bought today.`
      : special === 'leaving' ? `Today it ranks ${nowRank}, below the cut of 40, so it will be sold at the next rebalance.`
      : 'It left the halal list, so it will be sold at the next daily check.'
    p.why = {
      bought: { date, price: p.avg_cost, rank: boughtRank, of, roe: p.roe, momentum: p.momentum, quality_better_than_pct: bq, trend_better_than_pct: bt, reason: 'top_25' },
      now: { rank: nowRank, of, roe: p.roe, momentum: p.momentum, quality_better_than_pct: special === 'keep_top' ? bq : special === 'off_list' ? null : Math.max(0, (bq ?? 50) - 25), trend_better_than_pct: special === 'keep_top' ? bt : special === 'off_list' ? null : Math.max(0, (bt ?? 50) - 30), as_of: '2026-11-25' },
      status: special, flags,
      sentence: WORDS(`bought on ${day(date)} at rank ${boughtRank} of ${of}: ${roeText} and ${trendText}. ${todayText}`),
    }
  }
}
