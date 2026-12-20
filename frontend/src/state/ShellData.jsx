import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, api, fixtureMode, getControlToken, setControlToken } from '../api.js'
import usePolling, { LIVE_INTERVAL_MS } from '../hooks/usePolling.js'
import useMirrorStatus from '../hooks/useMirrorStatus.js'
import { useNow } from '../hooks/ui.jsx'
import { confirmCopy, huntingOf, strategyRows, targetName } from '../data/strategies.js'
import { DAILY_MIN, recorded, seriesId, valueSeries } from '../data/series.js'
import { mirrorStatusText, writeAccess } from '../data/mirror.js'

/** What a hunting read answers while Hunting is switched off. Nothing is requested: callers get this instead of the server's 503,
    so `error.status === 503` keeps meaning "Hunting is off" everywhere. */
export const HUNT_OFF = new ApiError(503, 'Hunting is off')

/** Hunting reads (ideas, judge runs, missed moves) poll only while Hunting is on. Off: `{ data: null, error: HUNT_OFF, loading: false }`,
    with no request; not known yet: loading, with no request. */
function gateHunting(hunting, polled) {
  if (hunting === 'off') return { ...polled, data: null, error: HUNT_OFF, loading: false, updatedAt: null }
  if (hunting == null) return { ...polled, data: null, error: null, loading: true }
  return polled
}

/* Data every page and the shell need (status, ticker, palette). Pages may call usePolling(api...)
   for their own data; they should read overview/hold/crypto/theses/intraday from here instead of re-fetching. */
const DataCtx = createContext(null)
export function ShellDataProvider({ children }) {
  const mirrorStatus = useMirrorStatus()
  const mirror = useMemo(() => ({ status: mirrorStatus, isCopy: mirrorStatus?.source === 'copy', text: mirrorStatusText(mirrorStatus) }), [mirrorStatus])
  const overview = usePolling('overview', api.getOverview)
  const hold = usePolling('hold', api.getHold)
  const crypto = usePolling('crypto', api.getCrypto)
  const settings = usePolling('settings', api.getSettings)
  const system = usePolling('system', api.getSystem)
  // owner console: what needs the owner (also the nav badge and the Overview strip) and the backup line. A bot without these
  // endpoints answers an error: the badge, strip and card simply stay away.
  const requests = usePolling('requests', () => api.getRequests('all'))
  const v2system = usePolling('v2system', api.getV2System)
  const hunting = huntingOf(overview.data, settings.data)
  const thesesPoll = usePolling('theses', api.getTheses, { enabled: hunting === 'on' })
  const theses = useMemo(() => gateHunting(hunting, thesesPoll), [hunting, thesesPoll])
  // the since-launch valuation series (5-minute bars at first). A failure or an empty answer never breaks a page: the series helper falls back to the daily history.
  const intraday = usePolling('intraday', api.getIntraday)
  // the live estimate: once a minute, only while the page is visible, and not at all on a saved copy. A bot without it (404) or without prices yet (503) leaves `data` null: pages show nothing extra.
  const livePoll = usePolling('live', api.getLive, { enabled: !mirror.isCopy, interval: LIVE_INTERVAL_MS })
  const live = useLiveState(livePoll)
  const value = useMemo(() => ({ overview, hold, crypto, settings, system, requests, v2system, theses, intraday, live, hunting, fixtureMode, mirror }), [overview, hold, crypto, settings, system, requests, v2system, live, theses, intraday, hunting, mirror])
  return <DataCtx.Provider value={value}>{children}</DataCtx.Provider>
}
export const useShellData = () => useContext(DataCtx)

/** usePolling for the hunting endpoints (getJudgeRuns, getMissedOpportunities, getThesis): nothing is requested while Hunting is off
    (or not known yet). Off answers `{ data: null, error: HUNT_OFF (status 503), loading: false }`, like the server would. Ideas: use the shell's `theses`. */
export function useHuntPolling(key, loader) {
  const { hunting } = useShellData()
  const polled = usePolling(key, loader, { enabled: hunting === 'on' })
  return useMemo(() => gateHunting(hunting, polled), [hunting, polled])
}

/** The live poll plus how many answers in a row came without a price time (the page waits one answer for prices, then shows nothing). */
function useLiveState(poll) {
  const [nullPolls, setNullPolls] = useState(0)
  const { data, updatedAt } = poll
  useEffect(() => {
    if (!updatedAt) return
    setNullPolls((n) => (data && data.as_of == null ? n + 1 : 0))
  }, [updatedAt, data])
  return useMemo(() => ({ data, nullPolls, refresh: poll.refresh }), [data, nullPolls, poll.refresh])
}

const LOADING = { mode: 'loading', points: null, resolution: null }
/**
 * The series to draw for a value-over-time chart (see data/series.js): `{ mode, points, resolution }`.
 *   key    'total' | 'hold' | 'hunt' | 'crypto'
 *   daily  the polling result you already have for that key's daily history: `usePolling('history', api.getHistory)` for 'total',
 *          `usePolling('hold-history', () => api.getSleeveHistory('hold'))` for a strategy (its `.data.points` are read)
 * mode: 'daily' | 'intraday' (time-stamped points) | 'none' (nothing to draw: empty state) | 'loading' (points null: skeleton).
 * The daily history once it has 10 recorded days, the shell's intraday series before that; it waits for both answers, so a chart is
 * created once in its final kind. Polls that bring nothing new return the same object, so charts are not redrawn.
 * Feed `points` to the page's row builder (performanceRows, holdRows, ...) or hero line: they have the daily shape of the key.
 */
export function useValueSeries(key, daily) {
  const { intraday } = useShellData()
  const cache = useRef({ id: null, value: null })
  const dailyPoints = daily?.data?.points
  const dailyWaiting = !daily?.data && !daily?.error
  const intradayData = intraday.data
  const intradayWaiting = !intraday.data && !intraday.error
  return useMemo(() => {
    let next = LOADING
    if (!dailyWaiting) {
      const s = valueSeries({ key, daily: dailyPoints, intraday: intradayData })
      // the daily history is too short and the intraday series has not answered yet: wait for it (no chart drawn twice)
      next = intradayWaiting && recorded(dailyPoints, key) < DAILY_MIN ? LOADING : s
    }
    const id = next === LOADING ? 'loading' : seriesId(next)
    if (cache.current.id !== id) cache.current = { id, value: next }
    return cache.current.value
  }, [key, dailyPoints, dailyWaiting, intradayData, intradayWaiting])
}

/** Keeps the page clock in a ref (control results are stamped with it) without re-rendering the provider every second. */
function ClockTap({ tapRef }) {
  const now = useNow()
  useEffect(() => { tapRef.current = now }, [tapRef, now])
  return null
}

/* UI state shared across pages: pause (whole bot and per strategy, one flow with one token prompt), palette, toast, command registry. */
const UICtx = createContext(null)
export function UIProvider({ children }) {
  const { overview, system, settings, mirror } = useShellData()
  // ONE rule for "can this page write?": blocked on a saved copy and on any address but this computer. `isCopy` stays the name every control reads.
  const access = writeAccess({ isCopy: mirror.isCopy, hostname: globalThis.location?.hostname, fixtures: Boolean(fixtureMode) })
  const isCopy = access.blocked
  const blockHint = access.hint
  const copyRef = useRef(isCopy)
  copyRef.current = isCopy // async token retries and delayed palette actions must read the latest state
  const hintRef = useRef(blockHint)
  hintRef.current = blockHint
  const [ask, setAsk] = useState(null) // { action: 'pause'|'resume', target: 'all'|'hold'|'hunt'|'crypto' } waiting for confirmation
  const [tokenAsk, setTokenAsk] = useState(null) // { action, target, wrong, busy } while the token prompt is open
  const [pending, setPending] = useState({}) // target -> action in flight
  const [results, setResults] = useState({}) // target -> { ok, action, at, message, id } (latest outcome)
  const [tokenOn, setTokenOn] = useState(() => Boolean(getControlToken()))
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [toast, setToast] = useState(null)
  const [pausedAt, setPausedAt] = useState(null)
  const [registry, setRegistry] = useState({})
  const seq = useRef(0)
  const nowRef = useRef(null)
  const tokenWait = useRef(null)
  const apiPaused = overview.data?.bot?.state === 'paused'
  // paused only once the server says so: while a write (or its token prompt) is still open, the bot is shown as 'Pausing...', never as paused
  const paused = apiPaused
  const pausedSeen = useRef(null)
  useEffect(() => {
    if (!overview.data) return
    if (apiPaused && pausedSeen.current === false) setPausedAt(nowRef.current ?? new Date())
    if (!apiPaused) setPausedAt(null)
    pausedSeen.current = apiPaused
  }, [apiPaused, overview.data])
  const rOverview = overview.refresh, rSystem = system.refresh

  const say = useCallback((text) => setToast({ id: ++seq.current, text }), [])

  const askToken = useCallback((info) => new Promise((resolve) => { tokenWait.current = resolve; setTokenAsk({ ...info, busy: false }) }), [])
  const submitToken = useCallback((token) => { const r = tokenWait.current; tokenWait.current = null; setTokenAsk((t) => (t ? { ...t, busy: true } : t)); r?.(token) }, [])
  const cancelToken = useCallback(() => { const r = tokenWait.current; tokenWait.current = null; setTokenAsk(null); r?.(null) }, [])
  const forgetToken = useCallback(() => { setControlToken(null); setTokenOn(false); say('Control token forgotten') }, [say])
  useEffect(() => {
    if (!isCopy) return
    setAsk(null)
    cancelToken()
  }, [isCopy, cancelToken])

  /** Runs one write (`send` returns a promise). A 401 opens the token prompt and retries with the token (kept for this browser session).
      Throws the last error; `info` names the write in the prompt: { action, target, label? }. */
  const withToken = useCallback(async (send, info) => {
    for (;;) {
      try { return await send() } catch (e) {
        if (e?.status !== 401) throw e
        if (copyRef.current) throw new ApiError(503, hintRef.current)
        const had = Boolean(getControlToken())
        if (had) { setControlToken(null); setTokenOn(false) }
        const token = await askToken({ ...info, wrong: had })
        if (copyRef.current) throw new ApiError(503, hintRef.current)
        if (!token) throw new ApiError(401, 'No token given')
        setControlToken(token); setTokenOn(true)
      }
    }
  }, [askToken])

  /** One write. action 'pause'|'resume', target 'all'|'hold'|'hunt'|'crypto'. A 401 opens the token prompt and retries with the token
      (kept for this browser session). Resolves { ok, message? }; it never throws. */
  const control = useCallback(async (action, target) => {
    if (copyRef.current) return { ok: false, action, message: hintRef.current }
    setPending((p) => ({ ...p, [target]: action }))
    const send = () => {
      if (copyRef.current) throw new ApiError(503, hintRef.current)
      return target === 'all' ? (action === 'pause' ? api.pauseAll() : api.resumeAll()) : (action === 'pause' ? api.pauseSleeve(target) : api.resumeSleeve(target))
    }
    let outcome
    try {
      const res = await withToken(send, { action, target })
      setTokenAsk(null)
      // read the new state before the result shows, so the pill and the result line change together
      await Promise.all([rOverview(), rSystem()])
      outcome = { ok: true, action, value: res?.value ?? null }
      say(`${targetName(target)} ${action === 'pause' ? 'paused' : 'resumed'}`)
    } catch (e) {
      setTokenAsk(null)
      outcome = { ok: false, action, message: e?.message || 'The bot did not answer.' }
      say(`Could not ${action} ${target === 'all' ? 'the bot' : targetName(target)}${outcome.message ? `: ${outcome.message}` : ''}`)
    }
    setResults((r) => ({ ...r, [target]: { ...outcome, at: nowRef.current ?? new Date(), id: (r[target]?.id ?? 0) + 1 } }))
    setPending((p) => { const n = { ...p }; delete n[target]; return n })
    return outcome
  }, [withToken, rOverview, rSystem, say])

  /** Any other write (for example marking a request done), with the same token prompt. `label` names it in the prompt ("mark this done").
      Resolves { ok, value?, message? }; it never throws. A saved copy never writes. */
  const write = useCallback(async (send, label) => {
    if (copyRef.current) return { ok: false, message: hintRef.current }
    try {
      const value = await withToken(() => { if (copyRef.current) throw new ApiError(503, hintRef.current); return send() }, { action: 'write', target: 'other', label })
      setTokenAsk(null)
      return { ok: true, value }
    } catch (e) {
      setTokenAsk(null)
      say(`Could not ${label ?? 'save that'}: ${e?.message || 'The bot did not answer.'}`)
      return { ok: false, message: e?.message || 'The bot did not answer.' }
    }
  }, [withToken, say])

  const setPaused = useCallback((next) => control(next ? 'pause' : 'resume', 'all'), [control])

  const askControl = useCallback((action, target) => { if (!copyRef.current) setAsk({ action, target }) }, [])
  const cancelAsk = useCallback(() => setAsk(null), [])
  const confirmAsk = useCallback(() => {
    if (!ask || copyRef.current) return
    const a = ask
    setAsk(null)
    if (a.target === 'all') setPaused(a.action === 'pause')
    else control(a.action, a.target)
  }, [ask, control, setPaused])
  const askCopy = useMemo(() => (ask ? confirmCopy(ask.action, ask.target, strategyRows(overview.data, settings.data, paused).find((r) => r.key === ask.target)) : null), [ask, overview.data, settings.data, paused])
  // the old "confirm pause the bot" switch still works for callers that use it
  const setConfirmOpen = useCallback((open) => setAsk(open && !copyRef.current ? { action: 'pause', target: 'all' } : null), [])

  const register = useCallback((id, group) => {
    setRegistry((r) => ({ ...r, [id]: group }))
    return () => setRegistry((r) => { const n = { ...r }; delete n[id]; return n })
  }, [])

  const value = useMemo(() => ({
    paused, pausedAt, setPaused, isCopy, blockHint, blockReason: access.reason, confirmOpen: ask != null, setConfirmOpen, paletteOpen, setPaletteOpen, toast, say, registry, register,
    control, write, askControl, ask, askCopy, cancelAsk, confirmAsk, tokenAsk, submitToken, cancelToken, pending, results, tokenOn, forgetToken,
  }), [paused, pausedAt, setPaused, isCopy, blockHint, access.reason, ask, setConfirmOpen, paletteOpen, toast, say, registry, register, control, write, askControl, askCopy, cancelAsk, confirmAsk, tokenAsk, submitToken, cancelToken, pending, results, tokenOn, forgetToken])

  useEffect(() => { document.documentElement.dataset.paused = String(paused) }, [paused])
  return <UICtx.Provider value={value}><ClockTap tapRef={nowRef} />{children}</UICtx.Provider>
}
export const useUI = () => useContext(UICtx)

/** Register page-specific palette commands. `items` must be memoised.
    items: [{ id, label, hint?, keywords?, run }]  */
export function usePaletteCommands(group, items) {
  const { register } = useUI()
  useEffect(() => register(group, { heading: group, items }), [register, group, items])
}
