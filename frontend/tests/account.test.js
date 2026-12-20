import test from 'node:test'
import assert from 'node:assert/strict'
import { dustLine, executionLabel, matchModel, momentWords, moneyModel, orderStatus, ordersModel, staleLine } from '../src/data/account.js'
import { accountBadge } from '../src/data/strategies.js'

const usd = (v, d) => `$${Number(v).toFixed(d)}`

test('account badge: paper uses the warning tone', () => {
  assert.deepEqual(accountBadge({ account_type: 'paper' }), { label: 'Paper account', tone: 'warn', short: 'PAPER', hint: 'Practice money. The bot is not using real money.' })
})

test('account badge: live explicitly warns about real money', () => {
  assert.deepEqual(accountBadge({ account_type: 'live' }), { label: 'Real money', tone: 'down', short: 'REAL MONEY', hint: 'The bot is trading with real money.' })
})

test('account badge: missing and unsupported values stay unknown', () => {
  for (const overview of [undefined, null, {}, { account_type: undefined }, { account_type: null }, { account_type: '' }, { account_type: 'other' }, { account_type: 'Paper' }, { account_type: true }, { account_type: 1 }]) {
    assert.deepEqual(accountBadge(overview), { label: 'Account type unknown', tone: 'neutral', short: 'UNKNOWN' })
  }
})

test('the chip says where orders go', () => {
  for (const overview of [undefined, null, {}, { account_type: 'paper' }, { account_type: 'live' }]) {
    assert.equal(executionLabel('alpaca_paper', overview), 'Alpaca paper')
    assert.equal(executionLabel('simulated', overview), 'Simulated')
  }
  assert.equal(executionLabel(undefined, { account_type: 'paper' }), 'Paper account')
  assert.equal(executionLabel(undefined, { account_type: 'live' }), 'Real money')
  assert.equal(executionLabel(undefined, {}), 'Account type unknown')
  assert.equal(executionLabel(undefined, null), null)
  assert.equal(executionLabel(undefined), null)
})

test('money: the strategy part of the account, reserved cash capped to what is left, unknowns stay null', () => {
  const m = moneyModel({ cash: 50000, equity: 50000, strategy_value: 20000, strategy_cash: 5000 }, 1000)
  assert.equal(m.useShare, 0.4); assert.equal(m.resShare, 0.02); assert.equal(m.reserved, 1000)
  assert.ok(Math.abs(moneyModel({ equity: 100, strategy_value: 90 }, 50).resShare - 0.1) < 1e-9) // never past the end of the bar
  assert.equal(moneyModel({ cash: 80, equity: null, strategy_value: 20 }, 0).total, 80)
  const none = moneyModel({ equity: null, cash: null, strategy_value: 5 }, null)
  assert.equal(none.useShare, null); assert.equal(none.reserved, null)
  assert.equal(moneyModel(null, undefined).total, null)
})

test('records against the account: match, mismatch sentences, never checked', () => {
  assert.equal(matchModel(null).state, 'unknown'); assert.equal(matchModel({ ok: null }).state, 'unknown')
  assert.equal(matchModel({ ok: true, checked_at: '2026-11-27T00:13:00Z', differences: [] }).state, 'ok')
  const bad = matchModel({ ok: false, differences: [{ symbol: 'BTC/USDT', recorded: 0.01, account: 0.012 }, { symbol: 'LINK/USDT', recorded: 88.4, account: null }, { symbol: 'ETH/USDT', recorded: null, account: 2 }] })
  assert.equal(bad.state, 'bad')
  assert.deepEqual(bad.differences.map((d) => d.text), [
    'BTC: records say 0.01, the account holds 0.012', 'LINK: records say 88.4, the account holds none', 'ETH: the records have none, the account holds 2',
  ])
})

test('orders: newest first, plain statuses with a tone, bad numbers are null', () => {
  const rows = ordersModel([
    { at: '2026-11-26T10:00:00Z', symbol: 'BTC/USDT', side: 'buy', status: 'filled', quantity: 0.031, price: 60500, value: 1875.5, fee: 4.69 },
    { at: '2026-11-27T00:06:00Z', symbol: 'AVAX/USDT', side: 'SELL', status: 'partly filled', quantity: '12', price: null, value: 'x', fee: 0.4, note: 'Half sold.' },
    { at: '2026-11-26T20:00:00Z', symbol: 'SOL/USDT', side: 'buy', status: 'rejected' },
  ])
  assert.deepEqual(rows.map((r) => r.coin), ['AVAX', 'SOL', 'BTC'])
  assert.equal(rows[0].side, 'sell'); assert.equal(rows[0].status.label, 'Partly filled'); assert.equal(rows[0].status.tone, 'warn')
  assert.equal(rows[0].value, null); assert.equal(rows[0].quantity, 12)
  assert.equal(orderStatus('not sent').tone, 'down'); assert.equal(orderStatus('waiting').label, 'Waiting'); assert.equal(orderStatus('odd_thing').label, 'odd_thing')
  assert.deepEqual(ordersModel(null), [])
})

test('leftovers line, stale line and the time words', () => {
  assert.equal(dustLine([{ symbol: 'DOGE/USDT', quantity: 0.4, value: 0.06 }], usd), 'Small leftovers not counted as holdings: DOGE 0.4 ($0.06)')
  assert.equal(dustLine([], usd), null); assert.equal(dustLine(null, usd), null)
  assert.equal(staleLine({ stale: false }), null)
  assert.match(staleLine({ stale: true, read_at: '2026-11-27T03:10:00Z' }), /^Last read \d\d:\d\d; could not reach Alpaca just now\.$/)
  assert.equal(staleLine({ stale: true, read_at: null }), 'Not read yet; could not reach Alpaca just now.')
  assert.equal(momentWords('2026-11-27T03:13:00Z', '2026-11-27T10:00:00Z', 'UTC'), '03:13')
  assert.equal(momentWords('2026-11-26T03:13:00Z', '2026-11-27T10:00:00Z', 'UTC'), '26 Nov · 03:13')
  assert.equal(momentWords(null, '2026-11-27T10:00:00Z'), null)
})
