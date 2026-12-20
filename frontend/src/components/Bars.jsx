import { useId, useState } from 'react'
import { motion } from 'motion/react'
import { scaleLinear } from 'd3-scale'
import { useMeasure, useStill } from '../hooks/ui.jsx'
import { STRATEGY_VARS } from '../design/tokens.js'
import { num } from '../utils/figures.js'
import { finiteNumber } from '../utils/format.js'
import { EmptyState } from './Controls.jsx'
import './Blocks.css'

/** RankBar: one horizontal bar. value 0..max (default 100). strategy colours it (else accent); tone 'up'|'down' for direction. Grows in when `play`. */
export function RankBar({ value, max = 100, strategy, tone, play = true, label }) {
  const still = useStill()
  const v = finiteNumber(value)
  const w = v == null ? 0 : Math.max(0, Math.min(1, v / max)) * 100
  return (
    <span className={`rbar ${tone ? `rbar--${tone}` : ''}`} style={strategy ? STRATEGY_VARS[strategy] : undefined} role="img" aria-label={label ?? (v == null ? 'no data' : String(v))}>
      <motion.i initial={still ? false : { width: 0 }} animate={{ width: play ? `${w}%` : 0 }} transition={{ duration: 0.9, ease: [0.16, 1, 0.3, 1] }} />
    </span>
  )
}

/**
 * BarList: a ranked list of bars with mono figures (stock ranking by weight, return on equity, momentum).
 * Props: rows [{ key, label, value, display?, strategy?, tone?, badge? }]; max (default: the largest value); play.
 * A row with a null value shows "–" and an empty bar.
 */
export function BarList({ rows, max, play = true, strategy, className = '' }) {
  if (!rows?.length) return <EmptyState compact title="Nothing to rank yet" />
  const top = max ?? Math.max(...rows.map((r) => finiteNumber(r.value) ?? 0), 1e-9)
  return (
    <ol className={`blist ${className}`}>
      {rows.map((r, i) => (
        <li key={r.key ?? i} className="blist-row">
          <span className="blist-label">{r.label}{r.badge}</span>
          <RankBar value={r.value} max={top} strategy={r.strategy ?? strategy} tone={r.tone} play={play} label={`${r.label} ${r.display ?? num(r.value, 1)}`} />
          <span className={`blist-val mono ${r.tone ?? ''}`}>{r.display ?? num(r.value, 1)}</span>
        </li>
      ))}
    </ol>
  )
}

/**
 * Meter: a gauge. `bar` (default) is a track with an optional limit marker (e.g. drop from peak against the pause limit);
 * `arc` is a half-circle gauge with the value in the centre (e.g. VIX).
 * Props: value, max, limit (marker position), warnAt (turns amber), calm (the safe state is neutral white, not the up colour: use for a drop that must not read as a gain), label, display (text for the value), variant 'bar'|'arc', size (arc, px), strategy.
 */
export function Meter({ value, max = 100, limit, warnAt, label, display, variant = 'bar', size = 150, strategy, play = true, calm = false }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const v = finiteNumber(value)
  const frac = v == null ? 0 : Math.max(0, Math.min(1, v / max))
  const tone = v == null ? 'none' : limit != null && v >= limit ? 'down' : warnAt != null && v >= warnAt ? 'warn' : 'ok'
  const text = display ?? (v == null ? '–' : num(v, 1))
  if (variant === 'arc') {
    const r = size / 2 - 10, c = size / 2, len = Math.PI * r
    const arc = `M ${c - r} ${c} A ${r} ${r} 0 0 1 ${c + r} ${c}`
    return (
      <div className={`meter meter--arc meter--${tone}`} style={{ width: size, ...(strategy ? STRATEGY_VARS[strategy] : null) }} role="meter" aria-valuemin={0} aria-valuemax={max} aria-valuenow={v ?? undefined} aria-label={label}>
        <svg width={size} height={size / 2 + 12} viewBox={`0 0 ${size} ${size / 2 + 12}`} aria-hidden="true" style={{ overflow: 'visible' }}>
          <defs><filter id={`${uid}-g`} x="-20%" y="-40%" width="140%" height="180%"><feGaussianBlur stdDeviation="4" /></filter></defs>
          <path d={arc} fill="none" stroke="rgb(255 255 255 / 0.08)" strokeWidth="10" strokeLinecap="round" />
          <motion.path d={arc} fill="none" className="meter-arc" strokeWidth="10" strokeLinecap="round" strokeDasharray={len} opacity="0.5" filter={`url(#${uid}-g)`} initial={still ? false : { strokeDashoffset: len }} animate={{ strokeDashoffset: len * (1 - (play ? frac : 0)) }} transition={{ duration: 1.2, ease: [0.16, 1, 0.3, 1] }} />
          <motion.path d={arc} fill="none" className="meter-arc" strokeWidth="10" strokeLinecap="round" strokeDasharray={len} initial={still ? false : { strokeDashoffset: len }} animate={{ strokeDashoffset: len * (1 - (play ? frac : 0)) }} transition={{ duration: 1.2, ease: [0.16, 1, 0.3, 1] }} />
          {limit != null && (() => { const a = Math.PI * (1 - Math.min(1, limit / max)); return <line x1={c + (r - 9) * Math.cos(a)} y1={c - (r - 9) * Math.sin(a)} x2={c + (r + 9) * Math.cos(a)} y2={c - (r + 9) * Math.sin(a)} stroke="var(--ink)" strokeWidth="2" strokeLinecap="round" /> })()}
        </svg>
        <div className="meter-centre"><span className="display meter-num">{text}</span>{label && <span className="label">{label}</span>}</div>
      </div>
    )
  }
  return (
    <div className={`meter meter--bar meter--${tone} ${calm ? 'meter--calm' : ''}`} role="meter" aria-valuemin={0} aria-valuemax={max} aria-valuenow={v ?? undefined} aria-label={label}>
      <div className="meter-head">{label && <span className="meter-label">{label}</span>}<span className="meter-text mono">{text}</span></div>
      <div className="meter-track">
        <motion.i className="meter-fill" initial={still ? false : { width: 0 }} animate={{ width: `${(play ? frac : 0) * 100}%` }} transition={{ duration: 1, ease: [0.16, 1, 0.3, 1] }} />
        {limit != null && <span className="meter-limit" style={{ left: `${Math.min(1, limit / max) * 100}%` }} title={`Limit ${num(limit, 1)}`} />}
      </div>
    </div>
  )
}

/**
 * BarChart: vertical bars over time or categories (monthly results). Signed values colour up/down; hover or focus reads one bar.
 * Props: data [{ label, value }], height, format(n), play, colorBy 'sign'|'accent', showValues (print every value, not only the hovered one), baseline (default 0). Missing values leave a gap.
 */
export function BarChart({ data = [], height = 180, format = (n) => num(n, 2), play = true, colorBy = 'sign', showValues = false }) {
  const still = useStill()
  const [ref, { width }] = useMeasure()
  const [hi, setHi] = useState(null)
  const vals = data.map((d) => finiteNumber(d.value)).filter((v) => v != null)
  if (!data.length || !vals.length) return <EmptyState compact title="No results yet" />
  const padT = 14, padB = 22, lo = Math.min(0, ...vals), hiV = Math.max(0, ...vals)
  const y = scaleLinear().domain([lo, hiV === lo ? lo + 1 : hiV]).range([height - padB, padT])
  const slot = width / data.length, bw = Math.min(40, slot * 0.62)
  const zero = y(0)
  return (
    <div ref={ref} className="barchart" style={{ height }}>
      {width > 0 && (
        <svg width={width} height={height} role="img" aria-label="Bar chart">
          <line x1="0" x2={width} y1={zero} y2={zero} stroke="rgb(255 255 255 / 0.18)" />
          {data.map((d, i) => {
            const v = finiteNumber(d.value)
            const x = slot * i + (slot - bw) / 2
            const top = v == null ? zero : Math.min(y(v), zero), h = v == null ? 0 : Math.max(1.5, Math.abs(y(v) - zero))
            const c = colorBy === 'sign' ? (v != null && v < 0 ? 'var(--down)' : 'var(--up)') : 'var(--accent)'
            return (
              <g key={d.label + i} tabIndex={0} className={`bc-bar ${hi === i ? 'is-on' : ''}`} onPointerEnter={() => setHi(i)} onPointerLeave={() => setHi(null)} onFocus={() => setHi(i)} onBlur={() => setHi(null)} aria-label={`${d.label}: ${v == null ? 'no data' : format(v)}`}>
                <rect x={slot * i} y={0} width={slot} height={height} fill="transparent" />
                {v != null && <motion.rect x={x} width={bw} rx="5" fill={c} style={{ originY: v < 0 ? 0 : 1, transformBox: 'fill-box', filter: `drop-shadow(0 0 8px ${c})` }} y={top} height={h}
                  initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay: 0.1 + i * 0.05, duration: 0.7, ease: [0.16, 1, 0.3, 1] }} />}
                <text x={slot * i + slot / 2} y={height - 6} textAnchor="middle" className="bc-tick">{d.label}</text>
                {(showValues || hi === i) && v != null && <text x={slot * i + slot / 2} y={v < 0 ? top + h + 13 : top - 6} textAnchor="middle" className="bc-val">{format(v)}</text>}
              </g>
            )
          })}
        </svg>
      )}
    </div>
  )
}
