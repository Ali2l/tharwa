import { Fragment, memo, useId, useMemo, useState } from 'react'
import { comparedWith } from '../../data/glossary.js'
import { motion } from 'motion/react'
import { scaleLinear } from 'd3-scale'
import { useMeasure, useStill } from '../../hooks/ui.jsx'
import { STRATEGY_LABEL, STRATEGY_VARS } from '../../design/tokens.js'
import { pct, pts } from '../../utils/figures.js'
import { STRATS } from './derive.js'

const EASE = [0.16, 1, 0.3, 1]
const GUTTER = 52 // value labels on the right, as on the Overview chart
const LOWER_FRAC = 0.24
/** The value label sits past the bar's end, and past the benchmark tick too when that tick lies just beyond the end. */
const labelY = (v, y1, yb) => {
  const near = yb != null && (v < 0 ? yb > y1 - 2 && yb - y1 < 18 : yb < y1 + 2 && y1 - yb < 18)
  return v < 0 ? (near ? Math.max(y1, yb) : y1) + 14 : (near ? Math.min(y1, yb) : y1) - 7
}
const dropText = (d) => (d == null ? '–' : d < 0.005 ? 'None' : pct(-d, 2))

/** A bar whose far end (away from zero) is rounded and whose base sits square on the zero line. */
function barPath(x, w, y0, y1, r = 4) {
  const up = y1 < y0
  const h = Math.abs(y1 - y0)
  const rr = Math.min(r, h, w / 2)
  if (h < 0.5) return `M${x},${y0}h${w}`
  return up
    ? `M${x},${y0}V${y1 + rr}Q${x},${y1} ${x + rr},${y1}H${x + w - rr}Q${x + w},${y1} ${x + w},${y1 + rr}V${y0}Z`
    : `M${x},${y0}V${y1 - rr}Q${x},${y1} ${x + rr},${y1}H${x + w - rr}Q${x + w},${y1} ${x + w},${y1 - rr}V${y0}Z`
}

/**
 * Monthly results as a grouped bar chart: per month, one glowing bar per strategy (its return) with its benchmark as a dashed
 * tick across the bar's slot; a lower pane hangs the month's worst drop under each bar (two panes, one scale each, never a
 * second axis on the same pane). The chosen month is lit; click or Enter on a month chooses it. Hover reads one bar.
 */
export const MonthlyChart = memo(function MonthlyChart({ months, selected, onSelect, play, height = 340 }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width }] = useMeasure()
  const [hover, setHover] = useState(null) // { m, s, x, y }
  const [focus, setFocus] = useState(null)

  const cap = Math.max(2, Math.floor(Math.max(0, width - GUTTER) / 86))
  const selIdx = Math.max(0, months.findIndex((m) => m.key === selected))
  const start = months.length <= cap ? 0 : Math.max(0, Math.min(selIdx - Math.floor(cap / 2), months.length - cap))
  const shown = months.slice(start, start + cap)

  const geo = useMemo(() => {
    if (!width) return null
    // one scale over every month, so moving the window never rescales the bars
    const vals = months.flatMap((m) => STRATS.flatMap((s) => [m.rows[s]?.ret, m.rows[s]?.bench])).filter((v) => v != null)
    const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals)
    const lowerH = Math.round(height * LOWER_FRAC)
    const topPad = 18, sep = 40, xLab = 24
    const upperBottom = height - lowerH - sep - xLab
    const y = scaleLinear().domain([lo, hi === lo ? lo + 1 : hi]).nice(4).range([upperBottom, topPad])
    const drops = months.flatMap((m) => STRATS.map((s) => m.rows[s]?.drop)).filter((v) => v != null)
    const dMax = Math.max(1, Math.ceil(Math.max(0, ...drops) / 2) * 2)
    const lowerTop = upperBottom + sep
    const yd = scaleLinear().domain([0, dMax]).range([lowerTop, lowerTop + lowerH])
    const plotW = width - GUTTER
    const groupW = plotW / Math.max(1, shown.length)
    const barW = Math.max(6, Math.min(34, (groupW * 0.7 - 8) / 3))
    const innerW = barW * 3 + 8
    return { y, yd, lowerTop, lowerH, upperBottom, plotW, groupW, barW, innerW, xLabY: height - 6 }
  }, [width, height, months, shown.length])

  const tip = hover && (() => {
    const m = shown.find((x) => x.key === hover.m)
    const r = m?.rows[hover.s]
    return m ? { m, s: hover.s, r, x: hover.x, y: hover.y } : null
  })()

  return (
    <div ref={ref} className="rp-mchart" style={{ height }} onPointerLeave={() => setHover(null)}>
      {geo && (
        <svg width={width} height={height} role="group" aria-label="Monthly return of each strategy against what it is compared with, with the worst drop of each month">
          <defs>
            {STRATS.map((s) => (
              <g key={s} style={STRATEGY_VARS[s]}>
                <linearGradient id={`${uid}-${s}-up`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" className="rp-stop" /><stop offset="1" className="rp-stop rp-stop--base" /></linearGradient>
                <linearGradient id={`${uid}-${s}-dn`} x1="0" y1="1" x2="0" y2="0"><stop offset="0" className="rp-stop" /><stop offset="1" className="rp-stop rp-stop--base" /></linearGradient>
              </g>
            ))}
          </defs>
          {/* grid and value labels (upper pane) */}
          {geo.y.ticks(4).map((t) => (
            <g key={`t${t}`}>
              <line x1="0" x2={geo.plotW} y1={geo.y(t)} y2={geo.y(t)} className={t === 0 ? 'rp-zero' : 'rp-grid'} />
              <text x={width - 6} y={geo.y(t) + 4} textAnchor="end" className="rp-tick">{t === 0 ? '0%' : pct(t, Math.abs(t) < 1 ? 1 : 0)}</text>
            </g>
          ))}
          {/* lower pane: worst drop */}
          <line x1="0" x2={width} y1={geo.lowerTop - 26} y2={geo.lowerTop - 26} className="rp-sep" />
          <text x="2" y={geo.lowerTop - 10} className="rp-pane-label">WORST DROP  %</text>
          <line x1="0" x2={geo.plotW} y1={geo.lowerTop} y2={geo.lowerTop} className="rp-grid" />
          <text x={width - 6} y={geo.lowerTop + 4} textAnchor="end" className="rp-tick">0%</text>
          <text x={width - 6} y={geo.yd(geo.yd.domain()[1])} textAnchor="end" className="rp-tick">{pct(-geo.yd.domain()[1], 0)}</text>

          {shown.map((m, gi) => {
            const gx = gi * geo.groupW
            const x0 = gx + (geo.groupW - geo.innerW) / 2
            const on = m.key === selected
            const label = `${m.long}: ${STRATS.map((s) => `${STRATEGY_LABEL[s]} ${pct(m.rows[s]?.ret, 2)}, compared with ${comparedWith(s)} ${pct(m.rows[s]?.bench, 2)}`).join('; ')}`
            return (
              <g key={m.key} className={`rp-mgroup ${on ? 'is-on' : ''} ${focus === m.key ? 'is-focus' : ''}`} role="button" tabIndex={0} aria-pressed={on} aria-label={label}
                onClick={() => onSelect(m.key)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(m.key) } }}
                onFocus={() => setFocus(m.key)} onBlur={() => setFocus(null)}>
                <rect className="rp-mband" x={gx + 4} y={4} width={geo.groupW - 8} height={height - 8} rx="12" />
                {STRATS.map((s, si) => {
                  const r = m.rows[s]
                  const bx = x0 + si * (geo.barW + 4)
                  const v = r?.ret
                  const delay = 0.2 + (gi * 3 + si) * 0.06
                  const y0 = geo.y(0)
                  const y1 = v == null ? y0 : geo.y(v)
                  const dimmed = hover && (hover.m !== m.key || hover.s !== s)
                  return (
                    <Fragment key={s}>
                    <g style={STRATEGY_VARS[s]} className={`rp-mbarg ${dimmed ? 'is-dim' : ''}`}
                      onPointerEnter={() => setHover({ m: m.key, s, x: bx + geo.barW / 2, y: Math.min(y0, y1) })}>
                      <rect x={bx - 2} y={0} width={geo.barW + 4} height={height - 24} fill="transparent" />
                      {v == null ? null : (
                        <motion.path d={barPath(bx, geo.barW, y0, y1)} className="rp-mbar-rect" fill={`url(#${uid}-${s}-${v < 0 ? 'dn' : 'up'})`}
                          style={{ originY: v < 0 ? 0 : 1, transformBox: 'fill-box' }}
                          initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay, duration: 0.8, ease: EASE }} />
                      )}
                      {r?.bench != null && (
                        <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 0.55, duration: 0.4 }}>
                          <line x1={bx - 4} x2={bx + geo.barW + 4} y1={geo.y(r.bench)} y2={geo.y(r.bench)} className="rp-bench-under" />
                          <line x1={bx - 4} x2={bx + geo.barW + 4} y1={geo.y(r.bench)} y2={geo.y(r.bench)} className="rp-bench" />
                        </motion.g>
                      )}
                      {on && v != null && (
                        <motion.text x={bx + geo.barW / 2} y={labelY(v, y1, r.bench == null ? null : geo.y(r.bench))} textAnchor="middle" className="rp-mval"
                          initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: delay + 0.5 }}>{pct(v, 1)}</motion.text>
                      )}
                      {/* worst drop, hanging under the bar */}
                      {r?.drop == null ? null : (
                        <motion.path d={barPath(bx, geo.barW, geo.lowerTop, Math.max(geo.lowerTop + 2, geo.yd(r.drop)), 3)} className="rp-drop-rect"
                          style={{ originY: 0, transformBox: 'fill-box' }}
                          initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay: delay + 0.3, duration: 0.7, ease: EASE }} />
                      )}
                    </g>
                    {/* an unknown value is the one mark that must stay readable: drawn outside the dimmed group, in the stronger ink */}
                    {v == null && <text x={bx + geo.barW / 2} y={y0 - 5} textAnchor="middle" className="rp-tick-nil">{'–'}</text>}
                    {r?.drop == null && <text x={bx + geo.barW / 2} y={geo.lowerTop + 13} textAnchor="middle" className="rp-tick-nil">{'–'}</text>}
                    </Fragment>
                  )
                })}
                <text x={gx + geo.groupW / 2} y={geo.xLabY} textAnchor="middle" className="rp-mlabel">{m.short}</text>
              </g>
            )
          })}
        </svg>
      )}
      {tip && (
        <div className="rp-mtip" style={{ ...STRATEGY_VARS[tip.s], left: Math.max(84, Math.min(tip.x, width - 84)), top: Math.max(8, tip.y - 12) }} role="status">
          <div className="rp-mtip-head"><i aria-hidden="true" /><b>{STRATEGY_LABEL[tip.s]}</b><span>{tip.m.long}</span></div>
          <dl>
            <dt>Return</dt><dd className={tip.r?.ret == null ? '' : tip.r.ret < 0 ? 'down' : 'up'}>{pct(tip.r?.ret, 2)}</dd>
            <dt>Compared with {comparedWith(tip.s)}</dt><dd>{pct(tip.r?.bench, 2)}</dd>
            <dt>Ahead or behind</dt><dd className={tip.r?.rel == null ? '' : tip.r.rel < 0 ? 'down' : 'up'}>{pts(tip.r?.rel, 2)}</dd>
            <dt title="The biggest fall from a high point during the month">Worst drop</dt><dd className={tip.r?.drop >= 0.005 ? 'down' : ''}>{dropText(tip.r?.drop)}</dd>
          </dl>
        </div>
      )}
    </div>
  )
})
export { dropText }
