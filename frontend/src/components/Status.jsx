import { motion } from 'motion/react'
import { useStill } from '../hooks/ui.jsx'
import { STRATEGY_VARS } from '../design/tokens.js'
import { hhmm, relDay } from '../utils/figures.js'
import { plainWords } from '../data/derive.js'
import { EmptyState } from './Controls.jsx'
import './Blocks.css'

/** StatusGrid: a grid of health checks. items [{ key, label, ok (true|false|null = unknown), detail? }]. Shows a glowing dot plus the words OK / Problem / Unknown, never colour alone. */
export function StatusGrid({ items, columns }) {
  return (
    <ul className="sgrid" style={columns ? { '--cols': columns } : undefined}>
      {items.map((it) => {
        const st = it.ok === true ? 'ok' : it.ok === false ? 'bad' : 'unknown'
        return (
          <li key={it.key ?? it.label} className={`sgrid-item sgrid-item--${st}`}>
            <i className="sgrid-dot" aria-hidden="true" />
            <span className="sgrid-label">{it.label}</span>
            <span className="sgrid-state">{st === 'ok' ? 'OK' : st === 'bad' ? 'Problem' : 'Unknown'}</span>
            {it.detail && <span className="sgrid-detail mono">{it.detail}</span>}
          </li>
        )
      })}
    </ul>
  )
}

/**
 * Timeline: a vertical rail of events (an idea's life: opened, reviewed, triggered, closed). Newest first by default.
 * Props: items [{ id, at (Date), title, detail?, tone? 'up'|'down'|'warn' (wins over strategy), strategy? }], now (Date, for Today/Yesterday), play.
 */
export function Timeline({ items, now, play = true }) {
  const still = useStill()
  if (!items?.length) return <EmptyState compact title="No events yet" />
  return (
    <ol className="timeline">
      {items.map((it, i) => (
        <motion.li key={it.id ?? i} className={`timeline-item ${it.tone ? `is-${it.tone}` : ''}`} style={it.strategy && !it.tone ? STRATEGY_VARS[it.strategy] : undefined}
          initial={still ? false : { opacity: 0, x: -10 }} animate={{ opacity: play ? 1 : 0, x: play ? 0 : -10 }} transition={{ delay: 0.1 + i * 0.07, duration: 0.45, ease: [0.16, 1, 0.3, 1] }}>
          <i className="timeline-dot" aria-hidden="true" />
          <time className="timeline-time mono" dateTime={it.at.toISOString()}>{now ? relDay(it.at, now) : hhmm(it.at)}</time>
          <div className="timeline-title">{plainWords(it.title)}</div>
          {it.detail && <div className="timeline-detail">{plainWords(it.detail)}</div>}
        </motion.li>
      ))}
    </ol>
  )
}
