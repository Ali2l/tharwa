import { STRATEGY_LABEL, STRATEGY_VARS } from '../design/tokens.js'
import './Pill.css'

/** Pill: small rounded tag. tone: 'neutral'|'up'|'down'|'warn'|'hold'|'hunt'|'crypto'. dot adds a status dot; live makes it ping. */
export function Pill({ children, tone = 'neutral', dot = false, live = false, className = '', title, icon }) {
  return (
    <span className={`pill pill--${tone} ${className}`} title={title}>
      {dot && <i className={`pill-dot ${live ? 'is-live' : ''}`} aria-hidden="true" />}
      {icon}
      {children}
    </span>
  )
}

const STATE = {
  running: { tone: 'up', label: 'Running', live: true },
  active: { tone: 'up', label: 'Active', live: true },
  paused: { tone: 'warn', label: 'Paused', live: false },
  waiting: { tone: 'neutral', label: 'Waiting', live: false },
  open: { tone: 'up', label: 'Open', live: false },
  closed: { tone: 'neutral', label: 'Closed', live: false },
  rejected: { tone: 'down', label: 'Rejected', live: false },
  error: { tone: 'down', label: 'Error', live: false },
  off: { tone: 'neutral', label: 'Off', live: false },
}
/** StatePill: a state word with the right colour. state: running|active|paused|waiting|open|closed|rejected|error|off. `label` overrides the word. */
export function StatePill({ state, label, paused = false, className = '' }) {
  const eff = paused && (state === 'running' || state === 'active') ? 'paused' : state
  const s = STATE[eff] ?? { tone: 'neutral', label: String(state), live: false }
  return <Pill tone={s.tone} dot live={s.live} className={className}>{label ?? s.label}</Pill>
}

/** StrategyBadge: glowing dot + name in the strategy's identity colour. size 'sm'|'md'|'lg'; dotOnly hides the name. */
export function StrategyBadge({ strategy, size = 'md', dotOnly = false, className = '' }) {
  return (
    <span className={`sbadge sbadge--${size} ${className}`} style={STRATEGY_VARS[strategy]}>
      <i className="sbadge-dot" aria-hidden="true" />
      {!dotOnly && <span className="sbadge-name">{STRATEGY_LABEL[strategy]}</span>}
    </span>
  )
}

/** Kbd: a key cap, used for shortcut hints. */
export function Kbd({ children }) { return <kbd className="kbd">{children}</kbd> }
