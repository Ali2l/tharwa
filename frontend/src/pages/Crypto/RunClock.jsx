import { memo, useId } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Meter, Pill } from '../../components'
import { useNow, useStill } from '../../hooks/ui.jsx'
import { percentOf } from '../../data/derive.js'
import { finiteNumber } from '../../utils/format.js'
import { money, num, pct } from '../../utils/figures.js'
import { PAUSED_NOTE, limitLabel } from '../../data/strategies.js'
import { minutesOf } from './derive.js'

const SIZE = 196, C = SIZE / 2, R = 70
const TAU = Math.PI * 2
const polar = (a, r) => [C + r * Math.sin(a), C - r * Math.cos(a)]
const angleOf = (min) => (min / 1440) * TAU
function arcPath(a0, a1, r) {
  const span = Math.max(0.0001, Math.min(TAU - 0.0001, a1 - a0))
  const [x0, y0] = polar(a0, r), [x1, y1] = polar(a0 + span, r)
  return `M ${x0} ${y0} A ${r} ${r} 0 ${span > Math.PI ? 1 : 0} 1 ${x1} ${y1}`
}
const pad = (n) => String(n).padStart(2, '0')

/** The 24-hour UTC dial: the glowing arc is the time since the last daily run, the dotted rest is the wait until the next one.
    A leaf with its own one-second clock, so the page never re-renders every second. */
function Dial({ runAt, status, late }) {
  const now = useNow()
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const runMin = minutesOf(runAt)
  const nowMin = now.getUTCHours() * 60 + now.getUTCMinutes() + now.getUTCSeconds() / 60
  const known = runMin != null
  const since = known ? (nowMin - runMin + 1440) % 1440 : 0
  const left = known ? Math.max(0, Math.round((1440 - since) * 60)) : null // seconds to the next run
  const a0 = known ? angleOf(runMin) : 0
  const aNow = angleOf(nowMin)
  const off = status === 'off'
  const tone = off ? 'off' : status === 'paused' ? 'paused' : 'live'
  const [nx, ny] = polar(aNow, R)
  const [rx, ry] = polar(a0, R)
  const h = left == null ? null : Math.floor(left / 3600), m = left == null ? null : Math.floor((left % 3600) / 60), s = left == null ? null : left % 60
  const big = left == null ? '–' : h > 0 ? `${h}h ${pad(m)}m` : `${m}m`
  const label = off ? 'Crypto is off' : left == null ? 'Run time unknown' : `Next daily run in ${h} hours ${m} minutes, at ${runAt} UTC`
  return (
    <div className={`crypto-dial is-${tone}`} role="img" aria-label={label}>
      <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} aria-hidden="true" style={{ overflow: 'visible' }}>
        <defs>
          <linearGradient id={`${uid}-arc`} x1="0" x2="1" y1="0" y2="1"><stop offset="0" stopColor="var(--crypto)" stopOpacity="0.35" /><stop offset="1" stopColor="var(--crypto-ink)" /></linearGradient>
          <filter id={`${uid}-glow`} x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="5" /></filter>
        </defs>
        <circle cx={C} cy={C} r={R} fill="none" className="crypto-dial-track" strokeWidth="8" />
        <circle cx={C} cy={C} r={R} fill="none" className="crypto-dial-rest" strokeWidth="2" strokeDasharray="1.5 5" />
        {Array.from({ length: 24 }, (_, i) => {
          const a = (i / 24) * TAU, major = i % 6 === 0
          const [x0, y0] = polar(a, R + 9), [x1, y1] = polar(a, R + (major ? 16 : 12))
          return <line key={i} x1={x0} y1={y0} x2={x1} y2={y1} className={major ? 'crypto-dial-tick is-major' : 'crypto-dial-tick'} />
        })}
        {[0, 6, 12, 18].map((hh) => { const [x, y] = polar((hh / 24) * TAU, R + 27); return <text key={hh} x={x} y={y + 4} textAnchor="middle" className="crypto-dial-hour">{pad(hh)}</text> })}
        {/* the glowing arc is the time since today's run: left out while today's run is not recorded (it would claim one) */}
        {known && !off && (
          <>
            {!late && (
              <>
                <motion.path d={arcPath(a0, a0 + angleOf(since), R)} fill="none" className="crypto-dial-glow" strokeWidth="10" strokeLinecap="round" filter={`url(#${uid}-glow)`}
                  initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.5, duration: 1.6, ease: [0.65, 0, 0.35, 1] }} />
                <motion.path d={arcPath(a0, a0 + angleOf(since), R)} fill="none" stroke={tone === 'live' ? `url(#${uid}-arc)` : undefined} className="crypto-dial-arc" strokeWidth="8" strokeLinecap="round"
                  initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.5, duration: 1.6, ease: [0.65, 0, 0.35, 1] }} />
              </>
            )}
            <motion.g initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 2 }}>
              {tone === 'live' && <circle className="crypto-dial-ping" cx={nx} cy={ny} r="9" />}
              <circle cx={nx} cy={ny} r="4.5" className="crypto-dial-now" />
            </motion.g>
          </>
        )}
        {known && <path d={`M ${rx} ${ry - 7} l 6 7 l -6 7 l -6 -7 z`} transform={`rotate(${(a0 * 180) / Math.PI} ${rx} ${ry})`} className="crypto-dial-run" />}
      </svg>
      <div className="crypto-dial-centre">
        {off ? <span className="display crypto-dial-big is-off">Off</span> : (
          <>
            <span className="display crypto-dial-big">{big}{left != null && h === 0 ? <small className="mono"> {pad(s)}s</small> : null}</span>
            {left != null && h > 0 && <span className="mono crypto-dial-sec">{pad(s)}s</span>}
          </>
        )}
        <span className="label">{off ? 'no daily run' : 'next run'}</span>
        <span className="mono crypto-dial-at">{runAt ?? '–'} UTC</span>
      </div>
    </div>
  )
}

/** Slots used out of the maximum, as glowing pips. */
function SlotPips({ used, max }) {
  const n = finiteNumber(max) ?? 0
  return (
    <span className="crypto-pips" role="img" aria-label={`${used} of ${n} slots used`}>
      {Array.from({ length: n }, (_, i) => <i key={i} className={i < used ? 'is-on' : ''} />)}
    </span>
  )
}

/** Next run, slots, cash and drop from peak: the strategy's instruments. */
export const RunClock = memo(function RunClock({ runAt, status, late, used, maxSlots, cash, value, drawdown, pauseAt, play }) {
  const cashPct = percentOf(cash, value)
  const dd = finiteNumber(drawdown)
  const limit = finiteNumber(pauseAt)
  return (
    <Tile eager order={1} strategy="crypto" span={{ base: 12, xl: 4 }} label="Next run and slots" className="crypto-run">
      <TileHeader kicker="Daily · UTC" title="Next run" aside={status === 'paused' ? <Pill tone="warn" dot>{PAUSED_NOTE.crypto}</Pill> : status === 'off' ? <Pill tone="neutral">Off</Pill> : late ? <Pill tone="warn" dot>Today’s run not recorded</Pill> : <Pill tone="crypto" dot live>24/7</Pill>} />
      <div className="crypto-run-body">
        <Dial runAt={runAt} status={status} late={late} />
        <dl className="crypto-run-facts">
          <div className="crypto-fact">
            <dt>Slots</dt>
            <dd><span className="mono crypto-fact-num">{maxSlots == null ? '–' : `${used} of ${maxSlots}`}</span>{maxSlots != null && <SlotPips used={used} max={maxSlots} />}</dd>
          </div>
          <div className="crypto-fact">
            <dt>Cash</dt>
            <dd><span className="mono crypto-fact-num">{money(cash)}</span><span className="mono crypto-fact-sub">{cashPct == null ? '–' : `${num(cashPct, 0)}%`}</span></dd>
          </div>
          <div className="crypto-fact crypto-fact--meter">
            <Meter value={dd} max={limit ? limit * 1.25 : 25} limit={limit ?? undefined} warnAt={limit ? limit * 0.75 : undefined} label="From peak" calm
              display={dd == null ? '–' : dd < 0.05 ? 'At peak' : pct(-dd, 1)} play={play} />
            <span className="mono crypto-fact-limit">{limitLabel(limit) ?? ''}</span>
          </div>
        </dl>
      </div>
    </Tile>
  )
})
