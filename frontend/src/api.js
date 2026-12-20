import { createFixtureResponder } from './fixtures/responder.js'

export class ApiError extends Error {
  constructor(status, message) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

// Explicit ?fixtures= modes override the environment. VITE_USE_FIXTURES=0 uses the real API
// by default; without that setting, the standalone preview keeps its full sample data.
export function detectFixtureMode(search = '', enabled = '') {
  const value = new URLSearchParams(search).get('fixtures')
  if (value === 'empty') return 'empty'
  if (value === 'off') return 'off' // sample variant: Hold switched off and two weekly reports (to see those states)
  if (value === '1' || value === 'full') return 'full'
  if (value === '0' || enabled === '0') return null
  return 'full'
}

export const fixtureMode = detectFixtureMode(
  globalThis.location?.search,
  import.meta.env?.VITE_USE_FIXTURES,
)

function errorMessage(payload, fallback) {
  const detail = payload?.detail ?? payload?.message ?? payload
  if (typeof detail === 'string' && detail.trim()) return detail
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => typeof item === 'string' ? item : item?.msg).filter(Boolean)
    if (messages.length) return messages.join('; ')
  }
  return fallback
}

/* Control token. A server that protects its write calls answers 401 until it gets the token in an X-Control-Token header.
   It is kept for this browser session only (sessionStorage, memory when that is blocked) and sent on write (POST) calls only. */
const TOKEN_KEY = 'mrmrktkt.control-token'
let controlToken = null
try { controlToken = globalThis.sessionStorage?.getItem(TOKEN_KEY) || null } catch { controlToken = null }
export const getControlToken = () => controlToken
export function setControlToken(token) {
  controlToken = token ? String(token) : null
  try {
    if (controlToken) globalThis.sessionStorage?.setItem(TOKEN_KEY, controlToken)
    else globalThis.sessionStorage?.removeItem(TOKEN_KEY)
  } catch { /* kept in memory only */ }
}

// A client owns its fixture state, just as a real client sees one running bot.
export function createApi({ mode = fixtureMode, fetchImpl = globalThis.fetch, demandToken = null } = {}) {
  // fixtures only: ?token=<value> makes the sample writes answer 401 until that token is sent (to see the token dialog without a server)
  const demand = demandToken ?? (mode ? new URLSearchParams(globalThis.location?.search ?? '').get('token') : null)
  const fixtures = mode ? createFixtureResponder(mode) : null

  async function request(path, method = 'GET') {
    if (fixtures) {
      const { status, payload } = fixtures(path, method, { sent: controlToken, demand })
      if (status >= 400) throw new ApiError(status, errorMessage(payload, `Request failed (${status}).`))
      return payload
    }

    let response
    try {
      response = await fetchImpl(path, {
        method,
        headers: method === 'POST'
          ? { Accept: 'application/json', 'Content-Type': 'application/json', ...(controlToken ? { 'X-Control-Token': controlToken } : {}) }
          : { Accept: 'application/json' },
        ...(method === 'POST' ? { body: '{}' } : {}),
      })
    } catch (error) {
      throw new ApiError(0, error?.message || 'Cannot reach the dashboard server.')
    }

    let payload
    try {
      const raw = await response.text()
      try { payload = JSON.parse(raw) } catch { payload = raw }
    } catch {
      throw new ApiError(response.status, 'The server response could not be read.')
    }
    if (!response.ok) {
      throw new ApiError(response.status, errorMessage(payload, `Request failed (${response.status}).`))
    }
    if (typeof payload === 'string') throw new ApiError(response.status, 'The server returned an invalid JSON response.')
    return payload
  }

  return {
    getMirrorStatus: () => request('/api/mirror/status'),
    getOverview: () => request('/api/v2/overview'),
    getHistory: () => request('/api/v2/history'),
    getIntraday: () => request('/api/v2/intraday'),
    // display-only estimate from current prices (404 or 503 when the bot cannot give one: callers show nothing)
    getLive: () => request('/api/v2/live'),
    getSleeveHistory: (name) => request(`/api/v2/sleeves/${encodeURIComponent(name)}/history`),
    getHold: () => request('/api/v2/hold'),
    getActivity: (limit = 30) => request(`/api/v2/activity?limit=${encodeURIComponent(limit)}`),
    getCrypto: () => request('/api/v2/crypto'),
    getReports: () => request('/api/v2/reports'),
    getSettings: () => request('/api/v2/settings'),
    getTheses: () => request('/api/theses'),
    getThesis: (id) => request(`/api/theses/${encodeURIComponent(id)}`),
    getJudgeRuns: () => request('/api/judge-runs'),
    getMissedOpportunities: () => request('/api/missed-opportunities'),
    getSystem: () => request('/api/system'),
    // owner console: the day's story, things only the owner can do, what the operator changed, backups
    getV2System: () => request('/api/v2/system'),
    getToday: (date) => request(date ? `/api/v2/today?date=${encodeURIComponent(date)}` : '/api/v2/today'),
    getReadiness: () => request('/api/v2/readiness'),
    // what trades really cost (quotes saved with each order) and the fixed test of whether the analyst earns its keep
    getCosts: () => request('/api/v2/costs'),
    getAnalystTest: () => request('/api/v2/analyst-test'),
    getRequests: (status = 'all') => request(`/api/v2/requests?status=${encodeURIComponent(status)}`),
    markRequestDone: (id) => request(`/api/v2/requests/${encodeURIComponent(id)}/done`, 'POST'),
    getDecisions: (limit = 30, beforeId = null) => request(`/api/v2/decisions?limit=${encodeURIComponent(limit)}${beforeId != null ? `&before_id=${encodeURIComponent(beforeId)}` : ''}`),
    pauseAll: () => request('/api/v2/pause', 'POST'),
    resumeAll: () => request('/api/v2/resume', 'POST'),
    pauseSleeve: (name) => request(`/api/v2/sleeves/${encodeURIComponent(name)}/pause`, 'POST'),
    resumeSleeve: (name) => request(`/api/v2/sleeves/${encodeURIComponent(name)}/resume`, 'POST'),
  }
}

export const api = createApi()
