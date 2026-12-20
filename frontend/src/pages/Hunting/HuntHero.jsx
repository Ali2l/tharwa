import { memo, useId } from 'react'
import { motion } from 'motion/react'
import { area, curveMonotoneX, line } from 'd3-shape'
import { scaleLinear } from 'd3-scale'
import { extent } from 'd3-array'
import { Tile, BigNumber, Pill, LiveLine, CloseDay, useDayTile } from '../../components'
import { useMeasure, useStill } from '../../hooks/ui.jsx'
import { gainSinceStart, startValue } from '../../data/derive.js'
import { dayFigure } from '../../data/series.js'
import { PAUSED_NOTE, limitLabel } from '../../data/strategies.js'
import { finiteNumber } from '../../utils/format.js'
import { dayMonth, localDay, money, pct, pts, signedMoney, tone } from '../../utils/figures.js'
import { ET, GROUPS, horizonSeries } from './derive.js'

/** The Hunting hero: strategy value over fuchsia light, the value-vs-benchmark horizon, idea counts and four stats.
    `line` is useValueSeries('hunt') (the daily history from ten days, every market bar since launch before that; the intraday
    points carry no benchmark, so no dashed line is drawn from them). `day` is dayMove('hunt'): close against close, or the
    launch day's first close against the starting money ('First day'). Daily closes are New York market dates. */
export const HuntHero = memo(function HuntHero({ sleeve, line, day, daily, counts, asOf, dim, pausedLabel, dropLimit, startedAt, onJump }) {
  const drawn = (line?.mode === 'daily' || line?.mode === 'intraday') && line.points?.length > 1 ? line.points : null
  const series = drawn ? horizonSeries(drawn) : null
  const first = series?.find((p) => p.value != null)
  const gain = gainSinceStart(sleeve.value, sleeve.return_pct) // against the funded budget, never the first daily close
  const drop = finiteNumber(sleeve.drawdown_pct)
  // the shared rule (as on every hero): on day one the launch day's move would repeat Since start, so the starting money is shown
  const usual = dayFigure({ move: day, asOf, zone: ET, start: startValue(sleeve.value, sleeve.return_pct), startedAt })
  const tile = useDayTile('hunt')
  const firstFig = tile ?? usual // under an estimate the tile says today's estimate, not an official 0.00
  const since = startedAt ? localDay(startedAt) : first?.date ? dayMonth(first.date) : null
  const relTone = tone(sleeve.relative_pts)
  return (
    <Tile eager order={0} strategy="hunt" label="Hunting value" flush span={{ base: 12, xl: 8 }} className="hunt-hero">
      <div className={`hunt-light ${dim ? 'is-dim' : ''}`} aria-hidden="true"><i /><i /></div>
      <div className="hunt-hero-body">
        <div className="hunt-hero-top">
          <div>
            <div className="hunt-hero-labelrow"><span className="label hunt-hero-label">Hunting value</span>{pausedLabel && <Pill tone="warn" dot>{PAUSED_NOTE.hunt}</Pill>}</div>
            <CloseDay daily={daily} className="hunt-hero-asof mono" />
            <div className="hunt-hero-asof">Ideas from the stock list · compared with the S&amp;P 500</div>
          </div>
          <ul className="hunt-counts" aria-label="Ideas">
            {GROUPS.map((g, i) => (
              <li key={g.key}>
                <button type="button" className={`hunt-count hunt-count--${g.key}`} onClick={() => onJump(g.key)} aria-label={`${counts?.[g.key] ?? 'unknown'} ${g.label.toLowerCase()}: show on the board`}>
                  <i className={`hunt-gmark is-${g.key}`} aria-hidden="true" />
                  <span className="hunt-count-num"><BigNumber text={counts ? String(counts[g.key]) : '–'} size="md" delay={0.5 + i * 0.08} /></span>
                  <span className="hunt-count-label">{g.short}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
        <div className="hunt-hero-total"><BigNumber text={money(sleeve.value)} size="hero" rounds={1} delay={0.3} stagger={0.07} duration={1.7} currency="raised" glow /></div>
        <LiveLine scope="hunt" />
        <div className="hunt-hero-horizon">{series && <Horizon rows={series} />}</div>
        <dl className="hunt-hero-stats">
          <HStat label={firstFig.label} value={firstFig.value} sub={firstFig.sub} tone={firstFig.tone} />
          <HStat label={`Since start${since ? ` · ${since}` : ''}`} value={pct(sleeve.return_pct, 2)} sub={gain == null ? '' : signedMoney(gain, 0)} tone={tone(sleeve.return_pct)} />
          <HStat label="Against S&P 500" value={pts(sleeve.relative_pts, 2)} sub={finiteNumber(sleeve.benchmark_return_pct) == null ? '' : `S&P 500 ${pct(sleeve.benchmark_return_pct, 2)}`} tone={relTone} />
          <HStat label="From peak" value={drop == null ? '–' : drop < 0.05 ? 'At peak' : pct(-drop, 1)} sub={limitLabel(dropLimit) ?? ''} tone={drop == null || drop < 0.05 ? undefined : 'down'} />
        </dl>
      </div>
    </Tile>
  )
})

function HStat({ label, value, sub, tone: tn }) {
  return (
    <div className="hunt-hstat">
      <dt className="label hunt-hstat-label">{label}</dt>
      <dd className="hunt-hstat-value"><BigNumber text={value} size="lg" tone={tn === 'flat' ? undefined : tn} delay={0.85} stagger={0.04} duration={1.2} /></dd>
      <dd className="hunt-hstat-sub mono">{sub || ' '}</dd>
    </div>
  )
}

/** The strategy's value since start as a glowing horizon; the benchmark (rebased to the same start) is the dashed line. Missing days break the line. */
function Horizon({ rows }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width, height }] = useMeasure()
  const vals = rows.map((r) => r.value), bench = rows.map((r) => r.bench)
  const [lo, hi] = extent([...vals, ...bench].filter((v) => v != null))
  const ok = lo != null && width > 0 && height > 0
  let d = '', db = '', a = '', end = null
  if (ok) {
    const x = scaleLinear().domain([0, rows.length - 1]).range([0, width - 14])
    const y = scaleLinear().domain([lo, hi === lo ? lo + 1 : hi]).range([height - 4, 8])
    const P = (arr) => arr.map((v, i) => [x(i), v == null ? null : y(v)])
    const p = P(vals)
    const ln = line().defined((q) => q[1] != null).x((q) => q[0]).y((q) => q[1]).curve(curveMonotoneX)
    d = ln(p) ?? ''; db = ln(P(bench)) ?? ''
    a = area().defined((q) => q[1] != null).x((q) => q[0]).y0(height).y1((q) => q[1]).curve(curveMonotoneX)(p) ?? ''
    end = [...p].reverse().find((q) => q[1] != null) ?? null
  }
  return (
    <div ref={ref} style={{ width: '100%', height: '100%' }}>
      {ok && (
        <svg width={width} height={height} aria-hidden="true">
          <defs>
            <linearGradient id={`${uid}-a`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="var(--hunt)" stopOpacity="0.24" /><stop offset="1" stopColor="var(--hunt)" stopOpacity="0" /></linearGradient>
            <linearGradient id={`${uid}-l`} x1="0" x2="1"><stop offset="0" stopColor="var(--hunt-ink)" stopOpacity="0.25" /><stop offset="0.5" stopColor="var(--hunt-ink)" stopOpacity="0.8" /><stop offset="1" stopColor="var(--ink)" /></linearGradient>
            <filter id={`${uid}-g`} x="-5%" y="-100%" width="110%" height="300%"><feGaussianBlur stdDeviation="4" /></filter>
          </defs>
          <motion.path d={a} fill={`url(#${uid}-a)`} initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.5, duration: 1.2 }} />
          <motion.path d={db} fill="none" stroke="var(--ink-3)" strokeOpacity="0.7" strokeDasharray="3 5" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.7, duration: 1 }} />
          <motion.path d={d} fill="none" stroke="var(--hunt)" strokeWidth="6" opacity="0.5" filter={`url(#${uid}-g)`} initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.7, duration: 2.1, ease: [0.65, 0, 0.35, 1] }} />
          <motion.path d={d} fill="none" stroke={`url(#${uid}-l)`} strokeWidth="2" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.7, duration: 2.1, ease: [0.65, 0, 0.35, 1] }} />
          {end && (
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2.7 }}>
              <circle className="hunt-ping" cx={end[0]} cy={end[1]} r="10" fill="var(--hunt-ink)" />
              <circle cx={end[0]} cy={end[1]} r="3.5" fill="var(--ink)" style={{ filter: 'drop-shadow(0 0 6px var(--hunt))' }} />
            </motion.g>
          )}
        </svg>
      )}
    </div>
  )
}
