// Counting and plain labels for "The week's biggest movers": the stocks on Hunting's list that moved most, and whether the bot owned them.
// Pure; works on the rows from `moveRows` (Reports/derive.js) and the weekly report.

/** A stock is "owned" when a strategy held it or Hunting had an idea for it. */
export const isOwned = (r) => Boolean(r.held || r.idea)

const WHY_WORDS = { seen: 'Looked at, no idea written', unseen: 'Never looked at', waiting: 'Idea waiting', rejected: 'Idea rejected' }
const WHY_ORDER = ['seen', 'unseen']

/** The three numbers and the split of the missed ones. owned + notOwnedRose + notOwnedFell = the stocks with a known move that were counted. */
export function moversModel(rows) {
  const list = Array.isArray(rows) ? rows : []
  const owned = list.filter(isOwned)
  const rose = list.filter((r) => r.dir === 'up' && !isOwned(r))
  const fell = list.filter((r) => r.dir === 'down' && !isOwned(r))
  const counts = {}
  for (const r of rose) counts[r.reason.key] = (counts[r.reason.key] ?? 0) + 1
  const reasons = [...WHY_ORDER, ...Object.keys(counts).filter((k) => !WHY_ORDER.includes(k))].filter((k) => counts[k]).map((k) => ({
    key: k, count: counts[k], label: WHY_WORDS[k] ?? (rose.find((r) => r.reason.key === k)?.reason.label ?? 'Other'),
  }))
  return { total: list.length, owned: owned.length, notOwnedRose: rose.length, notOwnedFell: fell.length, reasons }
}

/** "The analyst ran once this week, so few or none could be caught." Null when the report has no count. */
export function contextLine(runs) {
  const n = Number(runs)
  if (runs == null || !Number.isFinite(n) || n < 0) return null
  if (n === 0) return 'The analyst did not run this week, so few or none could be caught.'
  if (n === 1) return 'The analyst ran once this week, so few or none could be caught.'
  return `The analyst ran ${n} times this week.`
}

/** The plain reason for one stock in the list. */
export function reasonWords(r) {
  if (r.hunt && r.hold) return 'Owned by Hunting and Hold'
  if (r.hunt) return 'Owned by Hunting'
  if (r.hold) return 'Owned by Hold'
  if (r.held) return 'Owned'
  if (r.idea) return r.reason.key === 'rejected' ? 'Idea rejected' : 'Idea written'
  return WHY_WORDS[r.reason.key] ?? r.reason.label
}

/** Rows for the "All moves" list: symbol, the week's move, the plain reason and a tone (owned | missed | avoided | none). */
export function moverList(rows) {
  return (Array.isArray(rows) ? rows : []).map((r) => ({
    key: r.key, symbol: r.symbol, move: r.move, dir: r.dir, words: reasonWords(r),
    tone: isOwned(r) ? 'owned' : r.dir === 'up' ? 'missed' : r.dir === 'down' ? 'avoided' : 'none',
  }))
}
