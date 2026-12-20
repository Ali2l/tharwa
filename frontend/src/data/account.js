// Pure logic for the Crypto page's Alpaca account panel. No React.
import { plainWords } from './derive.js'
import { accountBadge } from './strategies.js'
import { finiteNumber, parseDate } from '../utils/format.js'
import { hhmm, localDate, shares as qty, stamp } from '../utils/figures.js'

const coinOf = (pair) => String(pair ?? '').split('/')[0] || '–'

/** The Crypto destination takes precedence; older answers fall back to the loaded overview's account type. */
export function executionLabel(execution, overview) {
  if (execution === 'alpaca_paper') return 'Alpaca paper'
  if (execution === 'simulated') return 'Simulated'
  return overview == null ? null : accountBadge(overview).label
}

/** "03:13" for a moment today, "26 Nov · 03:13" for an earlier day (viewer's local time). */
export function momentWords(at, now, tz) {
  const t = parseDate(at)
  if (!t) return null
  const same = localDate(t, tz) === localDate(now, tz)
  return same ? hhmm(t, tz) : stamp(t, { tz })
}

/** Where the money is: the account's total, the part the strategy uses, and what is held back for an unconfirmed order. Shares are 0..1 of the total. */
export function moneyModel(account, reservedCash) {
  const total = finiteNumber(account?.equity) ?? finiteNumber(account?.cash)
  const uses = finiteNumber(account?.strategy_value)
  const reserved = finiteNumber(reservedCash)
  const share = (v) => (v == null || total == null || total <= 0 ? null : Math.min(1, Math.max(0, v / total)))
  const useShare = share(uses)
  const resShare = reserved && reserved > 0 ? share(reserved) : null
  return {
    total, uses, cash: finiteNumber(account?.cash), strategyCash: finiteNumber(account?.strategy_cash), reserved: reserved && reserved > 0 ? reserved : null,
    useShare, resShare: resShare == null ? null : Math.min(resShare, 1 - (useShare ?? 0)),
  }
}

/** The records-against-account state: 'ok' | 'bad' | 'unknown', with each difference as one plain sentence. */
export function matchModel(match) {
  if (!match || match.ok == null) return { state: 'unknown', checkedAt: match?.checked_at ?? null, differences: [] }
  const differences = (Array.isArray(match.differences) ? match.differences : []).map((d) => {
    const coin = coinOf(d?.symbol)
    const rec = finiteNumber(d?.recorded), acc = finiteNumber(d?.account)
    const text = rec == null && acc == null ? `${coin}: the two do not agree`
      : rec == null ? `${coin}: the records have none, the account holds ${qty(acc)}`
      : acc == null ? `${coin}: records say ${qty(rec)}, the account holds none`
      : `${coin}: records say ${qty(rec)}, the account holds ${qty(acc)}`
    return { coin, text }
  })
  return { state: match.ok ? 'ok' : 'bad', checkedAt: match.checked_at ?? null, differences }
}

const STATUS = {
  filled: { label: 'Filled', tone: 'up' }, 'partly filled': { label: 'Partly filled', tone: 'warn' }, rejected: { label: 'Rejected', tone: 'down' },
  'not sent': { label: 'Not sent', tone: 'down' }, waiting: { label: 'Waiting', tone: 'neutral' },
}
export const orderStatus = (s) => STATUS[String(s ?? '').toLowerCase()] ?? { label: plainWords(String(s ?? '–')), tone: 'neutral' }

/** Recent orders, newest first, ready for the table. */
export function ordersModel(orders) {
  const list = Array.isArray(orders) ? orders : []
  return list.map((o, i) => ({
    id: `${o?.at ?? ''}|${o?.symbol ?? ''}|${i}`, at: parseDate(o?.at), coin: coinOf(o?.symbol), side: String(o?.side ?? '').toLowerCase() === 'sell' ? 'sell' : 'buy',
    status: orderStatus(o?.status), quantity: finiteNumber(o?.quantity), price: finiteNumber(o?.price), value: finiteNumber(o?.value), fee: finiteNumber(o?.fee), note: plainWords(o?.note ?? ''),
  })).sort((a, b) => (b.at?.getTime() ?? 0) - (a.at?.getTime() ?? 0))
}

/** "Small leftovers not counted as holdings: DOGE 0.4 ($0.06), ..." or null. */
export function dustLine(dust, money) {
  const list = (Array.isArray(dust) ? dust : []).filter((d) => d?.symbol)
  if (!list.length) return null
  return `Small leftovers not counted as holdings: ${list.map((d) => `${coinOf(d.symbol)} ${qty(d.quantity)} (${money(d.value, 2)})`).join(', ')}`
}

/** A figure older than a minute or a failed read: the panel dims and says when it last read. */
export function staleLine(account) {
  if (!account?.stale) return null
  const at = parseDate(account.read_at)
  return `${at ? `Last read ${hhmm(at)}` : 'Not read yet'}; could not reach Alpaca just now.`
}
