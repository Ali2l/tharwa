import { memo, useId } from 'react'
import { motion } from 'motion/react'
import { area, curveMonotoneX, line } from 'd3-shape'
import { scaleLinear } from 'd3-scale'
import { extent } from 'd3-array'
import { Tile, AuroraSurface, BigNumber, Pill, LiveLine, CloseLabel, useDayTile } from '../../components'
import { useMeasure, useStill } from '../../hooks/ui.jsx'
import { gainSinceStart } from '../../data/derive.js'
import { accountBadge } from '../../data/strategies.js'
import { finiteNumber } from '../../utils/format.js'
import { localDay, money, pct, signedMoney, tone } from '../../utils/figures.js'
import { benchmarkFigure, todayFigure } from './model.js'

/** The hero: total value over moving light, with the since-launch horizon and three stats. Every figure is null-safe: a missing number reads "–", never 0.
    `series` is useValueSeries('total'): the daily history from ten closes, the intraday series (every market bar since launch) before. */
export const Hero = memo(function Hero({ overview, series, daily, intraday, paused }) {
  const badge = accountBadge(overview)
  const t = overview.total
  const asOf = new Date(overview.as_of)
  const gain = gainSinceStart(t.value, t.return_pct_since_start) // against the funded budget, never the first daily close
  const bench = benchmarkFigure({ total: t, daily }) // over the saved closes, the benchmark's own window; unknown until the second close
  const usual = todayFigure({ total: t, daily, intraday, asOf })
  const day = useDayTile('total') ?? usual
  const drawn = (series?.mode === 'daily' || series?.mode === 'intraday') && series.points?.length > 1
  return (
    <Tile eager order={0} label="Total value" spot="190 200 255" beam flush span={{ base: 12, xl: 8 }} className="ov-hero">
      <AuroraSurface paused={paused} />
      <div className="ov-hero-body">
        <div className="ov-hero-top">
          <div>
            <CloseLabel daily={daily} className="ov-hero-label" />
          </div>
          <Pill tone={badge.tone} dot title={badge.hint}>{badge.label}</Pill>
        </div>
        <div className="ov-hero-total"><BigNumber text={money(t.value)} size="hero" rounds={2} delay={0.35} stagger={0.07} duration={1.9} currency="raised" glow /></div>
        <LiveLine scope="total" />
        <div className="ov-hero-horizon">{drawn && <Horizon points={series.points} />}</div>
        <dl className="ov-hero-stats">
          <Stat label={day.label} value={day.value} sub={day.sub} tone={day.tone} />
          <Stat label={`Since start · ${t.started_at ? localDay(t.started_at) : '–'}`} value={pct(t.return_pct_since_start, 2)} sub={gain != null ? signedMoney(gain, 0) : ''} tone={tone(t.return_pct_since_start)} />
          <Stat label="Ahead or behind" value={bench.value} sub={bench.sub} tone={bench.tone} />
        </dl>
      </div>
    </Tile>
  )
})

function Stat({ label, value, sub, tone: tn }) {
  return (
    <div className="ov-hstat">
      <dt className="label ov-hstat-label">{label}</dt>
      <dd className="ov-hstat-value"><BigNumber text={value} size="lg" tone={tn === 'flat' ? undefined : tn} delay={0.9} stagger={0.04} duration={1.2} /></dd>
      <dd className="ov-hstat-sub mono">{sub}</dd>
    </div>
  )
}

/** The total as a glowing horizon line along the bottom of the hero (days, or market bars before ten closes; evenly spaced, so a
    closed market takes no room). A missing value breaks the line, as on the main chart. Intraday points have no benchmark: no dashed line. */
function Horizon({ points }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width, height }] = useMeasure()
  const vals = points.map((p) => finiteNumber(p.total))
  const bench = points.map((p) => finiteNumber(p.benchmark_value))
  const [lo, hi] = extent([...vals, ...bench].filter((v) => v != null))
  if (lo == null) return null
  const x = scaleLinear().domain([0, vals.length - 1]).range([0, width - 14])
  const y = scaleLinear().domain([lo, hi === lo ? lo + 1 : hi]).range([height - 4, 6])
  const P = (arr) => arr.map((v, i) => [x(i), v == null ? null : y(v)])
  const p = P(vals), b = P(bench)
  const ln = line().defined((q) => q[1] != null).x((q) => q[0]).y((q) => q[1]).curve(curveMonotoneX)
  const d = ln(p) ?? '', db = ln(b) ?? ''
  const a = area().defined((q) => q[1] != null).x((q) => q[0]).y0(height).y1((q) => q[1]).curve(curveMonotoneX)(p) ?? ''
  const end = width > 0 ? [...p].reverse().find((q) => q[1] != null) : null
  return (
    <div ref={ref} style={{ width: '100%', height: '100%' }}>
      {width > 0 && (
        <svg width={width} height={height} aria-hidden="true">
          <defs>
            <linearGradient id={`${uid}-area`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#fff" stopOpacity="0.16" /><stop offset="1" stopColor="#fff" stopOpacity="0" /></linearGradient>
            <filter id={`${uid}-glow`} x="-5%" y="-100%" width="110%" height="300%"><feGaussianBlur stdDeviation="4" /></filter>
            <linearGradient id={`${uid}-line`} x1="0" x2="1"><stop offset="0" stopColor="#a3b5ff" stopOpacity="0.2" /><stop offset="0.45" stopColor="#fff" stopOpacity="0.65" /><stop offset="1" stopColor="#fff" /></linearGradient>
          </defs>
          <motion.path d={a} fill={`url(#${uid}-area)`} initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.6, duration: 1.2 }} />
          <motion.path d={db} fill="none" stroke="rgb(255 255 255 / 0.3)" strokeDasharray="3 5" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.8, duration: 1 }} />
          <motion.path d={d} fill="none" stroke="#fff" strokeWidth="6" opacity="0.25" filter={`url(#${uid}-glow)`} initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.8, duration: 2.2, ease: [0.65, 0, 0.35, 1] }} />
          <motion.path d={d} fill="none" stroke={`url(#${uid}-line)`} strokeWidth="2" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.8, duration: 2.2, ease: [0.65, 0, 0.35, 1] }} />
          {end && (
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2.9 }}>
              <circle className="ov-hz-ping" cx={end[0]} cy={end[1]} r="10" fill="#fff" />
              <circle cx={end[0]} cy={end[1]} r="3.5" fill="#fff" style={{ filter: 'drop-shadow(0 0 6px #fff)' }} />
            </motion.g>
          )}
        </svg>
      )}
    </div>
  )
}
