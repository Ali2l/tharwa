import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useReducedMotion } from 'motion/react'

/** Element size via ResizeObserver (layout size, ignores entrance transforms). */
export function useMeasure() {
  const [size, setSize] = useState({ width: 0, height: 0 })
  const ro = useRef(null)
  const timers = useRef([])
  const ref = useCallback((el) => {
    ro.current?.disconnect()
    timers.current.forEach(clearTimeout)
    timers.current = []
    if (!el) return
    const measure = () => {
      const w = Math.round(el.offsetWidth), h = Math.round(el.offsetHeight)
      setSize((s) => (s.width === w && s.height === h ? s : { width: w, height: h }))
    }
    measure()
    // ResizeObserver only reports on rendered frames; re-check while fonts and entrances settle
    timers.current = [60, 600, 1800, 3200].map((ms) => window.setTimeout(measure, ms))
    ro.current = new ResizeObserver(measure)
    ro.current.observe(el)
  }, [])
  useEffect(() => () => { ro.current?.disconnect(); timers.current.forEach(clearTimeout) }, [])
  return [ref, size]
}

/** True while the tab is hidden; mirrors onto <html data-hidden> so CSS loops stop. */
export function useDocumentHidden() {
  const [hidden, setHidden] = useState(() => typeof document !== 'undefined' && document.hidden)
  useEffect(() => {
    const on = () => {
      setHidden(document.hidden)
      document.documentElement.dataset.hidden = String(document.hidden)
    }
    on()
    document.addEventListener('visibilitychange', on)
    return () => document.removeEventListener('visibilitychange', on)
  }, [])
  return hidden
}

/** Pointer spotlight: writes --mx/--my on the element without re-rendering React. */
export function useSpotlight() {
  const ref = useRef(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    let raf = 0
    const move = (e) => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const r = el.getBoundingClientRect()
        el.style.setProperty('--mx', `${e.clientX - r.left}px`)
        el.style.setProperty('--my', `${e.clientY - r.top}px`)
      })
    }
    el.addEventListener('pointermove', move)
    return () => { cancelAnimationFrame(raf); el.removeEventListener('pointermove', move) }
  }, [])
  return ref
}

/* "Still" = render every animated element in its final state. True under prefers-reduced-motion,
   or when the browser is not producing frames (hidden tab at load, virtual-time capture), so a
   capture never shows half-run choreography or zeroed numbers. */
const StillContext = createContext(false)
export function StillProvider({ children }) {
  const [frozen, setFrozen] = useState(false)
  useEffect(() => {
    let frames = 0, raf = 0
    const count = () => { frames++; raf = requestAnimationFrame(count) }
    raf = requestAnimationFrame(count)
    const t = setTimeout(() => { if (frames < 40 && !document.hidden) setFrozen(true) }, 2600)
    return () => { cancelAnimationFrame(raf); clearTimeout(t) }
  }, [])
  useEffect(() => { document.documentElement.dataset.still = String(frozen) }, [frozen])
  return <StillContext.Provider value={frozen}>{children}</StillContext.Provider>
}
export function useStill() {
  const reduce = useReducedMotion()
  const frozen = useContext(StillContext)
  return Boolean(reduce) || frozen
}

/* Clock: in fixtures mode it starts at the data snapshot time and runs forward, so the session
   states agree with the snapshot's market phase. With a real server, pass anchor={null}: real time. */
const ClockCtx = createContext(new Date())
export function ClockProvider({ anchor = null, children }) {
  const t0 = useRef(typeof performance !== 'undefined' ? performance.now() : 0)
  const anchorMs = anchor ? new Date(anchor).getTime() : null
  const compute = useCallback(
    () => (anchorMs == null ? new Date() : new Date(anchorMs + (performance.now() - t0.current))),
    [anchorMs],
  )
  const [now, setNow] = useState(compute)
  const hidden = useDocumentHidden()
  useEffect(() => {
    if (hidden) return
    let id = 0
    const tick = () => {
      const n = compute()
      setNow(n)
      id = window.setTimeout(tick, 1000 - (n.getTime() % 1000) + 5)
    }
    tick()
    return () => clearTimeout(id)
  }, [hidden, compute])
  return <ClockCtx.Provider value={now}>{children}</ClockCtx.Provider>
}
export const useNow = () => useContext(ClockCtx)

/** True once the element has been on screen (or immediately when still). Use to start draw-in animations as they scroll into view. */
export function useInViewOnce(margin = '0px 0px -8% 0px') {
  const still = useStill()
  const [seen, setSeen] = useState(false)
  const node = useRef(null)
  const ref = useCallback((el) => {
    node.current?.disconnect?.()
    if (!el) return
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setSeen(true); io.disconnect() } }, { rootMargin: margin })
    io.observe(el)
    node.current = io
  }, [margin])
  useEffect(() => () => node.current?.disconnect?.(), [])
  return [ref, seen || still]
}

/** Current viewport width in px (updates on resize, throttled to a frame). Use for "hide this column below N px". */
export function useViewportWidth() {
  const [w, setW] = useState(() => (typeof window === 'undefined' ? 1440 : window.innerWidth))
  useEffect(() => {
    let raf = 0
    const on = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => setW(window.innerWidth)) }
    window.addEventListener('resize', on)
    return () => { cancelAnimationFrame(raf); window.removeEventListener('resize', on) }
  }, [])
  return w
}
