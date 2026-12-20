import test from 'node:test'
import assert from 'node:assert/strict'
import { STALE_MS, dayTile, todayHeroFigure, asOfText, closeDayText, eligible, hasMovers, isStale, lastCloseDay, liveFigure, liveMovers, liveWords, pricedNote } from '../src/data/live.js'
import { todayFigure } from '../src/pages/Overview/model.js'

const block = (o = {}) => ({ official_value: 134541, live_value: 136040, change_usd: 1499, change_pct: 1.114, priced: 25, positions: 25, stale_symbols: [], ...o })
const raw = (o = {}) => ({
  as_of: '2026-11-30T19:27:00Z', market: 'open',
  total: block(), strategies: { hold: block({ official_value: 64020, live_value: 65500, change_usd: 1480, change_pct: 2.31 }), hunt: block({ positions: 5, priced: 5 }), crypto: block({ positions: 6, priced: 6 }) },
  movers: { best: [], worst: [] }, ...o,
})
// These are server answers: the browser only formats the given changes and percentages.
const todayBlock = (o = {}) => ({ day: '2026-11-30', start_value: 134541, change_usd: 1499, change_pct: 1.114, recorded_usd: null, since_record_usd: 1499, basis: 'live', estimate: true, ...o })
const withToday = (total, strategies = {}) => raw({ today: { total, strategies } })

test('stocks show only while the market is open; Crypto, and so the total, whenever Crypto holds coins', () => {
  const closed = raw({ market: 'closed' })
  assert.equal(liveFigure(closed, 'hold'), null)
  assert.equal(liveFigure(closed, 'hunt'), null)
  assert.equal(liveFigure(closed, 'crypto').kind, 'figure')
  assert.equal(liveFigure(closed, 'total').kind, 'figure')
  const noCrypto = raw({ market: 'closed', strategies: { hold: block(), hunt: block(), crypto: block({ positions: 0 }) } })
  assert.equal(liveFigure(noCrypto, 'total'), null)
  assert.equal(eligible(raw({ market: 'pre' }), 'hold'), false)
  assert.equal(eligible(raw({ market: 'after' }), 'total'), true) // crypto held
  assert.equal(liveFigure(raw(), 'hold').direction, 'up')
  assert.equal(liveFigure(raw({ strategies: { hold: block({ positions: 0 }), hunt: block(), crypto: block() } }), 'hold'), null) // nothing held, nothing to estimate
  assert.equal(liveFigure(withToday(todayBlock({ basis: 'close', estimate: false })), 'total'), null) // the server found no live contribution
})

test('nothing before the first answer, an unknown scope or a missing value', () => {
  assert.equal(liveFigure(undefined, 'total'), null)
  assert.equal(liveFigure(null, 'total'), null)
  assert.equal(liveFigure(raw(), 'bonds'), null)
  assert.equal(liveFigure(raw({ total: block({ live_value: null, change_usd: null, change_pct: null }) }), 'total'), null)
})

test('no prices yet: "getting prices" for one answer, then nothing', () => {
  const none = raw({ as_of: null })
  assert.deepEqual(liveFigure(none, 'total', { nullPolls: 1 }), { kind: 'pending' })
  assert.equal(liveFigure(none, 'total', { nullPolls: 2 }), null)
})

test('the sentence: server today figures for up, down, flat and small amounts; legacy movement names its interval', () => {
  assert.deepEqual(liveWords(liveFigure(withToday(todayBlock()), 'total')), { lead: 'Right now about', value: '$136,040', move: 'up $1,499 (+1.1%) today' })
  const down = liveWords(liveFigure(withToday(todayBlock({ change_usd: -1541, change_pct: -1.145 })), 'total'))
  assert.equal(down.move, 'down $1,541 (−1.1%) today')
  assert.equal(liveWords(liveFigure(withToday(todayBlock({ change_usd: 0.2, change_pct: 0.0001 })), 'total')).move, 'unchanged today')
  assert.equal(liveWords(liveFigure(withToday(todayBlock({ change_usd: 7.5, change_pct: 0.05 })), 'total')).move, 'up $7.50 (+0.05%) today')
  assert.equal(liveWords(liveFigure(raw(), 'total')).move, 'up $1,499 (+1.1%) since the last record')
  assert.equal(liveWords({ kind: 'pending' }), null)
})

test('"23 of 25 priced" only when some holdings are stale', () => {
  const stale = raw({ strategies: { ...raw().strategies, hold: block({ priced: 23, positions: 25, stale_symbols: ['AAA', 'BBB'] }) } })
  assert.equal(pricedNote(liveFigure(stale, 'hold')), '23 of 25 priced')
  assert.equal(pricedNote(liveFigure(raw(), 'hold')), null)
  const noPriced = raw({ strategies: { ...raw().strategies, hold: block({ priced: undefined, positions: 10, stale_symbols: ['A'] }) } })
  assert.equal(pricedNote(liveFigure(noPriced, 'hold')), '9 of 10 priced')
})

test('an answer older than five minutes is stale and says when the prices are from', () => {
  const at = new Date('2026-11-30T18:55:00Z')
  assert.equal(isStale(at, new Date(at.getTime() + STALE_MS)), false)
  assert.equal(isStale(at, new Date(at.getTime() + STALE_MS + 1)), true)
  assert.equal(isStale(null, new Date()), true)
  assert.match(asOfText(at, new Date(at.getTime() + 60_000)), /^as of \d\d:\d\d$/)
  assert.match(asOfText(at, new Date(at.getTime() + 10 * 60_000)), /^prices from \d\d:\d\d$/)
  assert.equal(asOfText(null, new Date()), '')
})

test('the last close: the day of the newest finished session, written as "Fri 27 Nov"', () => {
  assert.equal(closeDayText('2026-11-27'), 'Fri 27 Nov')
  assert.equal(closeDayText('2026-11-27T21:00:00Z'), 'Fri 27 Nov')
  assert.equal(closeDayText('nope'), null)
  const bars = (...ats) => ({ points: ats.map((at) => ({ at, total: 1 })) })
  // Monday 30 Nov 14:30 New York: today is not over, so the last close is Friday's (Thursday was a holiday, no bars)
  const monday = new Date('2026-11-30T19:30:00Z')
  const intraday = bars('2026-11-25T21:00:00Z', '2026-11-27T18:00:00Z', '2026-11-30T15:00:00Z')
  assert.equal(lastCloseDay({ intraday, now: monday }), '2026-11-27')
  assert.equal(lastCloseDay({ intraday, now: new Date('2026-11-30T21:30:00Z') }), '2026-11-30') // after 16:05 New York today has closed
  // no bars: the newest weekday of the daily series that is over (weekend rows only repeat the last total)
  const daily = [{ date: '2026-11-26', total: 1 }, { date: '2026-11-27', total: 1 }, { date: '2026-11-28', total: 1 }, { date: '2026-11-29', total: 1 }, { date: '2026-11-30', total: 1 }]
  assert.equal(lastCloseDay({ daily, now: monday }), '2026-11-27')
  assert.equal(lastCloseDay({ now: monday }), null)
})

test('movers: at most five each, one strategy on request, rows without a percentage dropped, nothing without prices', () => {
  const rows = (n, sign) => Array.from({ length: n }, (_, i) => ({ symbol: `S${i}`, strategy: i % 2 ? 'hunt' : 'hold', change_pct: sign * (i + 1), change_usd: sign * 10 * (i + 1) }))
  const m = liveMovers(raw({ movers: { best: [...rows(7, 1), { symbol: 'X', strategy: 'hold', change_pct: null, change_usd: 1 }], worst: rows(3, -1) } }))
  assert.equal(m.best.length, 5); assert.equal(m.best[0].symbol, 'S6'); assert.equal(m.worst[0].pct, -3)
  const holdOnly = liveMovers(raw({ movers: { best: rows(7, 1), worst: rows(3, -1) } }), { strategy: 'hold' })
  assert.ok(holdOnly.best.every((r) => r.strategy === 'hold'))
  assert.equal(hasMovers(liveMovers(raw())), false)
  assert.equal(hasMovers(liveMovers(raw({ as_of: null, movers: { best: rows(2, 1), worst: [] } }))), false)
  assert.equal(hasMovers(liveMovers(null)), false)
})

test('tile: every server basis supplies the label, sub, figure and percent', () => {
  const cases = [
    [todayBlock(), 'live', 'Today, so far', '+$1,499', '(+1.1%) · estimate', 'up'],
    [todayBlock({ basis: 'live_from_previous', change_usd: -20.5, change_pct: -0.02 }), 'live', 'Today, so far', '−$20.50', '(−0.02%) · estimate', 'down'],
    [todayBlock({ basis: 'close', start_value: 134541.19, change_usd: 1329.51, change_pct: 0.988180642, recorded_usd: 1329.51, since_record_usd: 0, estimate: false }), 'close', 'Today at the close', '+$1,330', '+0.99%', 'up'],
    [todayBlock({ basis: 'close_plus_live', change_usd: 1341.51, change_pct: 1, recorded_usd: 1329.51, since_record_usd: 12 }), 'live', 'Today, so far', '+$1,342', 'close +$1,330 · since then +$12 · estimate', 'up'],
    [todayBlock({ basis: 'last_trading_day', day: '2026-11-27', change_usd: 2594, change_pct: 1.97, recorded_usd: 2594, since_record_usd: 0, estimate: false }), 'last', 'Last trading day · Fri 27 Nov', '+$2,594', '+1.97%', 'up'],
    [todayBlock({ basis: 'none', change_usd: 0, change_pct: 0, estimate: false }), 'today', 'Today', '$0.00', '0.00%', 'flat'],
  ]
  for (const [answer, mode, label, value, sub, tone] of cases) {
    const tile = dayTile(withToday(answer))
    assert.deepEqual([tile.mode, tile.label, tile.value, tile.sub, tile.tone], [mode, label, value, sub, tone])
    assert.equal(tile.change, answer.change_usd)
    assert.equal(tile.pct, answer.change_pct)
  }
  const flat = dayTile(withToday(todayBlock({ change_usd: 0, change_pct: null })))
  assert.deepEqual([flat.value, flat.pct, flat.tone], ['$0.00', null, 'flat'])
})

test('mixed tiles omit zero or unknown parts and keep nonzero parts that cancel out', () => {
  const mixed = (recorded, live, estimate = true) => dayTile(withToday(todayBlock({ basis: 'close_plus_live', change_usd: 0, recorded_usd: recorded, since_record_usd: live, estimate }))).sub
  for (const estimate of [true, false]) {
    const suffix = estimate ? ' · estimate' : ''
    for (const zero of [0, -0, 0.004, -0.004, null, undefined]) {
      assert.equal(mixed(1329.51, zero, estimate), `close +$1,330${suffix}`)
      assert.equal(mixed(zero, 12, estimate), `since then +$12${suffix}`)
      assert.equal(mixed(zero, zero, estimate), estimate ? 'estimate' : '')
    }
  }
  assert.equal(mixed(1329.51, -1329.51), 'close +$1,330 · since then −$1,330 · estimate')
  assert.equal(mixed(12.34, -5.67), 'close +$12.34 · since then −$5.67 · estimate')
})

test('offsetting post-close movements show the server day total instead of the previous Crypto interval in history', () => {
  const official = todayFigure({
    total: {}, daily: [{ date: '2026-11-27', total: 10000 }, { date: '2026-11-30', total: 10400 }],
    asOf: new Date('2026-11-30T22:00:00Z'),
  })
  assert.equal(official.value, '+$400.00')
  const answer = withToday(todayBlock({
    start_value: 10100, change_usd: 300, change_pct: 300 / 10100 * 100,
    recorded_usd: 300, since_record_usd: 0, basis: 'close_plus_live',
  }), {
    hold: todayBlock({ change_usd: 350, recorded_usd: 300, since_record_usd: 50, basis: 'close_plus_live' }),
    hunt: todayBlock({ change_usd: 0, recorded_usd: 0, since_record_usd: 0, basis: 'none', estimate: false }),
    crypto: todayBlock({ change_usd: -50, recorded_usd: 0, since_record_usd: -50 }),
  })
  const tile = dayTile(answer)
  assert.equal((tile ?? official).value, '+$300') // the Overview's selection rule
  assert.equal(tile.pct, answer.today.total.change_pct)
  assert.equal(tile.label, 'Today, so far')
  assert.equal(tile.sub, 'close +$300 · estimate')
  assert.deepEqual(todayHeroFigure({ tile, official, isToday: true }), {
    kind: 'change', value: 300, pct: answer.today.total.change_pct,
    label: 'Today, so far', note: 'close +$300 · estimate',
  })
})

test('strategy tiles use only the server figure for their scope, including Crypto', () => {
  const strategies = {
    hold: todayBlock({ change_usd: 512, change_pct: 0.8 }),
    hunt: todayBlock({ change_usd: -25, change_pct: -0.05 }),
    crypto: todayBlock({ day: '2026-12-01', start_value: 10100, change_usd: 10, change_pct: 0.099, recorded_usd: 0, since_record_usd: 10 }),
  }
  const answer = withToday(todayBlock(), strategies)
  for (const scope of ['hold', 'hunt', 'crypto']) {
    const tile = dayTile(answer, scope)
    assert.equal(tile.change, strategies[scope].change_usd)
    assert.equal(tile.pct, strategies[scope].change_pct)
  }
  assert.equal(dayTile(answer, 'crypto').value, '+$10.00')
  assert.equal(dayTile(answer, 'crypto').sub, '(+0.10%) · estimate')
})

test('every basis prints estimate only for an explicitly true server flag', () => {
  for (const basis of ['live', 'live_from_previous', 'close', 'close_plus_live', 'last_trading_day', 'none']) {
    for (const estimate of [true, false, undefined]) {
      const tile = dayTile(withToday(todayBlock({ basis, estimate, recorded_usd: 100, since_record_usd: 0 })))
      assert.equal(tile.sub.includes('estimate'), estimate === true, `${basis} sub with ${estimate}`)
      assert.equal(tile.note.includes('estimate'), estimate === true, `${basis} note with ${estimate}`)
    }
  }
})

test('a cash-only sale keeps the exact daily gain and percentage without estimate wording', () => {
  for (const scope of ['hunt', 'crypto']) {
    const sold = todayBlock({ start_value: 10000, change_usd: 100, change_pct: 1, recorded_usd: 0, since_record_usd: 100, live_priced: 0, basis: 'live', estimate: false })
    const answer = withToday(sold, { [scope]: sold })
    answer.strategies[scope] = block({ official_value: 10100, live_value: 10100, change_usd: 0, change_pct: 0, positions: 0, priced: 0 })
    for (const currentScope of [scope, 'total']) {
      const tile = dayTile(answer, currentScope)
      assert.equal(`${tile.label} · ${tile.value} ${tile.sub}`, 'Today, so far · +$100 (+1.0%)')
      assert.equal(tile.change, 100)
      assert.equal(tile.pct, 1)
      assert.equal(tile.note, '')
      assert.equal(liveFigure(answer, currentScope), null)
      const hero = todayHeroFigure({ tile, official: null, isToday: true })
      assert.deepEqual([hero.value, hero.pct, hero.label, hero.note], [100, 1, 'Today, so far', ''])
    }
  }
})

test('missing today or unknown changes keep each usual official figure', () => {
  const official = { kind: 'change', value: 1330, pct: 0.99, note: null }
  const unknown = todayBlock({ change_usd: null })
  for (const answer of [undefined, null, raw(), withToday(null), withToday(unknown, { hold: unknown, hunt: unknown, crypto: unknown })]) {
    for (const scope of ['total', 'hold', 'hunt', 'crypto']) {
      const tile = dayTile(answer, scope)
      assert.equal(tile, null)
      assert.equal(todayHeroFigure({ tile, official, isToday: true }), official)
    }
  }
})

test('none or an unknown basis keeps a known server change for every scope with plain Today wording', () => {
  const official = { kind: 'change', value: 400, pct: 4, note: null }
  for (const basis of ['none', 'future_basis', undefined]) {
    const entry = todayBlock({ basis, change_usd: 0, change_pct: 0, estimate: false })
    const answer = withToday(entry, { hold: entry, hunt: entry, crypto: entry })
    for (const scope of ['total', 'hold', 'hunt', 'crypto']) {
      const tile = dayTile(answer, scope)
      assert.deepEqual([tile.label, tile.value, tile.sub, tile.note], ['Today', '$0.00', '0.00%', ''])
      assert.deepEqual(todayHeroFigure({ tile, official, isToday: true }), { kind: 'change', value: 0, pct: 0, label: 'Today', note: '' })
    }
  }
})

test('cash-only Hunting and Crypto show the server zero without live wording, even during market hours', () => {
  for (const market of ['open', 'after']) {
    const strategies = Object.fromEntries([['hunt', 32411.28], ['crypto', 19446.77]].map(([scope, value]) => [scope, todayBlock({
      start_value: value, change_usd: 0, change_pct: 0, recorded_usd: 0, since_record_usd: 0, basis: 'none', estimate: false,
    })]))
    const answer = raw({ market, today: { total: todayBlock({ basis: 'close', estimate: false }), strategies }, strategies: {
      ...raw().strategies,
      hunt: block({ official_value: 32411.28, live_value: 32411.28, positions: 0, priced: 0 }),
      crypto: block({ official_value: 19446.77, live_value: 19446.77, positions: 0, priced: 0 }),
    } })
    for (const scope of ['hunt', 'crypto']) {
      const tile = dayTile(answer, scope)
      assert.deepEqual([tile.label, tile.value, tile.sub, tile.note], ['Today', '$0.00', '0.00%', ''])
      assert.equal(liveFigure(answer, scope), null)
    }
  }
})

test('Today hero presents the same server figures and wording; past days keep their official figure', () => {
  const official = { kind: 'change', value: 1330, pct: 0.99, note: null }
  for (const answer of [
    todayBlock(),
    todayBlock({ basis: 'close', change_usd: 1330, change_pct: 0.99, recorded_usd: 1330, since_record_usd: 0, estimate: false }),
    todayBlock({ basis: 'close_plus_live', change_usd: 1342, change_pct: 1, recorded_usd: 1330, since_record_usd: 12 }),
  ]) {
    const tile = dayTile(withToday(answer))
    assert.deepEqual(todayHeroFigure({ tile, official, isToday: true }), { kind: 'change', value: answer.change_usd, pct: answer.change_pct, label: tile.label, note: tile.note })
    assert.equal(todayHeroFigure({ tile, official, isToday: false }), official)
  }
})
