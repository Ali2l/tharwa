import full from './full.json' with { type: 'json' }
import empty from './empty.json' with { type: 'json' }
import { createIntradayFixture } from './intraday.js'
import { createConsoleFixture } from './console.js'
import { createReadinessFixture } from './readiness.js'
import { applyCryptoRule } from './cryptoRule.js'
import { applyJudgeRuns } from './judgeRuns.js'
import { applyHoldWhy } from './holdWhy.js'
import { createCostsFixture } from './costs.js'
import { createAnalystTestFixture } from './analystTest.js'
import { createLiveFixture } from './live.js'

const copy = (value) => structuredClone(value)

export function createFixtureResponder(mode) {
  const data = copy(mode === 'empty' ? empty : full)
  const accountType = new URLSearchParams(globalThis.location?.search ?? '').get('account_type')
  if (accountType === 'live') data.overview.account_type = 'live'
  else if (accountType === 'missing') delete data.overview.account_type
  data.hold.ranking_as_of = data.hold.last_rebalance?.date ?? null
  data.intraday = createIntradayFixture(data)
  if (mode === 'off') {
    // ?fixtures=off: the full sample with Hold switched off and a second (older) weekly report; the API shapes are unchanged
    data.overview.sleeves.find((s) => s.name === 'hold').enabled = false
    data.settings.hold.enabled = false
    const prev = copy(data.reports.weekly[0])
    const shift = (d) => new Date(Date.parse(`${d}T12:00:00Z`) - 7 * 86_400_000).toISOString().slice(0, 10)
    prev.week_start = shift(prev.week_start); prev.week_end = shift(prev.week_end); prev.generated_at = new Date(Date.parse(prev.generated_at) - 7 * 86_400_000).toISOString()
    prev.track_record = { count: 3, hit_rate: 0.333, mean_excess: -0.012, by_conviction: prev.track_record?.by_conviction }
    data.reports.weekly.push(prev)
  }
  applyJudgeRuns(data)
  applyHoldWhy(data)
  applyCryptoRule(data, new URLSearchParams(globalThis.location?.search ?? '').get('crypto') ?? (mode === 'empty' ? 'fixed' : 'top'))
  const consoleFx = createConsoleFixture(data, mode)
  // ?readiness=early | advanced | none picks the sample (default: the empty sample is the early state, the others the advanced one)
  const rVariant = new URLSearchParams(globalThis.location?.search ?? '').get('readiness') ?? (mode === 'empty' ? 'early' : 'advanced')
  Object.assign(data.crypto, consoleFx.cryptoExtras()) // the Alpaca account block (null when Crypto is simulated)
  const ok = (payload) => ({ status: 200, payload: copy(payload) })
  const fail = (status, detail) => ({ status, payload: { detail } })
  let lastMutation = new Date(data.overview.as_of).getTime()

  function activity(sleeve, paused) {
    // Advance from the snapshot so the judge's "today" remains deterministic.
    const at = new Date(++lastMutation).toISOString()
    data.overview.as_of = at
    data.activity.unshift({
      at, sleeve, kind: paused ? 'paused' : 'resumed',
      text: `${sleeve ? `${sleeve[0].toUpperCase()}${sleeve.slice(1)} sleeve` : 'Bot'} ${paused ? 'paused' : 'resumed'}: manual.`,
      detail: { ...(sleeve ? { sleeve } : {}), reason: 'manual' },
    })
  }

  return (path, method = 'GET', { sent = null, demand = null } = {}) => {
    const url = new URL(path, 'http://fixtures.local')
    const pathname = url.pathname

    if (method === 'POST') {
      if (demand && sent !== demand) return fail(401, sent ? 'Invalid control token' : 'Control token required')
      const global = pathname.match(/^\/api\/v2\/(pause|resume)$/)
      if (global) {
        const paused = global[1] === 'pause'
        if (data.system.paused !== paused) activity(null, paused)
        data.system.paused = paused
        data.overview.bot.state = paused ? 'paused' : 'running'
        return ok({ state: data.overview.bot.state })
      }
      const sleeveMatch = pathname.match(/^\/api\/v2\/sleeves\/([^/]+)\/(pause|resume)$/)
      if (sleeveMatch) {
        const sleeve = data.overview.sleeves.find((item) => item.name === decodeURIComponent(sleeveMatch[1]))
        if (!sleeve) return fail(404, 'Unknown sleeve')
        const paused = sleeveMatch[2] === 'pause'
        if (!paused && sleeve.value === null) return fail(503, 'Cannot change sleeve state: Current prices are unavailable')
        if (sleeve.state !== (paused ? 'paused' : 'active')) activity(sleeve.name, paused)
        sleeve.state = paused ? 'paused' : 'active'
        sleeve.state_reason = paused ? 'manual' : ''
        if (!paused) sleeve.drawdown_pct = sleeve.return_pct === null ? null : 0
        return ok({ name: sleeve.name, state: sleeve.state, state_reason: sleeve.state_reason,
          ...(!paused ? { value: sleeve.value } : {}) })
      }
      const done = pathname.match(/^\/api\/v2\/requests\/([^/]+)\/done$/)
      if (done) {
        const row = consoleFx.markDone(decodeURIComponent(done[1]), new Date(++lastMutation).toISOString())
        return row ? ok(row) : fail(404, 'Unknown request')
      }
      return fail(404, 'Unknown fixture endpoint')
    }
    if (method !== 'GET') return fail(405, 'Method not allowed')

    const reads = {
      '/api/v2/overview': data.overview,
      '/api/v2/history': data.history,
      '/api/v2/intraday': data.intraday,
      '/api/v2/hold': data.hold,
      '/api/v2/crypto': data.crypto,
      '/api/v2/reports': data.reports,
      '/api/v2/settings': data.settings,
      '/api/system': data.system,
    }
    if (Object.hasOwn(reads, pathname)) return ok(reads[pathname])
    if (pathname === '/api/v2/readiness') return ok(createReadinessFixture(rVariant, data.overview.as_of))
    if (pathname === '/api/v2/costs') return ok(createCostsFixture(data.overview.as_of, new URLSearchParams(globalThis.location?.search ?? '').get('costs') ?? (mode === 'empty' ? 'unmeasured' : 'mixed')))
    if (pathname === '/api/v2/analyst-test') {
      const v = new URLSearchParams(globalThis.location?.search ?? '').get('analyst') ?? (mode === 'empty' ? 'too_early' : 'adds_value')
      return v === 'none' ? fail(404, 'The analyst test is not available yet') : ok(createAnalystTestFixture(data.overview.as_of, v))
    }
    if (pathname === '/api/v2/live') {
      const live = createLiveFixture(data, new URLSearchParams(globalThis.location?.search ?? '').get('live') ?? (mode === 'empty' ? 'missing' : 'open'))
      return live ? ok(live) : fail(404, 'The live estimate is not available')
    }
    if (pathname === '/api/v2/system') return ok(consoleFx.system())
    if (pathname === '/api/v2/today') {
      const date = url.searchParams.get('date')
      if (date != null && !/^\d{4}-\d{2}-\d{2}$/.test(date)) return fail(422, 'Date must be YYYY-MM-DD')
      return ok(consoleFx.today(date))
    }
    if (pathname === '/api/v2/requests') {
      const status = url.searchParams.get('status') ?? 'open'
      if (!['open', 'all'].includes(status)) return fail(422, 'Status must be open or all')
      return ok(consoleFx.requests(status))
    }
    if (pathname === '/api/v2/decisions') {
      const limit = Number(url.searchParams.get('limit') ?? 30)
      const before = url.searchParams.get('before_id')
      if (!Number.isInteger(limit) || limit < 0 || limit > 500) return fail(422, 'Limit must be an integer from 0 to 500')
      return ok(consoleFx.decisions(limit, before == null ? null : Number(before)))
    }
    if (pathname === '/api/v2/activity') {
      const limit = Number(url.searchParams.get('limit') ?? 30)
      if (!Number.isInteger(limit) || limit < 0 || limit > 500) return fail(422, 'Activity limit must be an integer from 0 to 500')
      return ok(data.activity.slice(0, limit))
    }
    const sleeveMatch = pathname.match(/^\/api\/v2\/sleeves\/([^/]+)\/history$/)
    if (sleeveMatch) {
      const history = data.sleeveHistory[decodeURIComponent(sleeveMatch[1])]
      return history ? ok(history) : fail(404, 'Unknown sleeve')
    }
    if (pathname === '/api/theses' || pathname.startsWith('/api/theses/')
      || pathname === '/api/judge-runs' || pathname === '/api/missed-opportunities') {
      if (!data.settings.hunt.enabled) return fail(503, 'The hunting sleeve is off or unavailable')
      if (pathname === '/api/theses') return ok(data.theses.map(({ events, ...record }) => record))
      if (pathname === '/api/judge-runs') return ok(data.judgeRuns)
      if (pathname === '/api/missed-opportunities') return ok(data.missedOpportunities)
      const id = decodeURIComponent(pathname.slice('/api/theses/'.length))
      const thesis = data.theses.find((item) => String(item.id) === id)
      return thesis ? ok(thesis) : fail(404, 'Unknown thesis id')
    }
    return fail(404, 'Unknown fixture endpoint')
  }
}
