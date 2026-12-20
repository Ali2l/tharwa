import { memo, useId } from 'react'
import { motion } from 'motion/react'
import { area, curveMonotoneX, line } from 'd3-shape'
import { scaleLinear } from 'd3-scale'
import { extent } from 'd3-array'
import { Tile, TileHeader, AuroraSurface, BigNumber, Pill, LiveLine, CloseDay, useDayTile } from '../../components'
import { useMeasure, useNow, useStill } from '../../hooks/ui.jsx'
import { tok } from '../../design/tokens.js'
import { PAUSED_NOTE, limitLabel } from '../../data/strategies.js'
import { percentOf, startValue } from '../../data/derive.js'
import { dayFigure, readings } from '../../data/series.js'
import { finiteNumber } from '../../utils/format.js'
import { localDay, money, num, pct, pts, signedMoney, tone } from '../../utils/figures.js'

const NEW_YORK = 'America/New_York'
import { benchDollars, dateOrNull, gainSinceStart, rebalanceAt, rebalanceWhen, weekdayDate } from './derive.js'

/**
 * The Hold hero: value over moving cobalt light, its horizon against the halal list, and four figures (today, since start,
 * against the benchmark, from peak). Same grammar as the Crypto hero. Every figure is null-safe: a missing number reads "–", never 0.
 */
export const Summary = memo(function Summary({ sleeve, asOf, startedAt, line, daily, day, dropLimit, paused, off }) {
  const s = sleeve ?? {}
  const value = finiteNumber(s.value)
  const ret = finiteNumber(s.return_pct)
  const gain = gainSinceStart(value, ret)
  // the halal list is compared from its second saved reading (one reading is the 100 baseline: never a measured 0)
  const benchReadings = readings(daily, 'benchmark_index')
  const rel = benchReadings > 1 ? finiteNumber(s.relative_pts) : null
  const benchRet = benchReadings > 1 ? finiteNumber(s.benchmark_return_pct) : null
  const benchSub = benchRet != null ? `halal list ${pct(benchRet, 2)}` : benchReadings === 1 ? 'from next close' : ''
  const drop = finiteNumber(s.drawdown_pct)
  const holdPaused = s.state === 'paused'
  const at = dateOrNull(asOf)
  const quiet = paused || holdPaused || off
  const points = line?.points
  // the shared rule (as on the Overview): close against close, 'Today' while the close is New York's date of the as-of moment;
  // on day one the launch day's move would repeat Since start, so the money Hold started with is shown instead
  const usual = dayFigure({ move: day, asOf: at, zone: NEW_YORK, start: startValue(value, ret), startedAt })
  const tile = useDayTile('hold')
  const first = tile ?? usual
  const since = dateOrNull(startedAt) ?? dateOrNull(points?.find((p) => finiteNumber(p.value) != null)?.date)
  const drawable = (line?.mode === 'daily' || line?.mode === 'intraday') && (points?.filter((p) => finiteNumber(p.value) != null).length ?? 0) > 1
  return (
    <Tile eager order={0} strategy="hold" beam={!quiet} beamColors={['var(--hold-rgb)', 'var(--white-rgb)', 'var(--hold-rgb)']} flush span={{ base: 12, xl: 8 }} label="Hold value" id="hold-value" className={`hold-hero ${quiet ? 'is-quiet' : ''}`}>
      <AuroraSurface strategy="hold" paused={quiet} />
      <div className="hold-hero-body">
        <div className="hold-hero-top">
          <div>
            <div className="label hold-hero-label">Hold value</div>
            <CloseDay daily={daily} className="hold-hero-asof mono" />
          </div>
          <div className="hold-hero-pills">{(holdPaused || paused) && !off && <Pill tone="warn" dot>{PAUSED_NOTE.hold}</Pill>}</div>
        </div>
        <div className="hold-hero-value">
          {value == null
            ? <><BigNumber text="–" size="hero" /><Pill tone="warn">price missing</Pill></>
            : <BigNumber text={money(value)} size="hero" rounds={1} delay={0.3} stagger={0.06} duration={1.7} currency="raised" glow />}
        </div>
        {!off && <LiveLine scope="hold" />}
        <div className="hold-hero-horizon">
          {drawable ? <Horizon points={points} /> : line?.mode === 'loading' ? null : <div className="hold-hz-empty"><i /><span className="mono">No history yet</span></div>}
        </div>
        <dl className="hold-hero-stats">
          <Stat label={first.label} value={first.value} sub={first.sub} tn={first.tone} />
          <Stat label={`Since start${since ? ` · ${localDay(since)}` : ''}`} value={pct(ret, 2)} sub={gain != null ? signedMoney(gain, 0) : ''} tn={tone(ret)} />
          <Stat label="Ahead or behind" value={pts(rel, 2)} sub={benchSub} tn={tone(rel)} />
          <Stat label="From peak" value={drop == null ? '–' : drop < 0.05 ? 'At peak' : pct(-drop, 1)} sub={limitLabel(dropLimit) ?? ''} tn={drop == null || drop < 0.05 ? 'flat' : 'down'} />
        </dl>
      </div>
    </Tile>
  )
})

function Stat({ label, value, sub, tn }) {
  return (
    <div className="hold-hstat">
      <dt className="label hold-hstat-label">{label}</dt>
      <dd className="hold-hstat-value"><BigNumber text={value} size="lg" tone={tn === 'flat' ? undefined : tn} delay={0.9} stagger={0.04} duration={1.2} /></dd>
      <dd className="hold-hstat-sub mono">{sub}</dd>
    </div>
  )
}

/* ---------- Next rebalance: a month ring with the countdown inside ---------- */
const SIZE = 196, C = SIZE / 2, R = 70
const TAU = Math.PI * 2
const polar = (a, r) => [C + r * Math.sin(a), C - r * Math.cos(a)]
function arcPath(a1, r) {
  const span = Math.max(0.0001, Math.min(TAU - 0.0001, a1))
  const [x0, y0] = polar(0, r), [x1, y1] = polar(span, r)
  return `M ${x0} ${y0} A ${r} ${r} 0 ${span > Math.PI ? 1 : 0} 1 ${x1} ${y1}`
}
const p2 = (n) => String(n).padStart(2, '0')

/** The ring and its countdown. A leaf with the one-second clock, so only this re-renders every second. */
function Ring({ date, last, status }) {
  const now = useNow()
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const when = rebalanceWhen(date, now)
  const start = rebalanceAt(last)
  const ms = when ? when.at.getTime() - now.getTime() : null
  const frac = when && start && when.at > start ? Math.max(0, Math.min(1, (now.getTime() - start.getTime()) / (when.at.getTime() - start.getTime()))) : null
  const s = ms == null ? null : Math.max(0, Math.floor(ms / 1000))
  const d = s == null ? null : Math.floor(s / 86400), h = s == null ? null : Math.floor((s % 86400) / 3600), m = s == null ? null : Math.floor((s % 3600) / 60), sec = s == null ? null : s % 60
  const off = status === 'off'
  const dueNow = when?.state === 'now'
  const label = off ? 'Hold is off' : s == null ? 'Rebalance date unknown' : dueNow ? 'Rebalance due now' : `Next rebalance in ${d} days ${h} hours ${m} minutes`
  const [nx, ny] = polar((frac ?? 0) * TAU, R)
  return (
    <div className={`hold-ring is-${off ? 'off' : status === 'paused' ? 'paused' : 'live'}`} role="img" aria-label={label}>
      <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} aria-hidden="true" style={{ overflow: 'visible' }}>
        <defs>
          <linearGradient id={`${uid}-arc`} x1="0" x2="1" y1="0" y2="1"><stop offset="0" stopColor="var(--hold)" stopOpacity="0.35" /><stop offset="1" stopColor="var(--hold-ink)" /></linearGradient>
          <filter id={`${uid}-glow`} x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="5" /></filter>
        </defs>
        <circle cx={C} cy={C} r={R} fill="none" className="hold-ring-track" strokeWidth="8" />
        <circle cx={C} cy={C} r={R} fill="none" className="hold-ring-rest" strokeWidth="2" strokeDasharray="1.5 5" />
        {Array.from({ length: 30 }, (_, i) => {
          const a = (i / 30) * TAU, major = i % 10 === 0
          const [x0, y0] = polar(a, R + 9), [x1, y1] = polar(a, R + (major ? 16 : 12))
          return <line key={i} x1={x0} y1={y0} x2={x1} y2={y1} className={major ? 'hold-ring-tick is-major' : 'hold-ring-tick'} />
        })}
        {frac != null && !off && (
          <>
            <motion.path d={arcPath(frac * TAU, R)} fill="none" className="hold-ring-glow" strokeWidth="10" strokeLinecap="round" filter={`url(#${uid}-glow)`}
              initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.5, duration: 1.6, ease: [0.65, 0, 0.35, 1] }} />
            <motion.path d={arcPath(frac * TAU, R)} fill="none" stroke={status === 'live' || !status ? `url(#${uid}-arc)` : undefined} className="hold-ring-arc" strokeWidth="8" strokeLinecap="round"
              initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.5, duration: 1.6, ease: [0.65, 0, 0.35, 1] }} />
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2 }}>
              <circle className="hold-ring-ping" cx={nx} cy={ny} r="9" />
              <circle cx={nx} cy={ny} r="4.5" className="hold-ring-now" />
            </motion.g>
          </>
        )}
      </svg>
      <div className="hold-ring-centre">
        {off ? <span className="display hold-ring-big is-off">Off</span>
          : s == null ? <span className="display hold-ring-big">–</span>
          : dueNow ? <span className="display hold-ring-big">Due now</span>
          : (
            <>
              <span className="display hold-ring-big">{d > 0 ? <>{d}<small className="mono">d</small></> : <>{h}<small className="mono">h</small></>}</span>
              <span className="mono hold-ring-sec">{d > 0 ? `${p2(h)}h ` : ''}{p2(m)}m {p2(sec)}s</span>
            </>
          )}
        <span className="label">{off ? 'no rebalance' : dueNow ? 'rebalance' : 'to go'}</span>
      </div>
    </div>
  )
}

/** The next monthly rebalance: its date and place in the month, the countdown ring, cash and slots. */
export const NextRebalance = memo(function NextRebalance({ date, last, status, cash, value, count, slots }) {
  const now = useNow()
  const when = rebalanceWhen(date, now)
  const cashPct = percentOf(cash, value)
  const overdue = when && when.state !== 'upcoming'
  return (
    <Tile eager order={1} strategy="hold" span={{ base: 12, xl: 4 }} label="Next rebalance" className="hold-next-tile" id="hold-next">
      <TileHeader kicker="Monthly check · first trading day" title="Next rebalance"
        aside={status === 'paused' ? <Pill tone="warn" dot>{PAUSED_NOTE.hold}</Pill> : status === 'off' ? <Pill tone="neutral">Off</Pill> : <Pill tone="hold" dot live>Monthly</Pill>} />
      <div className="hold-next-body">
        <p className="hold-next-hint">The monthly check where Hold sells what dropped out and buys what moved in.</p>
        <Ring date={date} last={last} status={status} />
        <dl className="hold-next-facts">
          <div className="hold-fact">
            <dt>{overdue ? 'Planned' : 'When'}</dt>
            <dd className="mono hold-fact-num">{status === 'off' || !when ? '–' : `${weekdayDate(when.at.toISOString())} · 10:00 New York`}</dd>
          </div>
          {overdue && status !== 'off' && (
            <div className="hold-fact"><dt>Overdue</dt><dd className="mono hold-fact-num warn">since {weekdayDate(when.since)}</dd></div>
          )}
          <div className="hold-fact">
            <dt>Cash</dt>
            <dd><span className="mono hold-fact-num">{money(cash)}</span><span className="mono hold-fact-sub">{cashPct == null ? '–' : `${num(cashPct, 1)}%`}</span></dd>
          </div>
          <div className="hold-fact">
            <dt>Stocks</dt>
            <dd><span className="mono hold-fact-num">{count == null ? '–' : `${count} of ${slots ?? '–'}`}</span></dd>
          </div>
        </dl>
      </div>
    </Tile>
  )
})

/** Hold value since start as a glowing cobalt horizon, with the benchmark (in dollars) dashed. A missing day breaks the line. */
function Horizon({ points }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const [ref, { width, height }] = useMeasure()
  const vals = points.map((p) => finiteNumber(p.value))
  const bench = benchDollars(points)
  const [lo, hi] = extent([...vals, ...bench].filter((v) => v != null))
  const hold = tok('--hold'), holdInk = tok('--hold-ink'), ink = tok('--ink')
  if (lo == null) return null
  const x = scaleLinear().domain([0, Math.max(1, vals.length - 1)]).range([0, Math.max(0, width - 14)])
  const y = scaleLinear().domain([lo, hi === lo ? lo + 1 : hi]).range([Math.max(8, height - 6), 8])
  const P = (arr) => arr.map((v, i) => [x(i), v == null ? null : y(v)])
  const p = P(vals), b = P(bench)
  const ln = line().defined((q) => q[1] != null).x((q) => q[0]).y((q) => q[1]).curve(curveMonotoneX)
  const d = ln(p) ?? '', db = ln(b) ?? ''
  const a = area().defined((q) => q[1] != null).x((q) => q[0]).y0(height).y1((q) => q[1]).curve(curveMonotoneX)(p) ?? ''
  const end = width > 0 ? [...p].reverse().find((q) => q[1] != null) : null
  const draw = { delay: 0.7, duration: 2.1, ease: [0.65, 0, 0.35, 1] }
  return (
    <div ref={ref} className="hold-hz">
      {width > 0 && height > 0 && (
        <svg width={width} height={height} aria-hidden="true">
          <defs>
            <linearGradient id={`${uid}-area`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor={hold} stopOpacity="0.38" /><stop offset="1" stopColor={hold} stopOpacity="0" /></linearGradient>
            <linearGradient id={`${uid}-line`} x1="0" x2="1"><stop offset="0" stopColor={hold} stopOpacity="0.35" /><stop offset="0.55" stopColor={holdInk} /><stop offset="1" stopColor={ink} /></linearGradient>
            <filter id={`${uid}-glow`} x="-5%" y="-100%" width="110%" height="300%"><feGaussianBlur stdDeviation="4" /></filter>
          </defs>
          <motion.path d={a} fill={`url(#${uid}-area)`} initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.5, duration: 1.2 }} />
          <motion.path d={db} fill="none" stroke={ink} strokeOpacity="0.32" strokeDasharray="3 5" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 1.7, duration: 1 }} />
          <motion.path d={d} fill="none" stroke={hold} strokeWidth="7" opacity="0.55" filter={`url(#${uid}-glow)`} initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={draw} />
          <motion.path d={d} fill="none" stroke={`url(#${uid}-line)`} strokeWidth="2" strokeLinecap="round" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={draw} />
          {end && (
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2.7 }}>
              <circle className="hold-hz-ping" cx={end[0]} cy={end[1]} r="10" fill={holdInk} />
              <circle cx={end[0]} cy={end[1]} r="3.5" fill={ink} style={{ filter: `drop-shadow(0 0 6px ${hold})` }} />
            </motion.g>
          )}
        </svg>
      )}
    </div>
  )
}
