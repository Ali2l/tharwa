import { Pill } from '../../components'
import { CONVICTION_LABEL, CONVICTION_LEVEL, KIND_LABEL } from './derive.js'

/** Conviction as a three-step signal (a level, so no sign) plus the word. */
export function Conviction({ value, word = true, className = '' }) {
  const n = CONVICTION_LEVEL[value] ?? 0
  const label = CONVICTION_LABEL[value] ?? '–'
  return (
    <span className={`hunt-conv hunt-conv--${n} ${className}`} title={`${label} confidence`}>
      <span className="hunt-conv-bars" aria-hidden="true"><i /><i /><i /></span>
      {word ? <span className="hunt-conv-word">{label}</span> : <span className="sr-only">{label} confidence</span>}
    </span>
  )
}

const KIND_GLYPH = {
  enter_now: <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M2 8 8 2M3.5 2H8v4.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  wait_for_trigger: <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="3.6" fill="none" stroke="currentColor" strokeWidth="1.4" /><path d="M5 3v2.2l1.4.9" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>,
}

/** How the idea enters: now, or after a trigger. */
export function KindPill({ kind }) {
  return <Pill tone={kind === 'enter_now' ? 'hunt' : 'neutral'} icon={KIND_GLYPH[kind]} className="hunt-kind">{KIND_LABEL[kind] ?? '–'}</Pill>
}

/** A small mono label above a value (dense figure grids on cards and the drawer). */
export function Fig({ label, children, className = '' }) {
  return (
    <div className={`hunt-fig ${className}`}>
      <dt className="hunt-fig-label">{label}</dt>
      <dd className="hunt-fig-value">{children}</dd>
    </div>
  )
}
