import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, Pill, Button } from '../../components'
import { useNow, useStill } from '../../hooks/ui.jsx'
import { CommandLine } from '../../components/CommandHint.jsx'
import { askedText, isUrgent } from '../../data/console.js'
import { doneCommand } from '../../data/telegramCommands.js'

/** "asked 2 hours ago", ticking on the page clock. A leaf: only this re-renders. */
function Age({ at }) {
  const now = useNow()
  return <span className="needs-age mono">{askedText(at, now)}</span>
}

/** The tick that draws itself when a request is marked done. */
function Burst({ still }) {
  return (
    <motion.div className="needs-burst" initial={still ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.2 }} role="status">
      <motion.span className="needs-burst-ring" initial={still ? false : { scale: 0.4, opacity: 0.9 }} animate={{ scale: 2.4, opacity: 0 }} transition={{ duration: 1, ease: [0.16, 1, 0.3, 1] }} />
      <svg width="76" height="76" viewBox="0 0 76 76" aria-hidden="true">
        <motion.circle cx="38" cy="38" r="31" fill="none" stroke="var(--up)" strokeWidth="3" strokeLinecap="round" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 0.5, ease: [0.65, 0, 0.35, 1] }} />
        <motion.path d="M24 39.5 34 49 53 28" fill="none" stroke="var(--up)" strokeWidth="4.5" strokeLinecap="round" strokeLinejoin="round" initial={still ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ delay: 0.3, duration: 0.45, ease: [0.65, 0, 0.35, 1] }} />
      </svg>
      <motion.span className="needs-burst-word display-tight" initial={still ? false : { opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.55, duration: 0.4 }}>Done</motion.span>
    </motion.div>
  )
}

/** One thing only the owner can do: what it is, the steps, how long ago it was asked, and the button that says it is done. */
export const Card = memo(function Card({ row, order, done, busy, isCopy, hint, onDone }) {
  const still = useStill()
  const urgent = isUrgent(row)
  const steps = Array.isArray(row.steps) ? row.steps : []
  const tg = doneCommand(row.id)
  return (
    <Tile eager order={order} calm label={row.title} className={`needs-card ${urgent ? 'is-urgent' : ''} ${done ? 'is-done' : ''}`} spot={urgent ? 'var(--warn-rgb)' : undefined}>
      <div className="needs-card-top">
        {urgent ? <Pill tone="warn" dot live className="needs-urgent">Urgent</Pill> : <span className="label needs-kicker">Needs you</span>}
        <Age at={row.created_at} />
      </div>
      <h2 className="display-tight needs-title">{row.title}</h2>
      {row.detail && <p className="needs-detail">{row.detail}</p>}
      {steps.length > 0 && (
        <ol className="needs-steps" aria-label="Steps">
          {steps.map((s, i) => <li key={i}><span className="needs-step-n mono" aria-hidden="true">{i + 1}</span><span className="needs-step-t">{s}</span></li>)}
        </ol>
      )}
      {isCopy && tg ? (
        <div className="needs-actions needs-tg">
          <span className="needs-tg-lead">Mark done in Telegram:</span>
          <CommandLine command={tg} />
        </div>
      ) : (
        <div className="needs-actions">
          <Button variant={urgent ? 'warn' : 'solid'} className="needs-done-btn" aria-disabled={isCopy || busy || done || undefined} title={isCopy ? hint : undefined}
            aria-label={`Mark done: ${row.title}`} onClick={() => onDone(row)}>{busy ? 'Saving…' : 'Mark done'}</Button>
          {isCopy && <span className="needs-copy-note">{hint}</span>}
        </div>
      )}
      {done && <Burst still={still} />}
    </Tile>
  )
})
