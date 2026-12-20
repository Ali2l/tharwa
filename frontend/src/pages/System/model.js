// Pure derivations for the System page. API-shaped input only; nothing here throws on null or missing data.
import { finiteNumber } from '../../utils/format.js'
import { STRATEGY_KEYS, STRATEGY_LABEL } from '../../design/tokens.js'
import { plainWords } from '../../data/derive.js'
import { SETTINGS_KEY, reasonWords, strategyRows, tradingCount, confirmCopy } from '../../data/strategies.js'

export { SETTINGS_KEY, reasonWords, strategyRows, tradingCount, confirmCopy }

export const CHECKS = [['disk', 'Disk'], ['memory', 'Memory'], ['internet', 'Internet'], ['database', 'Database'], ['broker', 'Broker']]

/** Health checks in a fixed order: ok is true | false | null (unknown). Unknown names the API adds later are appended. */
export function healthItems(system) {
  const h = system?.health ?? {}
  const known = CHECKS.map(([key, label]) => ({ key, label, ok: typeof h[key] === 'boolean' ? h[key] : null }))
  const extra = Object.keys(h).filter((k) => !CHECKS.some(([c]) => c === k)).map((key) => ({ key, label: humanize(key), ok: typeof h[key] === 'boolean' ? h[key] : null }))
  return [...known, ...extra]
}

/** { ok, bad, unknown, total } */
export function healthCount(items) {
  return {
    ok: items.filter((i) => i.ok === true).length,
    bad: items.filter((i) => i.ok === false).length,
    unknown: items.filter((i) => i.ok == null).length,
    total: items.length,
  }
}

/* ---------------- Settings ---------------- */

// Plain-word labels; the value is always shown raw. Unit comes from the key's suffix.
const LABEL = {
  enabled: 'Enabled', fractional_shares: 'Fractional shares', flatten_legacy_on_launch: 'Sell old positions at launch',
  // hold
  size_group: 'Largest stocks considered', holdings: 'Stocks held', keep_rank: 'Kept while ranked within', drift_low: 'Rebalance (monthly check) below', drift_high: 'Rebalance (monthly check) above',
  momentum_lookback_days: 'Trend window', momentum_skip_days: 'Trend skips the last', max_fundamentals_age_days: 'Oldest company figures',
  // hunt
  model: 'AI model', effort: 'AI effort', run_times_et: 'Runs, New York time', daily_spend_cap_usd: 'Daily AI spend cap',
  input_usd_per_mtok: 'Input per million tokens', output_usd_per_mtok: 'Output per million tokens', web_search_usd_per_use: 'Per web search',
  max_web_searches: 'Web searches per run', conviction_pct: 'Size by confidence', max_thesis_pct: 'Most per idea', max_stock_pct: 'Most per stock',
  max_open_theses: 'Open ideas at most', min_hold_days: 'Shortest hold', max_hold_days: 'Longest hold', max_picks_per_scenario: 'Stocks per idea',
  max_new_theses_per_run: 'New ideas per run', max_trigger_entries_per_run: 'Ideas entered per run',
  max_judge_closes_per_run: 'AI closes per run', max_judge_closes_per_day: 'AI closes per day',
  // crypto
  mode: 'Account', heikin_ashi: 'Smoothed prices', min_candles: 'Candles needed',
  universe_size: 'Coins followed', min_history_days: 'Shortest coin history', max_positions: 'Coins held at most', slot_pct: 'Size per coin',
  // how the 20 coins are picked each month: within the top coins by market value, the most traded are checked, a few tries if the list fails
  market_cap_pool: 'Market value rank within', universe_candidate_pool: 'Coins checked for the list', universe_guard_attempts: 'Tries to build the list',
  exclude_bases: 'Coins left out',
  cost_bps: 'Trading cost', run_after_utc: 'Runs after, UTC', missing_data_exit_days: 'Sell after missing data',
  retry_minutes: 'Retry after', max_attempts_per_day: 'Tries per day',
  // auto-pause
  drawdown_pause_pct: 'Drop from peak', underperform_pause_pts: 'Behind what it is compared with', underperform_after_days: 'Checked after',
}
// Program plumbing the owner cannot act on: not shown
const HIDDEN = new Set(['sec_user_agent', 'sec_cik_fallbacks', 'key_value', 'atr_period', 'exclude_base_regex'])
const UNIT = { drift_low: '× target', drift_high: '× target' }
export const AUTO_PAUSE = ['drawdown_pause_pct', 'underperform_pause_pts', 'underperform_after_days']
const SHARE_KEYS = ['hold_share_pct', 'hunt_share_pct', 'crypto_share_pct']

export function humanize(key) {
  const s = String(key).replace(/_(pct|pts|days|usd|bps|utc|et)$/, '').replace(/_/g, ' ')
  return s.charAt(0).toUpperCase() + s.slice(1)
}
function unitOf(key) {
  if (UNIT[key]) return UNIT[key]
  if (/_pct$/.test(key)) return '%'
  if (/_pts$/.test(key)) return 'pts'
  if (/_days$/.test(key)) return 'days'
  if (/_minutes$/.test(key)) return 'min'
  if (/_bps$/.test(key)) return 'bps'
  if (/_usd(_|$)/.test(key) || /^usd/.test(key)) return 'USD'
  return null
}

/** One settings row: kind 'switch' | 'number' | 'text' | 'list' | 'map' | 'empty'. */
export function settingRow(key, value) {
  // basis points read as a percentage (10 bps = 0.10%); a model id reads as its family name
  if (key === 'cost_bps' && typeof value === 'number' && Number.isFinite(value)) return { key, label: LABEL[key], unit: '%', kind: 'number', value: (value / 100).toFixed(2) }
  if (key === 'model' && typeof value === 'string') { const m = value.match(/^claude-([a-z]+)/i); if (m) value = `Claude ${m[1][0].toUpperCase()}${m[1].slice(1)}` }
  const base = { key, label: LABEL[key] ?? humanize(key), unit: unitOf(key) }
  if (typeof value === 'boolean') return { ...base, kind: 'switch', value, unit: null }
  if (typeof value === 'number') return Number.isFinite(value) ? { ...base, kind: 'number', value } : { ...base, kind: 'empty', value: null }
  if (value == null || value === '') return { ...base, kind: 'empty', value: null }
  if (Array.isArray(value)) return { ...base, kind: 'list', value: value.map((v) => (typeof v === 'object' ? JSON.stringify(v) : String(v))) }
  if (typeof value === 'object') return { ...base, kind: 'map', value: Object.entries(value).map(([k, v]) => [k, typeof v === 'object' && v !== null ? JSON.stringify(v) : v]) }
  return { ...base, kind: 'text', value: String(value), unit: null }
}

/** General settings: everything top-level except the strategy blocks and the share split. */
export function generalRows(settings) {
  if (!settings) return []
  const skip = new Set([...Object.values(SETTINGS_KEY), ...SHARE_KEYS])
  return Object.entries(settings).filter(([k]) => !skip.has(k) && !HIDDEN.has(k)).map(([k, v]) => settingRow(k, v))
}

/** The budget split by strategy, from the settings (raw percentages). */
export function shareSplit(settings) {
  return STRATEGY_KEYS.map((key) => ({ key, label: STRATEGY_LABEL[key], value: finiteNumber(settings?.[`${key}_share_pct`]) }))
}

/** One strategy's own settings (without `enabled` and the auto-pause rules, which are shown elsewhere). */
export function strategySettingRows(settings, key) {
  const block = settings?.[SETTINGS_KEY[key]]
  if (!block || typeof block !== 'object') return null
  return Object.entries(block).filter(([k]) => k !== 'enabled' && !AUTO_PAUSE.includes(k) && !HIDDEN.has(k)).map(([k, v]) => settingRow(k, v))
}

/** Auto-pause rules as a table: one row per rule, one cell per strategy (null when not set). */
export function autoPauseRows(settings) {
  return AUTO_PAUSE.map((rule) => ({
    key: rule, label: LABEL[rule], unit: unitOf(rule),
    cells: STRATEGY_KEYS.map((s) => ({ key: s, value: finiteNumber(settings?.[SETTINGS_KEY[s]]?.[rule]) })),
  }))
}
