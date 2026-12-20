import { motion } from 'motion/react'
import { area as d3area, curveMonotoneX, line as d3line } from 'd3-shape'
import { scaleLinear } from 'd3-scale'
import { useId, useState } from 'react'
import { useMeasure, useStill } from '../hooks/ui.jsx'
import { num, pointLabel } from '../utils/figures.js'
import { EmptyState } from './Controls.jsx'
import './AreaChart.css'

/**
 * AreaChart: a compact SVG chart for secondary views. Gradient fill, glow, draw-in, hover crosshair + readout.
 * Props: data [{ date, <key>: number|null }] or time-stamped [{ time (UTC seconds), at, date, <key> }] (the intraday series: the end labels
 * and the readout then read '25 Nov · 18:05' in the viewer's local time); series [{ key, label, color (CSS colour), fill?, dashed? }];
 * height; format(n) for the readout; play (start the draw). Missing values are gaps, never filled. Points are evenly spaced (a closed market takes no room).
 */
export function AreaChart({ data = [], series, height = 200, format = (n) => num(n, 2), play = true }) {
  const still = useStill()
  const gid = useId().replace(/:/g, '')
  const [ref, { width }] = useMeasure()
  const [hi, setHi] = useState(null)
  if (!data.length) return <EmptyState compact title="No data yet" />
  const padL = 6, padR = 6, padT = 10, padB = 20
  const vals = series.flatMap((s) => data.map((d) => d[s.key])).filter((v) => v != null)
  const lo = vals.length ? Math.min(...vals) : 0, hiV = vals.length ? Math.max(...vals) : 1
  const x = scaleLinear().domain([0, Math.max(1, data.length - 1)]).range([padL, width - padR])
  const y = scaleLinear().domain([lo, hiV]).nice().range([height - padB, padT])
  // a narrow range (an intraday day moves a percent or two) needs decimals, or two ticks would print the same number
  const ticks = y.ticks(4)
  const tickDigits = ticks.length > 1 ? Math.max(0, Math.min(2, -Math.floor(Math.log10(Math.abs(ticks[1] - ticks[0]) || 1)))) : 0
  const mk = (key) => d3line().defined((_, i) => data[i][key] != null).x((_, i) => x(i)).y((_, i) => y(data[i][key])).curve(curveMonotoneX)(data) ?? ''
  const mkArea = (key) => d3area().defined((_, i) => data[i][key] != null).x((_, i) => x(i)).y0(height - padB).y1((_, i) => y(data[i][key])).curve(curveMonotoneX)(data) ?? ''
  const move = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    const i = Math.round(((e.clientX - r.left - padL) / Math.max(1, width - padL - padR)) * (data.length - 1))
    setHi(Math.max(0, Math.min(data.length - 1, i)))
  }
  const row = hi != null ? data[hi] : null
  return (
    <div ref={ref} className="areachart" style={{ height }}>
      {width > 0 && (
        <svg width={width} height={height} onPointerMove={move} onPointerLeave={() => setHi(null)}>
          <defs>
            {series.filter((s) => s.fill).map((s) => <linearGradient key={s.key} id={`${gid}-${s.key}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor={s.color} stopOpacity="0.32" /><stop offset="1" stopColor={s.color} stopOpacity="0" /></linearGradient>)}
            <filter id={`${gid}-glow`} x="-5%" y="-50%" width="110%" height="200%"><feGaussianBlur stdDeviation="4" /></filter>
          </defs>
          {ticks.map((t) => <g key={t}><line x1={padL} x2={width - padR} y1={y(t)} y2={y(t)} stroke="rgb(255 255 255 / 0.05)" strokeDasharray="1 4" /><text x={width - padR} y={y(t) - 4} textAnchor="end" className="ac-tick">{num(t, tickDigits)}</text></g>)}
          {series.map((s) => (
            <g key={s.key}>
              {s.fill && <motion.path d={mkArea(s.key)} fill={`url(#${gid}-${s.key})`} initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 0.6, duration: 1 }} />}
              {!s.dashed && <motion.path d={mk(s.key)} fill="none" stroke={s.color} strokeWidth="5" opacity="0.4" filter={`url(#${gid}-glow)`} initial={still ? false : { pathLength: 0 }} animate={{ pathLength: play ? 1 : 0 }} transition={{ duration: 1.5, ease: [0.65, 0, 0.35, 1] }} />}
              <motion.path d={mk(s.key)} fill="none" stroke={s.color} strokeWidth={s.dashed ? 1.2 : 2} strokeDasharray={s.dashed ? '3 5' : undefined} strokeLinecap="round" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: play ? 1 : 0 }} transition={{ duration: 1.5, ease: [0.65, 0, 0.35, 1] }} />
            </g>
          ))}
          <text x={padL} y={height - 4} className="ac-tick">{pointLabel(data[0])}</text>
          <text x={width - padR} y={height - 4} textAnchor="end" className="ac-tick">{pointLabel(data.at(-1))}</text>
          {row && (
            <g pointerEvents="none">
              <line x1={x(hi)} x2={x(hi)} y1={padT} y2={height - padB} stroke="rgb(201 211 255 / 0.6)" />
              {series.map((s) => row[s.key] != null && <circle key={s.key} cx={x(hi)} cy={y(row[s.key])} r="4" fill={s.color} stroke="#fff" strokeWidth="1.5" />)}
            </g>
          )}
        </svg>
      )}
      {row && (
        <div className="ac-tip mono" style={{ left: Math.min(Math.max(x(hi) + 12, 4), width - 150) }}>
          <b>{pointLabel(row)}</b>
          {series.map((s) => <span key={s.key}><i style={{ background: s.color }} />{s.label} {row[s.key] == null ? 'no data' : format(row[s.key])}</span>)}
        </div>
      )}
    </div>
  )
}
