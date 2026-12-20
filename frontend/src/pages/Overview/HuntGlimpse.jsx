import { memo } from 'react'
import { NavLink } from 'react-router-dom'
import { Tile, TileHeader, BigNumber, Delta, Pill, Skeleton, EmptyState, Chip } from '../../components'
import { shareLabel } from '../../data/strategies.js'
import { groupOf, picksOf } from '../../data/derive.js'
import { finiteNumber } from '../../utils/format.js'
import { hhmm, localDay, money } from '../../utils/figures.js'

/** Hunting switched off: a dormant mark (unplugged, as on the System circuit), the words, and its money as a figure (it waits in cash).
    Static: no loop. */
function HuntOff({ cash, share }) {
  return (
    <div className="ov-hunt-off">
      <span className="ov-hunt-off-mark" aria-hidden="true">
        <svg width="76" height="76" viewBox="0 0 76 76">
          <circle cx="38" cy="38" r="33" className="ov-hunt-off-orbit" />
          <circle cx="38" cy="38" r="22" className="ov-hunt-off-ring" />
          <path d="M30 38h16" className="ov-hunt-off-bar" />
        </svg>
      </span>
      <div className="ov-hunt-off-title">Hunting is off</div>
      {finiteNumber(cash) != null && (
        <>
          <div className="ov-hunt-off-fig"><BigNumber text={money(cash)} size="xl" currency="raised" delay={0.5} duration={1.3} /></div>
          <div className="ov-hunt-off-cash mono">in cash{shareLabel(share) ? ` · ${shareLabel(share)}` : ''}</div>
        </>
      )}
    </div>
  )
}

/** A glimpse of Hunting: the open ideas, their picks and the return so far. `theses` is the polling result ({ data, error, loading, refresh }); `judge` the latest AI judge state;
    `cash` Hunting's cash (shown while it is switched off). */
export const HuntGlimpse = memo(function HuntGlimpse({ theses, judge, cash, share }) {
  const list = theses.data
  const open = (list ?? []).filter((t) => groupOf(t.status) === 'open').slice(0, 3)
  const waiting = (list ?? []).filter((t) => t.status === 'waiting').length
  const failed = theses.error && !list
  const off = failed && theses.error.status === 503
  return (
    <Tile eager={false} order={7} strategy="hunt" label="Hunting ideas" span={{ base: 12, xl: 5 }} className={`ov-hunt-tile ${off ? 'is-off' : ''}`}>
      <TileHeader kicker="Hunting" title="Open ideas"
        aside={<>{judge && judge.tone !== 'up' && <Pill tone="warn" dot title="The analyst’s latest run">{judge.label} · {hhmm(judge.at)}</Pill>}{waiting > 0 && <Pill tone="hunt">{waiting} waiting</Pill>}<NavLink to="/hunt" className="ov-more-link">All ideas {'→'}</NavLink></>} />
      {off ? <HuntOff cash={cash} share={share} /> : <ul className="ov-idea-list">
        {failed && <li><EmptyState compact title="Ideas could not load" action={{ label: 'Try again', onClick: theses.refresh }} /></li>}
        {!failed && list == null && [0, 1, 2].map((i) => <li key={i}><Skeleton height={84} radius={16} /></li>)}
        {list && !open.length && <li><EmptyState compact title="No open ideas" /></li>}
        {open.map((t) => (
          <li key={t.id}>
            <NavLink to={`/hunt/${t.id}`} className="ov-idea">
              <div className="ov-idea-main">
                <div className="ov-idea-title">{t.proposal.title}</div>
                <div className="ov-idea-meta">
                  <span className="ov-idea-picks">{picksOf(t).map((s) => <Chip key={s} strategy="hunt">{s}</Chip>)}</span>
                  <Pill tone={t.proposal.conviction === 'high' ? 'hunt' : 'neutral'}>{t.proposal.conviction} confidence</Pill>
                  <span className="ov-idea-since mono">since {t.opened_at ? localDay(t.opened_at) : '–'}</span>
                </div>
              </div>
              <div className="ov-idea-fig">
                <Delta value={t.marked_return_pct} kind="pct" digits={1} size="lg" arrow />
                <span className="ov-idea-rel mono"><Delta value={t.relative_pts} kind="pts" size="sm" /> ahead or behind the S&P 500</span>
              </div>
            </NavLink>
          </li>
        ))}
      </ul>}
    </Tile>
  )
})
