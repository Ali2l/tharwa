import { motion } from 'motion/react'
import { useId, useMemo } from 'react'
import { useMeasure, useStill } from '../hooks/ui.jsx'

/**
 * Sparkline: a glowing line with gradient fill that draws itself in. Fills the width of its parent.
 * Props: data (numbers, null = gap, never filled in); color (any CSS colour, e.g. 'var(--hold)');
 * height; baseline (draws a faint reference line); delay (s); dot (end marker); play (false holds the draw).
 */
export function Sparkline({ data: raw, color = 'var(--accent)', height = 56, baseline, delay = 0, dot = true, fill = true, play = true, className = '' }) {
  const data = raw ?? []
  const still = useStill()
  const gid = useId().replace(/:/g, '')
  const [ref, { width }] = useMeasure()
  const shape = useMemo(() => {
    if (!width) return null
    const vals = data.filter((v) => v != null)
    if (!vals.length) return null
    const min = Math.min(...vals, baseline ?? Infinity)
    const max = Math.max(...vals, baseline ?? -Infinity)
    const pad = 5
    const sx = (i) => (i / Math.max(1, data.length - 1)) * (width - pad * 2) + pad
    const sy = (v) => height - pad - ((v - min) / (max - min || 1)) * (height - pad * 2)
    const runs = []
    let cur = []
    data.forEach((v, i) => { if (v == null) { if (cur.length) runs.push(cur); cur = []; return } cur.push([sx(i), sy(v)]) })
    if (cur.length) runs.push(cur)
    const f = (n) => n.toFixed(1)
    const line = runs.map((r) => 'M' + r.map(([x, y]) => `${f(x)},${f(y)}`).join('L')).join('')
    const area = runs.filter((r) => r.length > 1).map((r) => 'M' + r.map(([x, y]) => `${f(x)},${f(y)}`).join('L') + `L${f(r.at(-1)[0])},${height}L${f(r[0][0])},${height}Z`).join('')
    if (!runs.length) return null
    const last = runs.at(-1).at(-1)
    return { line, area, last, baseY: baseline != null ? sy(baseline) : null }
  }, [raw, width, height, baseline])
  const go = play ? 'show' : 'hide'
  return (
    <div ref={ref} className={className} style={{ height, width: '100%' }}>
      {shape && (
        <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true" style={{ overflow: 'visible' }}>
          <defs>
            <linearGradient id={`g${gid}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor={color} stopOpacity="0.32" /><stop offset="1" stopColor={color} stopOpacity="0" />
            </linearGradient>
            <filter id={`f${gid}`} x="-10%" y="-60%" width="120%" height="220%"><feGaussianBlur stdDeviation="3" /></filter>
          </defs>
          {shape.baseY != null && <line x1="0" x2={width} y1={shape.baseY} y2={shape.baseY} stroke="rgb(255 255 255 / 0.14)" strokeDasharray="2 4" />}
          {fill && <motion.path d={shape.area} fill={`url(#g${gid})`} initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ duration: 0.9, delay: delay + 0.5 }} />}
          <motion.path d={shape.line} fill="none" stroke={color} strokeWidth="5" opacity="0.45" filter={`url(#f${gid})`} strokeLinecap="round" strokeLinejoin="round"
            initial={still ? false : { pathLength: 0 }} animate={{ pathLength: play ? 1 : 0 }} transition={{ duration: 1.2, delay, ease: [0.3, 0.7, 0.2, 1] }} />
          <motion.path d={shape.line} fill="none" stroke={color} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"
            initial={still ? false : { pathLength: 0 }} animate={{ pathLength: play ? 1 : 0 }} transition={{ duration: 1.2, delay, ease: [0.3, 0.7, 0.2, 1] }} />
          {dot && (
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 1.1 }}>
              <circle cx={shape.last[0]} cy={shape.last[1]} r="3.4" fill="#fff" style={{ filter: `drop-shadow(0 0 6px ${color})` }} />
            </motion.g>
          )}
        </svg>
      )}
    </div>
  )
}
