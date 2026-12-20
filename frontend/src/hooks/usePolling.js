import { useCallback, useEffect, useRef, useState } from 'react'

export const INTERVAL_MS = 30_000
export const LIVE_INTERVAL_MS = 60_000

/** Poll `loader` every 30 s (or `interval`) while the tab is visible. Returns { data, error, loading, refresh, updatedAt }.
    `enabled: false` sends nothing (no request, no timer) and keeps the state as it was; polling starts when it turns true.
    Hunting data goes through `useHuntPolling` (state/ShellData.jsx), which uses this to send nothing while Hunting is off. */
export function usePolling(key, loader, { enabled = true, interval = INTERVAL_MS } = {}) {
  const loaderRef = useRef(loader)
  loaderRef.current = loader
  const requestRef = useRef(0)
  const mountedRef = useRef(false)
  const keyRef = useRef(key)
  const enabledRef = useRef(enabled)
  enabledRef.current = enabled
  const [state, setState] = useState({ key, data: null, error: null, loading: true, updatedAt: null })

  const refresh = useCallback(async () => {
    if (!mountedRef.current || !enabledRef.current || document.visibilityState === 'hidden') return
    const sequence = ++requestRef.current
    const resourceKey = keyRef.current
    setState((previous) => ({ ...previous, loading: previous.updatedAt === null && previous.error === null }))
    try {
      const data = await loaderRef.current()
      if (mountedRef.current && sequence === requestRef.current && resourceKey === keyRef.current) {
        setState({ key: resourceKey, data, error: null, loading: false, updatedAt: new Date() })
      }
      return data
    } catch (error) {
      if (mountedRef.current && sequence === requestRef.current && resourceKey === keyRef.current) {
        setState((previous) => ({ ...previous, error, loading: false }))
      }
      return undefined
    }
  }, [])

  useEffect(() => {
    keyRef.current = key
    mountedRef.current = true
    ++requestRef.current
    setState((previous) => previous.key === key ? previous : {
      key, data: null, error: null, loading: true, updatedAt: null,
    })
    if (!enabled) return () => { mountedRef.current = false; ++requestRef.current }
    let timer
    const start = () => {
      clearInterval(timer)
      if (document.visibilityState !== 'hidden') {
        void refresh()
        timer = setInterval(refresh, interval)
      }
    }
    start()
    document.addEventListener('visibilitychange', start)
    return () => {
      mountedRef.current = false
      ++requestRef.current
      clearInterval(timer)
      document.removeEventListener('visibilitychange', start)
    }
  }, [key, refresh, enabled, interval])

  const current = state.key === key ? state : { data: null, error: null, loading: true, updatedAt: null }
  return { data: current.data, error: current.error, loading: current.loading, refresh, updatedAt: current.updatedAt }
}

export default usePolling
