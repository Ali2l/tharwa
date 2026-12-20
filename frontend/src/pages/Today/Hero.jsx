import { memo } from 'react'
import { Tile, AuroraSurface, BigNumber, Pill, Skeleton, LiveLine, useDayTile } from '../../components'
import { counters, heroFigure, longDate } from '../../data/console.js'
import { todayHeroFigure } from '../../data/live.js'
import { accountBadge } from '../../data/strategies.js'
import { useShellData } from '../../state/ShellData.jsx'
import { money, pct, signedMoney, tone } from '../../utils/figures.js'

const arrow = (dir) => (
  <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d={dir < 0 ? 'M8.6 2.8 4.4 7l4.2 4.2' : 'M5.4 2.8 9.6 7l-4.2 4.2'} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
)

/** The day switcher: previous day, "Today", next day. */
function Switcher({ date, isToday, canPrev, canNext, onPrev, onNext, onToday }) {
  return (
    <div className="today-switch" role="group" aria-label="Choose a day">
      <button type="button" className="today-sw-btn" aria-label="Previous day" aria-disabled={!canPrev || undefined} onClick={canPrev ? onPrev : undefined}>{arrow(-1)}</button>
      <button type="button" className={`today-sw-today ${isToday ? 'is-on' : ''}`} aria-pressed={isToday} aria-label="Go to today" onClick={onToday}>Today</button>
      <button type="button" className="today-sw-btn" aria-label="Next day" aria-disabled={!canNext || undefined} onClick={canNext ? onNext : undefined}>{arrow(1)}</button>
    </div>
  )
}

const Stat = ({ label, value, sub, warn }) => (
  <div className="today-stat">
    <dt className="label today-stat-label">{label}</dt>
    <dd className="today-stat-value"><BigNumber text={value == null ? '–' : String(value)} size="lg" delay={0.7} stagger={0.05} duration={1} /></dd>
    <dd className={`today-stat-sub mono ${warn ? 'is-warn' : ''}`}>{sub}</dd>
  </div>
)

/** The hero: the day's change as the big number (its end value, or the money it started with, when no change is known). */
export const Hero = memo(function Hero({ date, data, loading, paused, nav }) {
  const { overview } = useShellData()
  const badge = overview.data ? accountBadge(overview.data) : null
  const isToday = data?.is_today ?? false
  const official = data ? heroFigure(data.summary, isToday) : null
  const day = useDayTile('total')
  const fig = todayHeroFigure({ tile: day, official, isToday })
  const c = data ? counters(data.summary) : null
  const big = !fig ? null
    : fig.kind === 'change' ? signedMoney(fig.value, Math.abs(fig.value) >= 1000 ? 0 : 2)
    : fig.kind === 'none' ? '–' : money(fig.value, 0)
  const label = fig?.label ?? (!fig ? 'Loading' : fig.kind === 'change' ? (isToday ? 'Change today' : 'Change that day') : fig.kind === 'end' ? (isToday ? 'Value now' : 'Value at day end') : fig.kind === 'start' ? 'Starting money' : 'Not known')
  const t = fig?.pct != null ? tone(fig.pct) : 'flat'
  return (
    <Tile eager order={0} flush spot="190 200 255" beam label="The day" span={{ base: 12, xl: 8 }} className="today-hero">
      <AuroraSurface paused={paused} />
      <div className="today-hero-body">
        <div className="today-hero-top">
          <div className="today-hero-id">
            <div className="label today-hero-label">{isToday ? 'Today' : 'A past day'}</div>
            <h1 className="display-tight today-hero-date">{longDate(date)}</h1>
          </div>
          <Switcher date={date} isToday={isToday} {...nav} />
        </div>
        {isToday && <LiveLine scope="total" className="today-live" />}
        <div className="today-hero-fig">
          <div className="label today-hero-figlabel">{label}</div>
          <div className="today-hero-big" aria-live="polite">
            {loading || !fig ? <Skeleton width="min(70%, 520px)" height={96} radius={20} className="today-hero-skel" />
              : fig.kind === 'none' ? <span className="display-tight today-hero-none">Not known yet</span>
              : <BigNumber key={`${date}|${big}`} text={big} size="hero" rounds={1} delay={0.25} stagger={0.06} duration={1.4} currency="raised" glow />}
          </div>
          <div className="today-hero-line">
            {fig?.pct != null && <span className={`today-chip is-${t}`}>{t === 'up' ? '▲' : t === 'down' ? '▼' : '•'} <b className="mono">{pct(fig.pct, 2)}</b></span>}
            {fig?.note && <span className="today-hero-note">{fig.note}</span>}
            {badge && <Pill tone={badge.tone} dot title={badge.hint}>{badge.label}</Pill>}
          </div>
        </div>
        <dl className="today-stats">
          <Stat label="Orders filled" value={c?.orders} sub={c ? 'bought or sold' : ''} />
          <Stat label="Jobs run" value={c?.jobsRan} sub={c ? (c.jobsFailed ? `${c.jobsFailed} did not finish` : 'all finished') : ''} warn={Boolean(c?.jobsFailed)} />
          <Stat label="Problems" value={c?.opened} sub={c ? 'opened' : ''} warn={Boolean(c?.opened)} />
          <Stat label="Fixed" value={c?.fixed} sub={c ? 'closed again' : ''} />
        </dl>
      </div>
    </Tile>
  )
})
