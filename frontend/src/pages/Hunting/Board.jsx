import { memo } from 'react'
import { motion } from 'motion/react'
import { NavLink } from 'react-router-dom'
import { Tile, TileHeader, Delta, Chip, Pill, Skeleton, EmptyState } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { dayMonth, num } from '../../utils/figures.js'
import { toPlain } from '../../data/markdown.js'
import { Conviction, Fig, KindPill } from './bits.jsx'
import { GROUPS, STATUS_NOTE, ideaFigures, isEnded, nyDay, picksFor, toDate } from './derive.js'

const EMPTY = { waiting: 'Nothing waiting', open: 'No open ideas', closed: 'Nothing closed yet' }

/** The board: one column per group (Waiting for trigger, Open, Closed). Below 1280 the columns stack and the cards flow in a grid. */
export const Board = memo(function Board({ groups, asOf, loading, error, onRetry, selectedId, play, maxOpen }) {
  return (
    <div className="bento hunt-board" id="hunt-board">
      <div className="hunt-col-stack" style={{ '--c-xl': 6 }}>{GROUPS.slice(0, 2).map((g, gi) => column(g, gi))}</div>
      {column(GROUPS[2], 2)}
    </div>
  )
  /** One column tile. Waiting and Open are stacked on the left, Closed stands on the right, so the three bottoms nearly line up. */
  function column(g, gi) {
        const list = groups?.[g.key] ?? []
        const ended = g.key === 'closed' ? groups?.ended ?? [] : []
        return (
          <Tile key={g.key} id={`hunt-group-${g.key}`} order={3 + gi} strategy="hunt" calm label={g.label} span={{ base: 12, xl: g.key === 'closed' ? 6 : 12 }} className={`hunt-col hunt-col--${g.key}`}>
            <TileHeader kicker="Ideas" title={g.label} aside={<span className={`hunt-col-n mono is-${g.key}`}><i className={`hunt-gmark is-${g.key}`} aria-hidden="true" />{loading || error ? '–' : list.length}{g.key === 'open' && maxOpen != null && !loading && !error ? <span className="hunt-col-max"> of {maxOpen}</span> : null}</span>} />
            <ul className="hunt-cards">
              {loading && [0, 1].map((i) => <li key={i}><Skeleton height={150} radius={16} /></li>)}
              {!loading && error && gi === 0 && <li><EmptyState compact tone="error" title="Ideas could not load" action={{ label: 'Try again', onClick: onRetry }} /></li>}
              {!loading && !error && !list.length && <li className="hunt-cards-empty"><EmptyState compact title={EMPTY[g.key]} /></li>}
              {!loading && !error && list.map((t, i) => <IdeaCard key={t.id} t={t} asOf={asOf} i={i} play={play} selected={String(selectedId) === String(t.id)} />)}
              {!loading && !error && ended.length > 0 && <li className="hunt-cards-sub label">Never traded <span className="mono">{ended.length}</span></li>}
              {!loading && !error && ended.map((t, i) => <IdeaCard key={t.id} t={t} asOf={asOf} i={list.length + i} play={play} selected={String(selectedId) === String(t.id)} />)}
            </ul>
          </Tile>
        )
  }
})

const IdeaCard = memo(function IdeaCard({ t, asOf, i, play, selected }) {
  const still = useStill()
  const f = ideaFigures(t, asOf)
  const p = t.proposal ?? {}
  const picks = picksFor(t)
  const dl = toDate(p.deadline)
  const note = STATUS_NOTE[t.status]
  return (
    <motion.li initial={still ? false : { opacity: 0, y: 14 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 14 }} transition={{ delay: 0.15 + i * 0.07, duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
      <NavLink to={`/hunt/${t.id}`} className={`hunt-card is-${f.group} ${selected ? 'is-selected' : ''}`} id={`idea-${t.id}`}>
        <div className="hunt-card-top">
          <KindPill kind={p.kind} />
          {note && <Pill tone="warn">{note}</Pill>}
          <Conviction value={p.conviction} className="hunt-card-conv" />
        </div>
        <h3 className="hunt-card-title">{p.title ?? 'Untitled idea'}</h3>
        {picks.length > 0 && <div className="hunt-card-picks" aria-label="Picked stocks">{picks.map((s) => <Chip key={s} strategy="hunt">{s}</Chip>)}</div>}

        {f.group === 'waiting' && (
          <>
            {p.trigger && <p className="hunt-card-trigger"><span className="hunt-card-trigger-label">The sign</span>{toPlain(p.trigger)}</p>}
            <dl className="hunt-card-figs">
              <Fig label="Deadline"><span className="mono">{dl ? dayMonth(dl) : '–'}</span></Fig>
              <Fig label="Left"><span className="mono">{f.left == null ? '–' : f.left >= 0 ? `${f.left} days` : 'past'}</span></Fig>
              <Fig label="Scenarios"><span className="mono">{num((p.scenarios ?? []).length, 0)}</span></Fig>
            </dl>
          </>
        )}
        {isEnded(t.status) && (
          <dl className="hunt-card-figs"><Fig label={t.status === 'expired' ? 'Expired' : 'Rejected'}><span className="mono">{nyDay(t.updated_at)}</span></Fig></dl>
        )}
        {f.group !== 'waiting' && !isEnded(t.status) && (
          <div className="hunt-card-foot">
            <div className="hunt-card-result">
              <span className="hunt-fig-label">{f.group === 'open' ? 'So far' : 'Result'}</span>
              <span className="hunt-card-result-row">
                <Delta value={f.result} kind="pct" digits={1} size="lg" arrow />
                <span className="hunt-card-rel"><Delta value={f.rel} kind="pts" size="sm" /> <span>ahead or behind the S&P 500</span></span>
              </span>
            </div>
            <dl className="hunt-card-meta">
              <Fig label="Held"><span className="mono">{f.days == null ? '–' : `${f.days} days`}</span></Fig>
              {f.group === 'open'
                ? <Fig label="Deadline"><span className="mono">{dl ? dayMonth(dl) : '–'}</span></Fig>
                : <Fig label="Closed"><span className="mono">{nyDay(t.closed_at)}</span></Fig>}
            </dl>
            {f.group === 'closed' && f.happened != null && <div className={`hunt-card-verdict ${f.happened ? 'is-yes' : 'is-no'}`}><i aria-hidden="true">{f.happened ? '✓' : '✕'}</i>{f.happened ? 'Scenario happened' : 'Scenario did not happen'}</div>}
          </div>
        )}
      </NavLink>
    </motion.li>
  )
})
