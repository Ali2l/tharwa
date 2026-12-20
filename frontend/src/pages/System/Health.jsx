import { memo } from 'react'
import { Tile, TileHeader, Pill, StatusGrid, BigNumber, Skeleton, EmptyState } from '../../components'
import { useNow } from '../../hooks/ui.jsx'
import { finiteNumber } from '../../utils/format.js'
import { countdown, hhmm, phaseLabel, stamp } from '../../utils/figures.js'
import { healthCount, healthItems } from './model.js'

const POLL_MS = 30_000 // usePolling's interval: every feed refreshes this often

/** Time since the bot started, ticking. A leaf: only this re-renders every second. */
function Uptime({ start }) {
  const now = useNow()
  const t = start ? new Date(start) : null
  if (!t || Number.isNaN(t.getTime())) return <span className="mono">–</span>
  const ms = Math.max(0, now.getTime() - t.getTime())
  return <span className="mono">{ms < 60_000 ? 'under 1m' : countdown(ms, false)}</span>
}

/** One feed: when it last arrived (on the page clock) and a bar filling toward the next poll. */
function Feed({ label, feed }) {
  const now = useNow()
  const at = feed.updatedAt
  // usePolling stamps wall time; the page clock may be anchored (fixtures), so measure the age on the wall clock and show it on the page clock
  const age = at ? Math.max(0, Date.now() - at.getTime()) : null
  const shown = age == null ? null : new Date(now.getTime() - age)
  const stale = feed.error != null
  const frac = age == null ? 0 : Math.min(1, age / POLL_MS)
  const s = age == null ? null : Math.floor(age / 1000)
  return (
    <li className={`sys-feed ${stale ? 'is-stale' : ''}`}>
      <span className="sys-feed-name">{label}</span>
      <span className="sys-feed-at mono">{shown ? hhmm(shown, undefined, true) : '–'}</span>
      <span className="sys-feed-track" aria-hidden="true"><i key={at?.getTime() ?? 0} className="sys-feed-fill" style={{ transform: `scaleX(${frac})` }} /></span>
      <span className="sys-feed-age mono">{stale ? 'failed' : s == null ? 'waiting' : s < 2 ? 'now' : s < 60 ? `${s}s ago` : `${Math.floor(s / 60)}m ago`}</span>
    </li>
  )
}

function Feeds({ overview, system, settings }) {
  return (
    <div className="sys-feeds">
      <div className="sys-feeds-head"><span className="label">Refreshed</span><span className="sys-feeds-every mono">every {finiteNumber(POLL_MS / 1000)} s</span></div>
      <ul>
        <Feed label="Strategies" feed={overview} />
        <Feed label="Health" feed={system} />
        <Feed label="Settings" feed={settings} />
      </ul>
    </div>
  )
}

/** Health: the five checks, the bot's state, the market phase, time since start, and when each feed last refreshed. */
export const Health = memo(function Health({ system, overview, settings, botPaused }) {
  const sys = system.data
  const items = healthItems(sys)
  const c = healthCount(items)
  const known = c.ok + c.bad
  const phase = sys?.market_phase ?? overview.data?.bot?.market_phase ?? null
  const botWord = !overview.data ? '–' : overview.data.bot?.v2_enabled === false ? 'Off' : botPaused ? 'Paused' : 'Running'
  const summary = !sys ? null : c.bad > 0 ? { tone: 'down', text: `${c.bad} ${c.bad === 1 ? 'problem' : 'problems'}` } : known === 0 ? { tone: 'neutral', text: 'Not checked yet' } : c.unknown > 0 ? { tone: 'neutral', text: `${c.unknown} unknown` } : { tone: 'up', text: 'All OK' }
  const start = sys?.uptime_start ?? null
  return (
    <Tile eager order={1} span={{ base: 12, lg: 12, xl: 4 }} label="Health" className={`sys-health ${c.bad > 0 ? 'has-problem' : ''}`} id="sys-health">
      <TileHeader kicker="Health" title="Checks" aside={summary && <Pill tone={summary.tone} dot live={summary.tone === 'up' && !botPaused}>{summary.text}</Pill>} />
      {system.error && !sys ? (
        <div className="sys-health-body">
          <EmptyState compact tone="error" title="Health unknown" detail={system.error.message} action={{ label: 'Try again', onClick: system.refresh }} />
          <Feeds overview={overview} system={system} settings={settings} />
        </div>
      ) : !sys ? (
        <div className="sys-health-loading"><Skeleton height={64} /><Skeleton height={120} /><Skeleton height={80} /></div>
      ) : (
        <div className="sys-health-body">
          <div className="sys-health-top">
            <div className={`sys-health-count ${c.bad ? 'is-bad' : known ? 'is-ok' : 'is-unknown'}`}>
              {known ? <BigNumber text={`${c.ok}/${c.total}`} size="xl" delay={0.5} duration={1.1} /> : <span className="display sys-health-dash">–/{c.total}</span>}
              <span className="label">{known ? 'checks OK' : 'not checked'}</span>
            </div>
            <dl className="sys-vitals">
              <div className="sys-vital"><dt className="label">Bot</dt><dd className={`sys-vital-val is-${botWord.toLowerCase()}`}>{botWord}</dd></div>
              <div className="sys-vital"><dt className="label">Market</dt><dd className="sys-vital-val">{phaseLabel(phase) ?? '–'}</dd></div>
              <div className="sys-vital"><dt className="label">Up for</dt><dd className="sys-vital-val"><Uptime start={start} /></dd>
                <dd className="sys-vital-sub mono">{start ? `since ${stamp(start)}` : ''}</dd></div>
            </dl>
          </div>
          <div className="sys-health-grid"><StatusGrid items={items} columns={3} /></div>
          <Feeds overview={overview} system={system} settings={settings} />
        </div>
      )}
    </Tile>
  )
})
