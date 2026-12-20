import assert from 'node:assert/strict'
import test from 'node:test'
import { ApiError, createApi, detectFixtureMode, setControlToken } from '../src/api.js'

const noNetwork = () => assert.fail('Fixture calls must not use the network')
const nyParts = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
  weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
function sessionTime(at) {
  const parts = Object.fromEntries(nyParts.formatToParts(new Date(at)).map(({ type, value }) => [type, value]))
  return { date: `${parts.year}-${parts.month}-${parts.day}`, weekday: parts.weekday, minutes: Number(parts.hour) * 60 + Number(parts.minute) }
}

test('every explicit fixture mode takes precedence over the environment default', () => {
  const rows = [
    ['?fixtures=empty', 'empty'], ['?fixtures=off', 'off'],
    ['?fixtures=1', 'full'], ['?fixtures=full', 'full'], ['?fixtures=0', null],
  ]
  for (const enabled of [undefined, '', '0', '1']) {
    for (const [search, expected] of rows) {
      assert.equal(detectFixtureMode(search, enabled), expected, `${search}, enabled=${enabled}`)
    }
    for (const search of ['', '?unrelated=1']) {
      assert.equal(detectFixtureMode(search, enabled), enabled === '0' ? null : 'full', `absent fixtures, enabled=${enabled}`)
    }
  }
})

test('request failures preserve HTTP status and detail, distinguish network errors, and reject non-JSON bodies', async () => {
  for (const [status, detail] of [[503, 'Ledger unavailable'], [403, 'Controls require a local Origin']]) {
    const client = createApi({ mode: null, fetchImpl: async () => new Response(JSON.stringify({ detail }), { status }) })
    await assert.rejects(client.pauseAll(), (error) => error instanceof ApiError && error.status === status && error.message === detail)
  }
  const validation = createApi({ mode: null, fetchImpl: async () => new Response(JSON.stringify({ detail: [{ msg: 'Invalid limit' }] }), { status: 422 }) })
  await assert.rejects(validation.getActivity(-1), { status: 422, message: 'Invalid limit' })
  const network = createApi({ mode: null, fetchImpl: async () => { throw new TypeError('Connection refused') } })
  await assert.rejects(network.getOverview(), { status: 0, message: 'Connection refused' })
  const invalid = createApi({ mode: null, fetchImpl: async () => new Response('<html>Proxy not ready</html>') })
  await assert.rejects(invalid.getOverview(), { status: 200, message: 'The server returned an invalid JSON response.' })
})

test('a 401 write rejects until the control token is supplied, and GET requests never send the token', async () => {
  const calls = []
  setControlToken(null)
  const client = createApi({ mode: null, fetchImpl: async (url, options) => {
    calls.push({ url, ...options })
    if (options.method === 'POST' && options.headers['X-Control-Token'] !== 'session-secret') {
      return new Response(JSON.stringify({ detail: 'Control token required' }), { status: 401 })
    }
    return new Response(JSON.stringify({ state: 'running' }))
  } })
  try {
    await assert.rejects(client.pauseAll(), { status: 401, message: 'Control token required' })
    setControlToken('session-secret')
    await client.pauseAll()
    await client.resumeAll()
    await client.pauseSleeve('hold')
    await client.resumeSleeve('hold')
    await client.getOverview()
    await client.getHold()
    await client.getIntraday()
    for (const call of calls.slice(1).filter(({ method }) => method === 'POST')) {
      assert.equal(call.headers['X-Control-Token'], 'session-secret')
      assert.equal(call.headers['Content-Type'], 'application/json')
      assert.equal(call.body, '{}')
    }
    for (const call of calls.filter(({ method }) => method === 'GET')) {
      assert.equal(Object.hasOwn(call.headers, 'X-Control-Token'), false)
      assert.equal(Object.hasOwn(call, 'body'), false)
    }
    assert.equal(calls.at(-1).url, '/api/v2/intraday')
  } finally {
    setControlToken(null)
  }
})

test('fixture reads and writes stay local, and pausing one strategy leaves the bot and other strategies running', async () => {
  for (const mode of ['full', 'off', 'empty']) {
    const client = createApi({ mode, fetchImpl: noNetwork })
    await Promise.all([
      client.getOverview(), client.getHistory(), client.getIntraday(), client.getHold(), client.getCrypto(),
      client.getReports(), client.getSettings(), client.getSystem(), client.getActivity(), client.getSleeveHistory('hold'),
    ])
    if (mode !== 'empty') {
      const ideas = await client.getTheses()
      await Promise.all([client.getThesis(ideas[0].id), client.getJudgeRuns(), client.getMissedOpportunities()])
    } else {
      await assert.rejects(client.getTheses(), { status: 503 })
    }
    await client.pauseSleeve('hold')
    const overview = await client.getOverview()
    assert.equal(overview.sleeves.find(({ name }) => name === 'hold').state, 'paused')
    assert.equal(overview.bot.state, 'running')
    assert.equal((await client.getSystem()).paused, false)
    assert.ok(overview.sleeves.filter(({ name }) => name !== 'hold').every(({ state }) => state === 'active'))
  }
})

test('full intraday samples are deterministic regular-session values whose daily closes match history', async () => {
  const client = createApi({ mode: 'full', fetchImpl: noNetwork })
  const [intraday, history, hold] = await Promise.all([client.getIntraday(), client.getHistory(), client.getHold()])
  assert.equal(intraday.resolution, '1Hour')
  assert.equal(intraday.reason, null)
  assert.ok(intraday.points.length > 30)
  assert.deepEqual(await client.getIntraday(), intraday)
  assert.deepEqual(await createApi({ mode: 'full', fetchImpl: noNetwork }).getIntraday(), intraday)
  assert.deepEqual(await createApi({ mode: 'off', fetchImpl: noNetwork }).getIntraday(), intraday)
  assert.equal(hold.ranking_as_of, hold.last_rebalance.date)

  const lastDay = history.points.at(-1).date
  const cutoff = new Date(`${lastDay}T00:00:00Z`)
  cutoff.setUTCDate(cutoff.getUTCDate() - 29)
  const firstDay = cutoff.toISOString().slice(0, 10)
  const daily = new Map(history.points.map((point) => [point.date, point]))
  const firstPerDay = new Map()
  const lastPerDay = new Map()
  let previousAt = -Infinity
  for (const point of intraday.points) {
    const at = Date.parse(point.at)
    assert.ok(Number.isFinite(at) && at > previousAt, `timestamps must increase: ${point.at}`)
    assert.ok(at >= Date.parse(intraday.from) && at <= Date.parse(intraday.as_of))
    const local = sessionTime(point.at)
    assert.ok(local.date >= firstDay && local.date <= lastDay)
    assert.ok(local.weekday !== 'Sat' && local.weekday !== 'Sun')
    assert.ok(local.minutes >= 570 && local.minutes <= 960, `outside New York regular hours: ${point.at}`)
    if (!firstPerDay.has(local.date)) firstPerDay.set(local.date, point)
    lastPerDay.set(local.date, point)
    previousAt = at
  }
  const expectedDays = history.points.filter(({ date }) => {
    const weekday = new Date(`${date}T12:00:00Z`).getUTCDay()
    return date >= firstDay && date <= lastDay && weekday > 0 && weekday < 6
  }).map(({ date }) => date)
  assert.deepEqual([...lastPerDay.keys()], expectedDays)
  for (const [date, close] of lastPerDay) {
    const previous = history.points[history.points.findIndex((point) => point.date === date) - 1]
    assert.equal(firstPerDay.get(date).total, previous.total, `total begins at previous daily close on ${date}`)
    assert.deepEqual(firstPerDay.get(date).sleeves, previous.sleeves)
    assert.equal(close.total, daily.get(date).total, `total at ${date} close`)
    assert.deepEqual(close.sleeves, daily.get(date).sleeves, `strategies at ${date} close`)
    assert.equal(sessionTime(close.at).minutes, 960)
  }
  assert.equal(new Date(lastPerDay.get('2026-10-30').at).getUTCHours(), 20)
  assert.equal(new Date(lastPerDay.get('2026-11-02').at).getUTCHours(), 21)
})

test('empty intraday sample has one funded launch point and no ranking date', async () => {
  const client = createApi({ mode: 'empty', fetchImpl: noNetwork })
  const [intraday, overview, hold] = await Promise.all([client.getIntraday(), client.getOverview(), client.getHold()])
  assert.equal(intraday.reason, null)
  assert.equal(Date.parse(intraday.from), Date.parse(overview.total.started_at))
  assert.equal(Date.parse(intraday.as_of), Date.parse(overview.as_of))
  assert.equal(intraday.points.length, 1)
  assert.equal(Date.parse(intraday.points[0].at), Date.parse(overview.total.started_at))
  assert.equal(intraday.points[0].total, overview.total.value)
  assert.deepEqual(intraday.points[0].sleeves, Object.fromEntries(overview.sleeves.map(({ name, cash }) => [name, cash])))
  assert.equal(hold.ranking_as_of, null)
})
