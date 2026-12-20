import { Tooltip } from './Tooltip.jsx'
import './Blocks.css'

/**
 * Stat: one figure with a small label above and a mono sub-line below. For dense pages (static digits, not the odometer; use BigNumber for hero figures).
 * Props: label, value (node/text), sub, tone 'up'|'down'|'flat'|undefined, size 'md'|'lg', hint (tooltip text).
 */
export function Stat({ label, value, sub, tone, size = 'md', hint }) {
  const body = (
    <div className={`stat stat--${size}`}>
      <dt className="label stat-label">{label}</dt>
      <dd className={`stat-value display-tight ${tone ?? ''}`}>{value}</dd>
      {sub != null && sub !== '' && <dd className="stat-sub mono">{sub}</dd>}
    </div>
  )
  return hint ? <Tooltip content={hint}>{body}</Tooltip> : body
}

/** StatRow: a row of Stats separated by thin rules; wraps to a grid on narrow widths. items: [{ key?, label, value, sub, tone, hint }]. */
export function StatRow({ items, size = 'md', className = '' }) {
  return <dl className={`statrow ${className}`}>{items.map((it, i) => <Stat key={it.key ?? it.label ?? i} size={size} {...it} />)}</dl>
}

/** KeyValue: label on the left, mono value on the right, one pair per row. items: [{ label, value, tone }]. columns: 1 | 2. */
export function KeyValue({ items, columns = 1, className = '' }) {
  return (
    <dl className={`kv kv--${columns} ${className}`}>
      {items.map((it, i) => <div className="kv-row" key={it.key ?? it.label ?? i}><dt>{it.label}</dt><dd className={`mono ${it.tone ?? ''}`}>{it.value}</dd></div>)}
    </dl>
  )
}
