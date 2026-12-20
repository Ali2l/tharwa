import { memo, useId, useMemo, useState } from 'react'
import { NavLink } from 'react-router-dom'
import { AnimatePresence, motion } from 'motion/react'
import { Tile, TileHeader, Pill, Delta, EmptyState, Skeleton } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { contextLine, moverList, moversModel } from './movers.js'
import { moveRows, weekLabel } from './derive.js'
import './movers.css'

const EASE = [0.16, 1, 0.3, 1]
const FIGS = [
  { key: 'owned', tone: 'owned', label: 'Owned', hint: 'The bot held it, or Hunting had an idea for it.' },
  { key: 'notOwnedRose', tone: 'rose', label: 'Not owned, rose', hint: 'The bot did not own it, so this move was missed.' },
  { key: 'notOwnedFell', tone: 'fell', label: 'Not owned, fell', hint: 'Not owning these was the right call.' },
]

/**
 * "The week's biggest movers": one block, shared by Reports and Hunting. It says what it is, gives three plain numbers (owned, not owned and
 * rose, not owned and fell), splits the missed ones by reason, says how often the analyst ran, and keeps the full list behind "All moves".
 * Props: report (the weekly report), loading, error, onRetry; onReason(filterValue) makes the reason rows buttons (Reports); linkTo shows a link to the full report (Hunting).
 */
export const Movers = memo(function Movers({ report, loading, error, onRetry, onReason, activeReason, linkTo, className = '', id, order = 0 }) {
  const still = useStill()
  const [open, setOpen] = useState(false)
  const listId = useId()
  const rows = useMemo(() => moveRows(report), [report])
  const model = useMemo(() => moversModel(rows), [rows])
  const list = useMemo(() => moverList(rows), [rows])
  const context = contextLine(report?.judge_runs)
  const maxWhy = Math.max(1, ...model.reasons.map((r) => r.count))
  return (
    <Tile id={id} eager order={order} strategy="hunt" calm label="The week’s biggest movers" span={{ base: 12 }} className={`mv ${className}`}>
      <TileHeader kicker="A check on Hunting" title="The week’s biggest movers"
        aside={<>{report && <Pill tone="neutral">Week {weekLabel(report)}</Pill>}{linkTo && <NavLink to={linkTo} className="ov-more-link">Full report {'→'}</NavLink>}</>} />
      <p className="mv-what">The 20 stocks on Hunting’s list that moved most this week, and whether the bot owned them.</p>
      {error && !report ? <EmptyState compact tone="error" title="The weekly report could not load" action={{ label: 'Try again', onClick: onRetry }} />
        : loading && !report ? <Skeleton height={120} radius={14} />
        : !rows.length ? <EmptyState compact title="No weekly report yet" />
        : (
          <>
            <dl className="mv-figs">
              {FIGS.map((f, i) => (
                <motion.div key={f.key} className={`mv-fig is-${f.tone}`} initial={still ? false : { opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.1 + i * 0.08, duration: 0.5, ease: EASE }}>
                  <dd className="display-tight mv-fig-n">{model[f.key]}</dd>
                  <dt className="mv-fig-label">{f.label}</dt>
                  <dd className="mv-fig-hint">{f.hint}</dd>
                </motion.div>
              ))}
            </dl>
            {model.reasons.length > 0 && (
              <div className="mv-why" role="group" aria-label="Why the risers were not owned">
                <div className="label">The {model.notOwnedRose} that rose and were not owned</div>
                <ul>
                  {model.reasons.map((r) => {
                    const body = (
                      <>
                        <span className="mv-why-label">{r.label}</span>
                        <span className="mv-why-track" aria-hidden="true"><i style={{ width: `${(r.count / maxWhy) * 100}%` }} /></span>
                        <span className="mv-why-n mono">{r.count}</span>
                      </>
                    )
                    const filter = `reason:${r.key}`
                    return <li key={r.key}>{onReason
                      ? <button type="button" className={`mv-why-row ${activeReason === filter ? 'is-on' : ''}`} aria-pressed={activeReason === filter} onClick={() => onReason(activeReason === filter ? 'all' : filter)}>{body}</button>
                      : <div className="mv-why-row">{body}</div>}</li>
                  })}
                </ul>
              </div>
            )}
            {context && <p className="mv-context">{context}</p>}
            <p className="mv-note">Catching the week’s biggest movers is not the goal: most are one-off jumps on news. This check is here to show if the analyst keeps overlooking the same kind of move.</p>
            <button type="button" className="mv-all" aria-expanded={open} aria-controls={listId} onClick={() => setOpen((o) => !o)}>
              All moves <span className="mono mv-all-n">{list.length}</span>
              <svg className="mv-all-chev" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="m2.6 4.4 3.4 3.4 3.4-3.4" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
            </button>
            <AnimatePresence initial={false}>
              {open && (
                <motion.div id={listId} className="mv-list-wrap" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={{ duration: still ? 0 : 0.35, ease: EASE }}>
                  <ul className="mv-list">
                    {list.map((r) => (
                      <li key={r.key} className={`mv-row is-${r.tone}`}>
                        <span className="mv-row-sym mono">{r.symbol}</span>
                        <span className="mv-row-move"><Delta value={r.move} kind="pct" digits={1} /></span>
                        <span className="mv-row-why"><i aria-hidden="true" />{r.words}</span>
                      </li>
                    ))}
                  </ul>
                </motion.div>
              )}
            </AnimatePresence>
          </>
        )}
    </Tile>
  )
})
