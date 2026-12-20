// Pure logic for the Readiness page: facts only. There is no score, no percentage and no verdict anywhere in here, on purpose.
import { plainWords } from './derive.js'
import { finiteNumber } from '../utils/format.js'

export const STATES = ['done', 'not_yet', 'attention']
export const STATE_WORDS = { done: 'Met', not_yet: 'Not yet', attention: 'Needs a look' }
export const FILTERS = [
  { value: 'all', label: 'All' }, { value: 'not_yet', label: 'Not yet' }, { value: 'attention', label: 'Needs a look' }, { value: 'done', label: 'Met' },
]

/** What one unit of an item's count is called ("1 of 20 nightly checks"). Unknown keys show a bare "1 of 20". */
const UNITS = {
  uptime: 'days', daily_checks: 'checks', records_match: 'days', backups: 'days', hold_rebalances: 'monthly rebalances', hold_record: 'days',
  hunting_runs: 'analyst runs', hunting_record: 'closed ideas', crypto_checks: 'nightly checks', crypto_orders: 'buys and sells',
}
const MAX_TICKS = 30

/** A count and what it counts. Ticks (one per unit, up to 30) let the owner see it is a tally, not a score. null when the item has no count. */
export function progressModel(item) {
  const p = item?.progress
  const need = finiteNumber(p?.need), have = finiteNumber(p?.have)
  if (!p || need == null || need <= 0 || have == null) return null
  const unit = UNITS[item.key] ?? ''
  const shown = Math.max(0, Math.min(have, need))
  return { have, need, unit, text: `${have} of ${need}${unit ? ` ${unit}` : ''}`, ticks: need <= MAX_TICKS ? Array.from({ length: need }, (_, i) => i < shown) : null }
}

const GROUP_LOOK = { machine: 'system', strategies: 'paper', evidence: 'evidence', owner: 'yours' }
const stateOf = (s) => (STATES.includes(s) ? s : 'not_yet')

/** The API answer as the page draws it. Counts are taken from the items themselves (they cannot disagree with the rows shown).
    Inside a group, items that need a look come first, then not yet, then met; each keeps the API's order. */
export function readinessModel(data) {
  const groups = (Array.isArray(data?.groups) ? data.groups : []).map((g, gi) => {
    const items = (Array.isArray(g?.items) ? g.items : []).filter((i) => i?.key).map((i) => ({
      key: i.key, title: plainWords(i.title), detail: plainWords(i.detail ?? ''), state: stateOf(i.state), manual: i.source === 'manual', progress: progressModel(i),
    }))
    const rank = { attention: 0, not_yet: 1, done: 2 }
    const ordered = items.map((it, n) => ({ it, n })).sort((a, b) => rank[a.it.state] - rank[b.it.state] || a.n - b.n).map((x) => x.it)
    return { key: g?.key ?? `g${gi}`, title: plainWords(g?.title ?? ''), look: GROUP_LOOK[g?.key] ?? 'system', items: ordered }
  })
  const all = groups.flatMap((g) => g.items)
  const counts = { done: all.filter((i) => i.state === 'done').length, not_yet: all.filter((i) => i.state === 'not_yet').length, attention: all.filter((i) => i.state === 'attention').length }
  return { ready: groups.length > 0, groups, counts, total: all.length, windowDays: finiteNumber(data?.window_days), asOf: data?.as_of ?? null, disclaimer: plainWords(data?.disclaimer ?? '') }
}

/** "1 met, 17 not yet, 2 need a look". Plain counts, in this order, always all three. */
export function heroWords(counts) {
  const a = counts?.attention ?? 0
  return `${counts?.done ?? 0} met, ${counts?.not_yet ?? 0} not yet, ${a} ${a === 1 ? 'needs' : 'need'} a look`
}
export const windowWords = (days) => (days ? `Looks at the last ${days} days` : '')

/** The groups with only the items of one state (empty groups drop out). */
export function filterGroups(groups, filter) {
  if (!filter || filter === 'all') return groups
  return groups.map((g) => ({ ...g, items: g.items.filter((i) => i.state === filter) })).filter((g) => g.items.length)
}
export const filterCounts = (counts, total) => ({ all: total, not_yet: counts.not_yet, attention: counts.attention, done: counts.done })

/** A long sentence (a list of missing dates) folds behind "Read all"; a sentence about something that needs a look never folds. */
export const FOLD_AT = 220
export const foldable = (item) => item.state !== 'attention' && item.detail.length > FOLD_AT
