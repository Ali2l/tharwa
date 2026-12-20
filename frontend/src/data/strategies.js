// Strategy state and pause/resume wording, shared by every page, the top bar and the command palette.
// API-shaped input only; nothing throws on null or missing data.
import { finiteNumber } from '../utils/format.js'
import { STRATEGY_KEYS, STRATEGY_LABEL } from '../design/tokens.js'
import { MINUS, money, num } from '../utils/figures.js'
import { plainWords } from './derive.js'

/** The settings block for each strategy (the API names crypto's block `crypto_swing`). */
export const SETTINGS_KEY = { hold: 'hold', hunt: 'hunt', crypto: 'crypto_swing' }
const COUNT_WORD = { hold: 'stocks', hunt: 'positions', crypto: 'coins' }

/** Hunting reads need explicit enablement; either source saying off takes precedence, absent evidence stays unknown. */
export function huntingOf(overview, settings) {
  const enabled = (overview?.sleeves ?? []).find((s) => s.name === 'hunt')?.enabled
  const configured = settings?.hunt?.enabled
  if (enabled === false || configured === false) return 'off'
  return enabled === true || configured === true ? 'on' : null
}

const REASON = { manual: 'by you', drawdown: 'drop limit', underperform: 'behind benchmark', underperformance: 'behind benchmark' }
export const reasonWords = (r) => (r ? REASON[r] ?? plainWords(String(r).replace(/_/g, ' ')) : null)

/**
 * One row per strategy for the controls. mode:
 *   'off'    switched off in the settings (nothing to pause)
 *   'paused' the strategy itself is paused
 *   'held'   the strategy is active but the whole bot is paused
 *   'active' trading
 */
export function strategyRows(overview, settings, botPaused) {
  const byName = Object.fromEntries((overview?.sleeves ?? []).map((s) => [s.name, s]))
  return STRATEGY_KEYS.map((key) => {
    const s = byName[key] ?? null
    const conf = settings?.[SETTINGS_KEY[key]] ?? null
    const enabled = s?.enabled ?? conf?.enabled ?? null
    const paused = s?.state === 'paused'
    const mode = enabled === false ? 'off' : paused ? 'paused' : botPaused ? 'held' : 'active'
    const count = finiteNumber(s?.positions_count)
    return {
      key, label: STRATEGY_LABEL[key], present: Boolean(s), mode, state: s?.state ?? null,
      reason: paused ? reasonWords(s?.state_reason) : null, stateReason: paused ? s?.state_reason ?? null : null,
      value: finiteNumber(s?.value), count, countWord: COUNT_WORD[key],
      drop: finiteNumber(s?.drawdown_pct), limit: finiteNumber(conf?.drawdown_pause_pct),
    }
  })
}

/** How many strategies are actually trading right now (enabled, active, bot running). */
export const tradingCount = (rows) => rows.filter((r) => r.mode === 'active').length

/** What a confirm step says. One short sentence, plus pills for the facts worth a glance.
    What really stops while paused (backend): a paused Hold keeps its sell orders, Hunting keeps closing ideas on their rules, Crypto keeps
    its daily sells. Nothing is bought and no new idea is made. The WHOLE bot paused also stops Hold's monthly rebalance and its sells of
    stocks that left the list (the engine gates them on the same switch); Hunting exits and Crypto's daily sells continue.
    Every pause (by hand, of one strategy or of the whole bot) is kept after a restart. */
const PAUSE_LINE = {
  hold: 'Hold stops buying; its monthly check (the rebalance) still sells.',
  hunt: 'No new ideas or buys; open ideas still exit on their rules.',
  crypto: 'No buys; daily sells continue.',
}
const PAUSE_PILLS = {
  hold: ['No buys', 'Sells continue', 'Kept after restart'],
  hunt: ['No new ideas', 'Exits continue', 'Kept after restart'],
  crypto: ['No buys', 'Sells continue', 'Kept after restart'],
}
export function confirmCopy(action, target, row) {
  if (target === 'all') {
    return action === 'pause'
      ? { title: 'Pause the bot?', line: 'No buys anywhere and no monthly Hold check (the rebalance); Hunting exits and Crypto daily sells continue.', pills: BOT_PAUSE_NOTES, confirmLabel: 'Pause bot', cancelLabel: 'Keep running', tone: 'warn' }
      : { title: 'Resume the bot?', line: 'The bot trades again on its normal schedule.', pills: ['Paused strategies stay paused'], confirmLabel: 'Resume bot', cancelLabel: 'Stay paused', tone: 'up' }
  }
  const name = row?.label ?? STRATEGY_LABEL[target]
  if (action === 'pause') {
    return { title: `Pause ${name}?`, line: PAUSE_LINE[target] ?? `${name} stops buying.`, pills: PAUSE_PILLS[target] ?? ['No buys'], confirmLabel: `Pause ${name}`, cancelLabel: 'Keep running', tone: 'warn' }
  }
  return {
    title: `Resume ${name}?`,
    line: `${name} trades again and its peak resets to its current value.`,
    pills: [row?.value != null ? `Now ${money(row.value)}` : 'Needs current prices'], confirmLabel: `Resume ${name}`, cancelLabel: 'Stay paused', tone: 'up',
  }
}

/** The pill a paused strategy carries (one wording per strategy, on every page). */
export const PAUSED_NOTE = { hold: 'Sells only', hunt: 'Exits only', crypto: 'Sells only' }
/** What the banner (and the confirm step) say while the whole bot is paused: Hold waits entirely (no rebalance, no sells). */
export const BOT_PAUSE_NOTES = ['No buys', 'Hold waits', 'Kept after restart']

/* One wording for the same fact on every page. */
export function accountBadge(overview) {
  if (overview?.account_type === 'paper') return { label: 'Paper account', tone: 'warn', short: 'PAPER', hint: 'Practice money. The bot is not using real money.' }
  if (overview?.account_type === 'live') return { label: 'Real money', tone: 'down', short: 'REAL MONEY', hint: 'The bot is trading with real money.' }
  return { label: 'Account type unknown', tone: 'neutral', short: 'UNKNOWN' }
}
export const botPausedLabel = 'Bot paused'
/** "6.7% of total" (a level: no plus sign). Null when the share is unknown. */
export const shareLabel = (p) => (finiteNumber(p) == null ? null : `${num(p, 1)}% of total`)
/** "pauses at −15%" for a drop limit given as a positive number. Null when unknown. */
export const limitLabel = (l) => (finiteNumber(l) == null ? null : `pauses at ${MINUS}${num(Math.abs(l), 0)}%`)

/** 'off' | 'paused' | 'active' | null (unknown) for one strategy, from the overview and the settings. */
export function strategyState(name, overview, settings) {
  const s = (overview?.sleeves ?? []).find((x) => x.name === name)
  const cfg = settings?.[SETTINGS_KEY[name]]
  if (s?.enabled === false || cfg?.enabled === false) return 'off'
  if (s?.state === 'paused') return 'paused'
  if (s) return 'active'
  return null
}

/** The row for one strategy (see strategyRows). */
export const strategyRow = (key, overview, settings, botPaused) => strategyRows(overview, settings, botPaused).find((r) => r.key === key) ?? null

/** "Everything" or the strategy's name, for toasts and results. */
export const targetName = (target) => (target === 'all' ? 'The bot' : STRATEGY_LABEL[target] ?? target)

/** "Paused by you", "Paused · drop limit", "Paused · behind benchmark": one wording on every page. */
export const pausedLabel = (reason) => (!reason ? 'Paused' : reason === 'manual' ? 'Paused by you' : `Paused · ${reasonWords(reason)}`)
