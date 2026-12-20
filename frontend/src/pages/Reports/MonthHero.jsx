import { memo } from 'react'
import { comparedWith } from '../../data/glossary.js'
import { motion } from 'motion/react'
import { Tile, TileHeader, AuroraSurface, Pill, StrategyBadge, Delta } from '../../components'
import { useNow, useStill } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { dayMonth, localDate, pct, tone } from '../../utils/figures.js'
import { STRATS, daysIn, monthKicker, monthStart } from './derive.js'
import { dropText } from './MonthlyChart.jsx'

/** A month's worst drop at its saved closes: '0.00%' when there was none (a level, not the word 'None'). */
const closeDrop = (d) => (d != null && d < 0.005 ? pct(0, 2, false) : dropText(d))
import { Fig } from './Fig.jsx'

const EASE = [0.16, 1, 0.3, 1]

/**
 * The first screen while there is no weekly report: the month's results carry the page. Each strategy's return for the month
 * over the aurora, its benchmark, the difference and the worst drop on dark glass, then the month itself as a strip of days
 * (launch, every recorded close, today, the days still ahead) so it is plain which close the month is counted from.
 * `month` is a monthsOf() entry, or { key, long } with no rows for a month that has no results yet.
 */
export const MonthHero = memo(function MonthHero({ month, states, paused, closes, launch, sinceLaunch }) {
  const quiet = paused
  // where the month counts from: the API's `from` ('budget' in the first month: the starting money, so "from launch"), else a close
  const start = monthStart(month, closes)
  const rows = month?.rows ?? {}
  const has = STRATS.some((s) => rows[s])
  // running strategies first, a switched-off one last
  const order = [...STRATS].sort((a, b) => (states[a] === 'off') - (states[b] === 'off'))
  return (
    <Tile eager order={0} flush beam={!quiet} label="Monthly results" spot="201 211 255" className="rp-mhero">
      <AuroraSurface paused={quiet} />
      <div className="rp-mh-body">
        <TileHeader kicker={monthKicker(start)} title={month?.long ?? 'This month'}
          aside={has ? <Pill tone={month.known && month.beat === month.known ? 'up' : 'neutral'}>{month.known ? `${month.beat} of ${month.known} did better` : closes?.length === 1 ? 'Comparison starts at the next close' : 'Nothing to compare yet'}</Pill> : null} />
        {has ? (
          <div className="rp-mh-figs" role="list" aria-label={`Results for ${month.long}`}>
            {order.map((s, i) => {
              const r = rows[s]
              const off = states[s] === 'off'
              const tn = tone(r?.ret)
              return (
                <div key={s} role="listitem" className={`rp-mh-col ${off && !r ? 'is-off' : ''}`} style={STRATEGY_VARS[s]}>
                  <span className="rp-mh-name"><StrategyBadge strategy={s} size="sm" />{off && r && <span className="rp-legend-note">off</span>}{!off && (states[s] === 'paused' || paused) && <span className="rp-legend-note is-warn">paused</span>}</span>
                  <span className="rp-mh-ret">{!r ? <span className="rp-mh-word">{off ? 'Off' : '–'}</span>
                    : <Fig text={pct(r.ret, 2)} size="xl" tone={tn === 'flat' ? undefined : tn} glow delay={0.4 + i * 0.1} rounds={1} duration={1.3} />}</span>
                </div>
              )
            })}
          </div>
        ) : (
          <div className="rp-mh-none">
            <span className="rp-mh-word">No results yet</span>
          </div>
        )}
        <div className="rp-mh-low">
          {has && (
            <div className="rp-mh-facts">
              {order.map((s) => {
                const r = rows[s]
                if (!r) return <div key={s} className="rp-mh-fact is-none">{states[s] === 'off' ? 'Switched off' : 'No result'}</div>
                return (
                  <dl key={s} className="rp-mh-fact">
                    {(
                      <>
                        <div><dt title={`Compared with ${comparedWith(s)}`}>Compared with</dt><dd className="mono">{pct(r.bench, 2)}<small className="rp-bname">{comparedWith(s)}</small></dd></div>
                        <div><dt title="How far ahead of, or behind, what it is compared with">Ahead or behind</dt><dd><Delta value={r.rel} kind="pts" digits={2} size="sm" /></dd></div>
                        {/* the API measures a month's drop at its saved closes: say so, so a dip inside a day on the value charts does not read as a contradiction */}
                        <div><dt title="The biggest fall from a high point during the month, measured at the daily closes">Drop at closes</dt><dd className={`mono ${r.drop >= 0.005 ? 'down' : ''}`}>{closeDrop(r.drop)}</dd></div>
                        {/* the strategy since its launch (Overview's figure), when the month counts from a close; a first month already counts from launch */}
                        {start?.kind !== 'budget' && sinceLaunch?.[s] != null && <div className="rp-mh-since"><dt>Since launch</dt><dd><Delta value={sinceLaunch[s]} kind="pct" digits={2} size="sm" /></dd></div>}
                      </>
                    )}
                  </dl>
                )
              })}
            </div>
          )}
          {month?.key && <MonthTrack monthKey={month.key} closes={closes} launch={launch} start={start} />}
        </div>
      </div>
    </Tile>
  )
})

/**
 * The month as a strip of days: before the launch (hatched), each recorded close (lit; the one the month counts from is the
 * brightest), today (ringed), and the days still ahead (outlined). Today is the viewer's local day. A leaf with the clock.
 */
function MonthTrack({ monthKey, closes, launch, start }) {
  const now = useNow()
  const still = useStill()
  const n = daysIn(monthKey)
  const today = localDate(now)
  const launchDay = launch ? localDate(launch) : null
  const set = new Set(closes ?? [])
  const inMonth = (closes ?? []).filter((d) => d.startsWith(monthKey)).length
  const days = Array.from({ length: n }, (_, i) => {
    const date = `${monthKey}-${String(i + 1).padStart(2, '0')}`
    const kind = launchDay && date < launchDay ? 'before' : set.has(date) ? 'close' : today && date > today ? 'ahead' : 'quiet'
    // the brightest cell is where the month counts from: the launch day in a first month (from the starting money), else that close
    const base = start?.kind === 'budget' ? date === launchDay : start?.kind === 'close' && start.inMonth && start.date === date
    return { date, d: i + 1, kind, today: date === today, base, launch: date === launchDay }
  })
  const at = (pred) => days.findIndex(pred) + 1
  const launchCol = at((x) => x.launch), todayCol = at((x) => x.today)
  return (
    <div className="rp-strip" style={{ '--n': n }}>
      <div className="rp-strip-head">
        <span className="label">Daily closes</span>
        <span className="rp-strip-count mono">{inMonth} recorded</span>
      </div>
      <div className="rp-strip-marks" aria-hidden="true">
        {launchCol > 0 && <span className="rp-strip-mark is-launch" style={{ gridColumn: launchCol }}>Launch</span>}
      </div>
      <ol className="rp-strip-days" aria-label={`${inMonth} recorded ${inMonth === 1 ? 'close' : 'closes'} this month`}>
        {days.map((x, i) => (
          <motion.li key={x.date} className={`rp-day is-${x.kind} ${x.today ? 'is-today' : ''} ${x.base ? 'is-base' : ''}`} title={`${dayMonth(x.date)}${x.kind === 'close' ? ' · close recorded' : ''}${x.today ? ' · today' : ''}`}
            initial={still ? false : { opacity: 0, scaleY: 0.3 }} animate={{ opacity: 1, scaleY: 1 }} transition={still ? { duration: 0 } : { delay: 0.5 + i * 0.018, duration: 0.45, ease: EASE }}>
            <span className="sr-only">{dayMonth(x.date)}{x.kind === 'close' ? ', close recorded' : ''}{x.today ? ', today' : ''}</span>
          </motion.li>
        ))}
      </ol>
      <div className="rp-strip-marks rp-strip-marks--low" aria-hidden="true">
        {todayCol !== 1 && <span className="rp-strip-end" style={{ gridColumn: 1 }}>1</span>}
        {todayCol > 0 && <span className="rp-strip-mark is-today" style={{ gridColumn: todayCol }}>Today</span>}
        {todayCol !== n && <span className="rp-strip-end is-r" style={{ gridColumn: n }}>{n}</span>}
      </div>
    </div>
  )
}
