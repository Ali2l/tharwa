import { memo, useId, useLayoutEffect, useState } from 'react'
import { motion } from 'motion/react'
import { useStill } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'

/** Layout position of el inside root (offsets, so entrance transforms on the tile never skew the drawing). */
function offsetIn(el, root) {
  let x = 0, y = 0, n = el
  while (n && n !== root) { x += n.offsetLeft; y += n.offsetTop; n = n.offsetParent }
  return n === root ? { x, y, w: el.offsetWidth, h: el.offsetHeight } : null
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)

/**
 * The circuit: one wire from the bot's hub to each strategy card. Its look is the state, read from the data:
 * live (light travels along it), paused (amber, broken), off (faint, unplugged), held (the whole bot is paused).
 * Geometry is measured from the DOM, so it follows any layout: a fan of curves when the cards sit to the right
 * of the hub, a vertical bus with branches when they sit below it (phones, narrow tiles).
 */
export const Circuit = memo(function Circuit({ boardRef, hubRef, cardRefs, rows, botPaused, play }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [geo, setGeo] = useState(null)
  const shape = rows.map((r) => r.key).join()

  useLayoutEffect(() => {
    const board = boardRef.current
    if (!board) return
    const measure = () => {
      const hub = hubRef.current ? offsetIn(hubRef.current, board) : null
      const ends = cardRefs.current.slice(0, rows.length).map((el) => (el ? offsetIn(el, board) : null))
      if (!hub || ends.some((e) => !e)) return
      // the stylesheet says which layout is in force (a container query sets --sys-layout on the board)
      const vertical = getComputedStyle(board).getPropertyValue('--sys-layout').trim() === 'stack'
      const port = (e) => ({ x: e.x, y: e.y + Math.min(e.h / 2, 30) })
      // a fan is centred on its first and last wire, so it stays still when a card grows
      const s = vertical ? { x: hub.x + hub.w / 2, y: hub.y + hub.h / 2 }
        : { x: hub.x + hub.w / 2, y: (port(ends[0]).y + port(ends[ends.length - 1]).y) / 2 }
      const wires = ends.map((e) => {
        const t = port(e)
        if (vertical) {
          const r = Math.min(14, Math.max(4, (t.x - s.x) / 2))
          return { s, t, d: `M ${s.x} ${s.y} V ${t.y - r} Q ${s.x} ${t.y} ${s.x + r} ${t.y} H ${t.x}`, mid: { x: (s.x + r + t.x) / 2, y: t.y } }
        }
        const dx = t.x - s.x
        const c1 = { x: s.x + dx * 0.5, y: s.y }, c2 = { x: t.x - dx * 0.55, y: t.y }
        // the point half way along the curve (t = 0.5), for the break marker
        const mid = { x: (s.x + 3 * c1.x + 3 * c2.x + t.x) / 8, y: (s.y + 3 * c1.y + 3 * c2.y + t.y) / 8 }
        return { s, t, d: `M ${s.x} ${s.y} C ${c1.x} ${c1.y}, ${c2.x} ${c2.y}, ${t.x} ${t.y}`, mid }
      })
      const next = { w: board.offsetWidth, h: board.offsetHeight, s, vertical, wires }
      setGeo((g) => (same(g, next) ? g : next))
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(board)
    cardRefs.current.forEach((el) => el && ro.observe(el))
    if (hubRef.current) ro.observe(hubRef.current)
    document.fonts?.ready.then(measure)
    const timers = [120, 900, 2000].map((ms) => setTimeout(measure, ms))
    return () => { ro.disconnect(); timers.forEach(clearTimeout) }
  }, [boardRef, hubRef, cardRefs, rows.length, shape])

  if (!geo) return null
  return (
    <svg className={`sys-circuit ${botPaused ? 'is-held' : ''} ${geo.vertical ? 'is-vertical' : ''}`} width={geo.w} height={geo.h} aria-hidden="true">
      <defs>
        <filter id={`${uid}-blur`} x="-20%" y="-50%" width="140%" height="200%"><feGaussianBlur stdDeviation="5" /></filter>
        {geo.wires.map((w, i) => (
          <linearGradient key={i} id={`${uid}-g${i}`} gradientUnits="userSpaceOnUse" x1={w.s.x} y1={w.s.y} x2={w.t.x} y2={w.t.y}>
            <stop offset="0" className="sys-stop-hub" />
            <stop offset="1" className="sys-stop-end" style={STRATEGY_VARS[rows[i]?.key]} />
          </linearGradient>
        ))}
      </defs>
      {geo.wires.map((w, i) => {
        const r = rows[i]
        if (!r) return null
        const mode = r.mode
        const delay = 0.55 + i * 0.14
        return (
          <g key={r.key} className={`sys-wire is-${mode}`} style={STRATEGY_VARS[r.key]}>
            <motion.path d={w.d} className="sys-wire-glow" filter={`url(#${uid}-blur)`}
              initial={still ? false : { pathLength: 0 }} animate={{ pathLength: play ? 1 : 0 }} transition={{ delay: delay + 0.08, duration: 1.15, ease: [0.65, 0, 0.35, 1] }} />
            <motion.path d={w.d} className="sys-wire-base" stroke={`url(#${uid}-g${i})`}
              initial={still ? false : { pathLength: 0 }} animate={{ pathLength: play ? 1 : 0 }} transition={{ delay, duration: 1.15, ease: [0.65, 0, 0.35, 1] }} />
            <path d={w.d} className="sys-wire-dash" />
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 1.05, duration: 0.5 }}>
              <path d={w.d} className="sys-wire-pulse" pathLength="100" style={{ animationDelay: `${-i * 0.45}s` }} />
              <circle cx={w.t.x} cy={w.t.y} r="4" className="sys-wire-end" />
              <g className="sys-wire-break" transform={`translate(${w.mid.x} ${w.mid.y})`}>
                <circle r="11" className="sys-break-disc" />
                {mode === 'off'
                  ? <path d="M-4 0h8" className="sys-break-glyph" />
                  : <><rect x="-4" y="-4.5" width="2.6" height="9" rx="0.8" className="sys-break-bar" /><rect x="1.4" y="-4.5" width="2.6" height="9" rx="0.8" className="sys-break-bar" /></>}
              </g>
            </motion.g>
          </g>
        )
      })}
      <motion.g className="sys-hub" transform={`translate(${geo.s.x} ${geo.s.y})`} initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 0.45, duration: 0.4 }}>
        <circle r="12" className="sys-hub-ping" />
        <circle r="9" className="sys-hub-ring" />
        <circle r="4.5" className="sys-hub-core" />
      </motion.g>
    </svg>
  )
})
