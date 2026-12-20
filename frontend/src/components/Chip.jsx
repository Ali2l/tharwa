import { STRATEGY_VARS } from '../design/tokens.js'
import './Blocks.css'

/** Chip: a small mono tag for a symbol or a short code (NVDA, BTC). `strategy` tints it in that strategy's colour; without it, neutral. */
export function Chip({ children, strategy, className = '', title }) {
  return <span className={`chip mono ${className}`} style={strategy ? STRATEGY_VARS[strategy] : undefined} title={title}>{children}</span>
}
