// Pure logic for "why does Hold own this stock?": the reason panel, the status marks and the "How Hold picks" block. Missing data stays missing:
// a field that is null shows as unknown, and a position without `why` still gets a panel with what exists.
import { finiteNumber } from '../../utils/format.js'
import { dayMonth } from '../../utils/figures.js'
import { asPct, flagLabel } from './derive.js'

export const STATUS = {
  keep_top: { label: 'Stays', short: 'Stays', tone: 'up' },
  keep_band: { label: 'Kept, but would not be bought today', short: 'Kept', tone: 'warn' },
  leaving: { label: 'Will be sold at the next rebalance', short: 'Leaving', tone: 'down' },
  off_list: { label: 'Left the halal list: will be sold at the next daily check', short: 'Off the list', tone: 'down' },
  unknown: { label: 'Not enough information yet', short: '–', tone: 'neutral' },
}
export const statusOf = (p) => (p?.why?.status && STATUS[p.why.status] ? p.why.status : null)
/** Stocks that will be sold. */
export const isLeaving = (p) => statusOf(p) === 'leaving' || statusOf(p) === 'off_list'

const FLAG_WORDS = {
  no_roe: 'Ranked on trend alone: its filings gave no usable quality figure (profit on the owners’ money).',
  no_momentum: 'Ranked on quality alone: it has too little price history for a 12-month trend.',
  no_quality_data: 'Ranked on trend alone: its filings gave no usable quality figure (profit on the owners’ money).',
  no_trend_data: 'Ranked on quality alone: it has too little price history for a 12-month trend.',
}
export const flagWords = (f) => FLAG_WORDS[f] ?? `${flagLabel(f)}.`

const ordinal = (n) => (n == null ? null : `#${n}`)

/** One measure as a meter: "Better than 80% of the 60" with a fill of 0..1, or only its value when the share is not known. */
function meter(label, better, value, of, isTrend) {
  const b = finiteNumber(better)
  const v = finiteNumber(value)
  const val = v == null ? null : isTrend ? `${v >= 0 ? '+' : ''}${Math.round(asPct(v))}%` : `${Math.round(asPct(v))}%`
  return { label, fill: b == null ? null : Math.min(1, Math.max(0, b / 100)), better: b, value: val, words: b == null ? (val ? 'How it compares with the group is not known yet' : 'Not known') : `Better than ${Math.round(b)}% of the ${of ?? 'group'}` }
}

/** The reason panel for one stock. `p` is a Hold position (with `why` when the bot sends it), `rule` the top-level `rule` (or null). */
export function whyModel(p, rule) {
  const why = p?.why ?? null
  const of = finiteNumber(why?.now?.of) ?? finiteNumber(why?.bought?.of) ?? finiteNumber(rule?.group_size)
  const b = why?.bought ?? null
  const n = why?.now ?? null
  const status = statusOf(p)
  const nowRank = finiteNumber(n?.rank) ?? (why ? null : finiteNumber(p?.rank))
  const sentence = why?.sentence ? String(why.sentence)
    : nowRank != null ? `Today it ranks ${nowRank}${of ? ` of ${of}` : ''}. The bot has not recorded why it was bought.`
    : 'The bot has not recorded why this stock was bought yet.'
  const flags = (Array.isArray(why?.flags) ? why.flags : Array.isArray(p?.flags) ? p.flags : []).map(flagWords)
  const thenCard = b ? {
    title: 'When it was bought', when: b.date ?? null, rank: finiteNumber(b.rank), of, price: finiteNumber(b.price),
    reason: b.reason === 'replacement' ? 'Bought to replace a stock that left' : b.reason === 'top_25' ? 'Bought as one of the best-ranked' : null,
    quality: meter('Quality', b.quality_better_than_pct, b.roe, of, false), trend: meter('Trend', b.trend_better_than_pct, b.momentum, of, true),
  } : null
  const nowCard = {
    title: 'Today', when: n?.as_of ?? null, rank: nowRank, of,
    quality: meter('Quality', n?.quality_better_than_pct, n ? n.roe : p?.roe, of, false), trend: meter('Trend', n?.trend_better_than_pct, n ? n.momentum : p?.momentum, of, true),
  }
  const total = of && of > 1 ? of : null
  const at = (r) => (r == null || !total ? null : Math.min(1, Math.max(0, (r - 1) / (total - 1))))
  const strip = total ? { total, buy: finiteNumber(rule?.holdings), keep: finiteNumber(rule?.keep_rank), then: at(thenCard?.rank), now: at(nowCard.rank), thenRank: thenCard?.rank ?? null, nowRank } : null
  return { hasWhy: Boolean(why), sentence, status, statusInfo: status ? STATUS[status] : null, flags, then: thenCard, now: nowCard, strip }
}

/** The "How Hold picks" steps, written from the rule. null when the bot sent no rule. */
export function howPicks(rule) {
  const g = finiteNumber(rule?.group_size), n = finiteNumber(rule?.holdings), k = finiteNumber(rule?.keep_rank)
  if (!rule || g == null || n == null || k == null) return null
  const next = /^\d{4}-\d{2}-\d{2}$/.test(String(rule.next_rebalance ?? '')) ? dayMonth(rule.next_rebalance) : null
  return [
    { key: 'group', title: 'The group', text: `Each month Hold ranks the ${g} largest halal stocks.` },
    { key: 'measures', title: 'Two measures', text: `Quality (profit earned on the owners’ money, from company filings) and trend (${rule.trend ?? 'price change over 12 months'}). A stock ranks well when it does well on both.` },
    { key: 'buy', title: 'Buy', text: `The best ${n} are bought.` },
    { key: 'keep', title: 'Keep', text: `A stock is kept while it ranks ${k} or better, and sold when it falls below.${next ? ` Next rebalance: ${next}.` : ''}` },
  ]
}
