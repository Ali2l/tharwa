// Pure logic for "Is the analyst worth it?": a test fixed before any results, in three questions. The backend decides the verdict; this only words it.
// Returns are fractions (0.03 = 3%); pick_percentile is 0 to 100.
import { finiteNumber, parseDate } from '../../utils/format.js'
import { dayMonth, localDay } from '../../utils/figures.js'

export const VERDICT = {
  too_early: { label: 'Too early to say', tone: 'neutral' },
  adds_value: { label: 'Yes, so far', tone: 'up' },
  no_evidence: { label: 'No evidence yet', tone: 'warn' },
  worse: { label: 'No: it did worse', tone: 'down' },
}
const sign = (v) => (v > 0 ? '+' : v < 0 ? '−' : '')
const pctText = (frac, d = 1) => (frac == null ? '–' : `${sign(frac)}${Math.abs(frac * 100).toFixed(d)}%`)
const absPct = (frac, d = 1) => `${Math.abs(frac * 100).toFixed(d)}%`
const ptsText = (frac, d = 1) => (frac == null ? '–' : `${sign(frac)}${Math.abs(frac * 100).toFixed(d)} pts`)
const usdText = (v) => (v == null ? '–' : `${sign(v) === '−' ? '−' : ''}$${Math.round(Math.abs(v)).toLocaleString('en-US')}`)
const signedUsd = (v) => (v == null ? '–' : `${v > 0 ? '+' : v < 0 ? '−' : ''}$${Math.round(Math.abs(v)).toLocaleString('en-US')}`)

/** pass | fail | unclear | waiting for each of the three questions. */
const state = (ok, bad) => (ok == null ? 'waiting' : ok ? 'pass' : bad ? 'fail' : 'unclear')

export function questionsOf(facts, rule) {
  const pass = finiteNumber(rule?.percentile_pass) ?? 55, fail = finiteNumber(rule?.percentile_fail) ?? 45
  const excess = finiteNumber(facts?.mean_excess_after_cost)
  const pick = finiteNumber(facts?.mean_pick_percentile)
  const net = finiteNumber(facts?.net_usd)
  return [
    {
      key: 'beat', title: 'Did its ideas beat the S&P 500 after trading costs?', value: excess == null ? null : `${ptsText(excess)} on average`,
      state: excess == null ? 'waiting' : excess > 0 ? 'pass' : 'fail', passLine: 'Pass: ahead of the S&P 500 on average.',
      sub: finiteNumber(facts?.excess_count) ? `${facts.excess_count} finished ${facts.excess_count === 1 ? 'idea' : 'ideas'} measured` : 'Nothing finished yet',
    },
    {
      key: 'pick', title: 'Did its picks beat most of the stocks it could have chosen?', value: pick == null ? null : `Beat ${Math.round(pick)}%`,
      state: pick == null ? 'waiting' : state(pick >= pass, pick <= fail), passLine: `Pass: ${pass}% or more. A random pick beats about 50%.`,
      sub: pick != null && pick > fail && pick < pass ? `Between ${fail}% and ${pass}%: not enough to pass.` : `Below ${fail}% counts against it.`,
    },
    {
      key: 'cost', title: 'Did it earn more above the S&P 500 than it cost to run?', value: net == null ? null : `Net ${signedUsd(net)}`,
      state: net == null ? 'waiting' : net > 0 ? 'pass' : 'fail', passLine: 'Pass: earned more than it cost.', sub: 'Counts the AI’s running cost.',
    },
  ]
}

export const STATE_WORDS = { pass: 'Yes', fail: 'No', unclear: 'Not clear', waiting: 'Not measured yet' }

/** "Earned $212 more than the S&P 500 · the analyst cost $18 · net +$194", or null when a figure is missing. */
export function moneyLine(facts) {
  const above = finiteNumber(facts?.dollars_above_sp500), spend = finiteNumber(facts?.api_spend_usd), net = finiteNumber(facts?.net_usd)
  if (above == null || spend == null || net == null) return null
  const first = above >= 0 ? `Earned ${usdText(above)} more than the S&P 500` : `Earned ${usdText(-above)} less than the S&P 500`
  return `${first} · the analyst cost ${usdText(spend)} · net ${signedUsd(net)}`
}

/** What waiting for a sign did, in one line, or null. */
export function waitLine(facts) {
  const n = finiteNumber(facts?.wait_count), v = finiteNumber(facts?.mean_wait_value)
  if (!n || v == null) return null
  const word = v >= 0 ? `helped by ${absPct(v)}` : `cost ${absPct(v)}`
  return `Waiting for a sign ${word} on average (${n} ${n === 1 ? 'idea' : 'ideas'}), compared with buying at once.`
}

/** "3 of 10 finished ideas", with the number that could not be measured when there is one. */
export function progressOf(facts, rule) {
  const done = finiteNumber(facts?.closed_ideas) ?? 0
  const need = finiteNumber(facts?.ideas_needed) ?? finiteNumber(rule?.min_ideas) ?? 10
  const total = finiteNumber(facts?.total_closed_ideas)
  return {
    done, need, frac: need > 0 ? Math.min(1, done / need) : 0, words: done >= need ? `${done} finished ideas (${need} needed)` : `${done} of ${need} finished ideas`,
    extra: total != null && total > done ? `${total} ideas have closed in all; the rest could not be measured.` : null,
  }
}

/** The rule, in words, with its fixed date. */
export function ruleLines(rule) {
  const lines = []
  const when = /^\d{4}-\d{2}-\d{2}/.test(String(rule?.registered ?? '')) ? ` on ${dayMonth(String(rule.registered).slice(0, 10))}` : ''
  lines.push(`The rule was fixed${when}, before any results, and cannot change with them.`)
  const bits = []
  if (finiteNumber(rule?.min_ideas) != null) bits.push(`at least ${rule.min_ideas} finished ideas`)
  if (finiteNumber(rule?.percentile_pass) != null) bits.push(`picks that beat ${rule.percentile_pass}% or more of the stocks it could have chosen (below ${finiteNumber(rule.percentile_fail) ?? '–'}% counts against it)`)
  if (finiteNumber(rule?.assumed_cost_bps) != null) bits.push(`trading costs of ${(rule.assumed_cost_bps / 100).toFixed(2)}% a trade assumed`)
  if (bits.length) lines.push(`It passes only if all three answers are yes, with ${bits.join('; ')}.`)
  lines.push('The verdict never changes trading by itself. It helps decide whether Hunting gets real money.')
  return lines
}

/** The ideas for the table. */
export function ideaRows(ideas) {
  return (Array.isArray(ideas) ? ideas : []).map((i, n) => {
    const ret = finiteNumber(i?.return), ex = finiteNumber(i?.excess_after_cost), pick = finiteNumber(i?.pick_percentile)
    const w = finiteNumber(i?.wait_value?.wait_value)
    return {
      id: i?.id ?? n, title: String(i?.title ?? 'Idea'), provisional: Boolean(i?.provisional),
      opened: parseDate(i?.opened) ? localDay(i.opened) : '–', closed: parseDate(i?.closed) ? localDay(i.closed) : null,
      ret, retText: pctText(ret), excess: ex, excessText: ptsText(ex), pick, pickText: pick == null ? '–' : `Beat ${Math.round(pick)}%`,
      wait: w, waitText: w == null ? null : w >= 0 ? `Waiting helped ${absPct(w)}` : `Waiting cost ${absPct(w)}`,
      invested: finiteNumber(i?.invested_usd),
    }
  })
}

/** The whole section, or null when the answer is unusable. */
export function analystTestModel(data) {
  if (!data || typeof data !== 'object' || !VERDICT[data.verdict]) return null
  const facts = data.facts ?? {}, rule = data.rule ?? {}
  return {
    verdict: data.verdict, tag: VERDICT[data.verdict], summary: String(data.summary ?? ''), progress: progressOf(facts, rule), questions: questionsOf(facts, rule),
    money: moneyLine(facts), wait: waitLine(facts), rule: ruleLines(rule), ideas: ideaRows(data.ideas), asOf: data.as_of ?? null,
  }
}
