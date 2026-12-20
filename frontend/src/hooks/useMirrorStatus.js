import { useEffect, useState } from 'react'
import { api, fixtureMode } from '../api.js'

// A normal dashboard's 404 ends mirror checks for this loaded browser session, including shell remounts.
let notMirror = false

export default function useMirrorStatus() {
  const [status, setStatus] = useState(null)
  useEffect(() => {
    if (fixtureMode || notMirror) return
    let stopped = false
    let pending = false
    let timer
    const refresh = async () => {
      if (pending || stopped || notMirror) return
      pending = true
      try {
        const next = await api.getMirrorStatus()
        if (!stopped) setStatus(next)
      } catch (error) {
        if (error?.status === 404) {
          notMirror = true
          clearInterval(timer)
          if (!stopped) setStatus(null)
        }
        // A transient request failure keeps the last known state and retries on the next tick.
      } finally { pending = false }
    }
    void refresh()
    timer = setInterval(refresh, 30_000)
    return () => { stopped = true; clearInterval(timer) }
  }, [])
  return status
}
