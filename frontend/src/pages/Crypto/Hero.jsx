import { memo, useId } from 'react'
import { motion } from 'motion/react'
import { area, curveMonotoneX, line } from 'd3-shape'
import { scaleLinear } from 'd3-scale'
import { extent } from 'd3-array'
import { PAUSED_NOTE } from '../../data/strategies.js'
import { Tile, AuroraSurface, BigNumber, Pill, LiveLine, useDayTile } from '../../components'
import { useMeasure, useStill } from '../../hooks/ui.jsx'
import { gainSinceStart, minus, startValue } from '../../data/derive.js'
import { comparisonKnown, dayFigure } from '../../data/series.js'
import { finiteNumber } from '../../utils/format.js'
import { dayMonth, money, pct, pts, signedMoney, stamp, tone } from '../../utils/figures.js'
import { indexReturn, isLevel, readings } from './derive.js'

const NOT_YET = 'from next run'

/** Crypto hero: the strategy value over moving ember light, its since-start horizon, and four stats (the latest day, since start,
    against the coin basket, against Bitcoin). `line` is useValueSeries('crypto'): the daily history from ten days, the intraday
    series before. `points` are the daily rows (the basket and Bitcoin are read only there). `day` is dayMove('crypto').
    Every figure is null-safe: a missing number reads "–", never 0. A comparison with one reading (its 100 baseline) is not
    measured yet and says so, instead of a 0.00 made by construction. */
export const Hero = memo(function Hero({ sleeve, line: series, points, day, asOf, startedAt, cashOnly, badge, status, uiPaused }) {
  const s = sleeve ?? {}
  const first = (points ?? []).find((p) => finiteNumber(p.value) != null)
  const gain = gainSinceStart(s.value, s.return_pct) // against the funded budget, never the first daily close
  const btcKnown = comparisonKnown(points, 'btc_index')
  const basketKnown = comparisonKnown(points, 'benchmark_index')
  const btc = btcKnown ? indexReturn(points, 'btc_index') : null
  const vsBtc = minus(s.return_pct, btc)
  const vsBasket = basketKnown ? finiteNumber(s.relative_pts) : null
  const basket = basketKnown ? finiteNumber(s.benchmark_return_pct) : null
  const at = asOf ? new Date(asOf) : null
  // the shared rule: crypto days are UTC days (the daily run records one row per UTC day), so "today" is the as-of moment's UTC
  // date; on day one the launch day's move would repeat Since start, so the money Crypto started with is shown instead
  const usual = dayFigure({ move: day, asOf: at, zone: 'UTC', start: startValue(s.value, s.return_pct), startedAt })
  const tile = useDayTile('crypto')
  const firstFig = tile ?? usual
  const since = first?.date ?? startedAt
  const drawn = series?.mode === 'daily' || series?.mode === 'intraday' ? series.points : null
  const level = series?.mode === 'intraday' && isLevel(drawn)
  return (
    <Tile eager order={0} label="Crypto value" strategy="crypto" beam beamColors={['var(--crypto-rgb)', 'var(--white-rgb)', 'var(--crypto-rgb)']} flush span={{ base: 12, xl: 8 }} className="crypto-hero">
      <AuroraSurface strategy="crypto" paused={uiPaused || status !== 'active'} />
      <div className="crypto-hero-body">
        <div className="crypto-hero-top">
          <div>
            <div className="label crypto-hero-label">Crypto value</div>
            <div className="crypto-hero-asof mono">{at ? stamp(at, { zone: true }) : '–'}</div>
          </div>
          <div className="crypto-hero-pills">
            {status === 'paused' && <Pill tone="warn" dot>{PAUSED_NOTE.crypto}</Pill>}
            {badge && <Pill tone={badge.tone} dot title={badge.hint}>{badge.label}</Pill>}
          </div>
        </div>
        <div className="crypto-hero-total"><BigNumber text={money(s.value)} size="hero" rounds={2} delay={0.35} stagger={0.07} duration={1.9} currency="raised" glow /></div>
        <LiveLine scope="crypto" />
        <div className="crypto-hero-horizon">
          {level ? <Level tag={cashOnly ? 'All cash' : null} /> : drawn?.length > 1 && <Horizon points={drawn} />}
        </div>
        <dl className="crypto-hero-stats">
          <Stat label={firstFig.label} value={firstFig.value} sub={firstFig.sub} tn={firstFig.tone} />
          <Stat label={`Since start${since ? ` · ${dayMonth(since)}` : ''}`} value={pct(s.return_pct, 2)} sub={gain != null ? signedMoney(gain, 0) : ''} tn={tone(s.return_pct)} />
          <Stat label="Against coin basket" value={pts(vsBasket, 2)} sub={!basketKnown && readings(points, 'benchmark_index') === 1 ? `basket ${NOT_YET}` : `${vsBasket == null ? '' : vsBasket < 0 ? 'behind · ' : 'ahead · '}basket ${pct(basket, 2)}`} tn={tone(vsBasket)} />
          <Stat label="Against Bitcoin" value={pts(vsBtc, 2)} sub={!btcKnown && readings(points, 'btc_index') === 1 ? `Bitcoin ${NOT_YET}` : `${vsBtc == null ? '' : vsBtc < 0 ? 'behind · ' : 'ahead · '}Bitcoin ${pct(btc, 2)}`} tn={tone(vsBtc)} />
        </dl>
      </div>
    </Tile>
  )
})

function Stat({ label, value, sub, tn }) {
  return (
    <div className="crypto-hstat">
      <dt className="label crypto-hstat-label">{label}</dt>
      <dd className="crypto-hstat-value"><BigNumber text={value} size="lg" tone={tn === 'flat' ? undefined : tn} delay={0.9} stagger={0.04} duration={1.2} /></dd>
      <dd className="crypto-hstat-sub mono">{sub}</dd>
    </div>
  )
}

const DRAW = { delay: 0.8, duration: 2.2, ease: [0.65, 0, 0.35, 1] }

/** The strategy value as a glowing ember horizon; the coin basket (scaled to the same start) dashed behind it. A missing day breaks both lines. */
function Horizon({ points }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width, height }] = useMeasure()
  const vals = points.map((p) => finiteNumber(p.value))
  const b0 = finiteNumber(points[0]?.benchmark_index), v0 = finiteNumber(points[0]?.value)
  const bench = points.map((p) => { const b = finiteNumber(p.benchmark_index); return b == null || b0 == null || v0 == null || b0 <= 0 ? null : (v0 * b) / b0 })
  const [lo, hi] = extent([...vals, ...bench].filter((v) => v != null))
  if (lo == null || !width || !height) return <div ref={ref} style={{ width: '100%', height: '100%' }} />
  const x = scaleLinear().domain([0, vals.length - 1]).range([0, width - 14])
  const y = scaleLinear().domain([lo, hi === lo ? lo + 1 : hi]).range([height - 4, 6])
  const P = (arr) => arr.map((v, i) => [x(i), v == null ? null : y(v)])
  const p = P(vals), b = P(bench)
  const ln = line().defined((q) => q[1] != null).x((q) => q[0]).y((q) => q[1]).curve(curveMonotoneX)
  const d = ln(p) ?? '', db = ln(b) ?? ''
  const a = area().defined((q) => q[1] != null).x((q) => q[0]).y0(height).y1((q) => q[1]).curve(curveMonotoneX)(p) ?? ''
  const end = [...p].reverse().find((q) => q[1] != null)
  return (
    <div ref={ref} style={{ width: '100%', height: '100%' }}>
      <svg width={width} height={height} aria-hidden="true">
        <defs>
          <linearGradient id={`${uid}-area`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="var(--crypto-ink)" stopOpacity="0.2" /><stop offset="1" stopColor="var(--crypto-ink)" stopOpacity="0" /></linearGradient>
          <filter id={`${uid}-glow`} x="-5%" y="-100%" width="110%" height="300%"><feGaussianBlur stdDeviation="4" /></filter>
          <linearGradient id={`${uid}-line`} x1="0" x2="1"><stop offset="0" stopColor="var(--crypto)" stopOpacity="0.25" /><stop offset="0.5" stopColor="var(--crypto-ink)" stopOpacity="0.8" /><stop offset="1" stopColor="var(--ink)" /></linearGradient>
        </defs>
        <motion.path d={a} fill={`url(#${uid}-area)`} initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.6, duration: 1.2 }} />
        <motion.path d={db} fill="none" stroke="rgb(var(--white-rgb) / 0.32)" strokeDasharray="3 5" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.8, duration: 1 }} />
        <motion.path d={d} fill="none" stroke="var(--crypto)" strokeWidth="7" opacity="0.4" filter={`url(#${uid}-glow)`} initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={DRAW} />
        <motion.path d={d} fill="none" stroke={`url(#${uid}-line)`} strokeWidth="2" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={DRAW} />
        {end && (
          <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2.9 }}>
            <circle className="crypto-hz-ping" cx={end[0]} cy={end[1]} r="10" fill="var(--crypto-ink)" />
            <circle cx={end[0]} cy={end[1]} r="3.5" fill="var(--ink)" style={{ filter: 'drop-shadow(0 0 6px var(--crypto))' }} />
          </motion.g>
        )}
      </svg>
    </div>
  )
}

/** A value that has not moved since start (all cash): one level ember line across the horizon, drawn like the moving one,
    with its end point and, when the strategy holds nothing, an "All cash" tag on the line. The real series drawn as art. */
function Level({ tag }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width, height }] = useMeasure()
  const ok = width > 0 && height > 0
  const y = Math.round(height * 0.52)
  const x1 = width - 14
  const d = `M 0 ${y} L ${x1} ${y}`
  return (
    <div ref={ref} className="crypto-level">
      {ok && (
        <svg width={width} height={height} aria-hidden="true">
          {/* a level path has a zero-height box: the line gradient and the glow filter are laid out in user space, not on the path's box */}
          <defs>
            <linearGradient id={`${uid}-area`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="var(--crypto-ink)" stopOpacity="0.14" /><stop offset="1" stopColor="var(--crypto-ink)" stopOpacity="0" /></linearGradient>
            <filter id={`${uid}-glow`} filterUnits="userSpaceOnUse" x="-20" y={y - 24} width={width + 40} height="48"><feGaussianBlur stdDeviation="4" /></filter>
            <linearGradient id={`${uid}-line`} gradientUnits="userSpaceOnUse" x1="0" x2={x1} y1={y} y2={y}><stop offset="0" stopColor="var(--crypto)" stopOpacity="0.25" /><stop offset="0.5" stopColor="var(--crypto-ink)" stopOpacity="0.8" /><stop offset="1" stopColor="var(--ink)" /></linearGradient>
          </defs>
          <motion.rect x="0" y={y} width={x1} height={height - y} fill={`url(#${uid}-area)`} initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.6, duration: 1.2 }} />
          <motion.path d={d} fill="none" stroke="var(--crypto)" strokeWidth="7" opacity="0.4" filter={`url(#${uid}-glow)`} initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={DRAW} />
          <motion.path d={d} fill="none" stroke={`url(#${uid}-line)`} strokeWidth="2" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={DRAW} />
          <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2.9 }}>
            <circle className="crypto-hz-ping" cx={x1} cy={y} r="10" fill="var(--crypto-ink)" />
            <circle cx={x1} cy={y} r="3.5" fill="var(--ink)" style={{ filter: 'drop-shadow(0 0 6px var(--crypto))' }} />
          </motion.g>
        </svg>
      )}
      {ok && tag && (
        <motion.span className="crypto-level-tag" style={{ top: y }} initial={still ? false : { opacity: 0, x: -8 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 2.7, duration: 0.6 }}>
          <Pill tone="crypto">{tag}</Pill>
        </motion.span>
      )}
    </div>
  )
}
