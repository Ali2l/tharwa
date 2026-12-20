import { money, num, pct, pts, signedMoney, tone as toneOf } from '../utils/figures.js'
import './Delta.css'

const ARROW = {
  up: <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true"><path d="M4 1 7.5 6.5h-7Z" fill="currentColor" /></svg>,
  down: <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true"><path d="M4 7 .5 1.5h7Z" fill="currentColor" /></svg>,
}

/**
 * Delta: a signed change, tinted up/down/flat, mono figures, optional arrow.
 * Props: value (number); kind 'pct' (value in % units) | 'pts' | 'money' | 'num'; digits; arrow (bool);
 * invert (a rise is bad, e.g. drop from peak); size 'sm'|'md'|'lg'.
 */
export function Delta({ value, kind = 'pct', digits, arrow = false, invert = false, size = 'md', className = '' }) {
  const t = toneOf(value)
  const shown = invert && t !== 'flat' ? (t === 'up' ? 'down' : 'up') : t
  const text = kind === 'pts' ? pts(value, digits ?? 1)
    : kind === 'money' ? signedMoney(value, digits ?? 2)
    : kind === 'num' ? num(value, digits ?? 2)
    : pct(value, digits ?? 2)
  return (
    <span className={`delta delta--${shown} delta--${size} mono ${className}`}>
      {arrow && ARROW[t]}
      {text}
    </span>
  )
}
