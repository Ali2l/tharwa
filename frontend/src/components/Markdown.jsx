import { useMemo } from 'react'
import { parseMarkdown, prettyHeading, inlineText } from '../data/markdown.js'
import './Markdown.css'

/** Inline nodes as React elements. Text is always a text node: React escapes it, so nothing the model wrote can become markup. */
function Inline({ nodes }) {
  return nodes.map((n, i) => (n.t === 'strong' ? <strong key={i}><Inline nodes={n.c} /></strong> : n.t === 'em' ? <em key={i}><Inline nodes={n.c} /></em>
    : n.t === 'code' ? <code key={i} className="md-code">{n.v}</code> : <span key={i}>{n.v}</span>))
}

/** One parsed block. Headings start at h3 (the page owns h1 and h2). */
export function MdBlock({ b }) {
  if (b.type === 'heading') { const H = b.level <= 2 ? 'h3' : 'h4'; return <H className={`md-h md-h--${b.level <= 2 ? 1 : 2}`}>{prettyHeading(inlineText(b.c))}</H> }
  if (b.type === 'p') return <p className="md-p"><Inline nodes={b.c} /></p>
  if (b.type === 'list') {
    const L = b.ordered ? 'ol' : 'ul'
    return <L className={`md-list ${b.ordered ? 'is-ordered' : ''}`}>{b.items.map((it, i) => <li key={i} className={`md-li md-li--${it.depth}`}><Inline nodes={it.c} /></li>)}</L>
  }
  if (b.type === 'table') {
    return (
      <div className="md-table-wrap" tabIndex={0} role="region" aria-label="Table">
        <table className="md-table">
          <thead><tr>{b.head.map((c, i) => <th key={i} scope="col"><Inline nodes={c} /></th>)}</tr></thead>
          <tbody>{b.rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}><Inline nodes={c} /></td>)}</tr>)}</tbody>
        </table>
      </div>
    )
  }
  if (b.type === 'code') return <pre className="md-pre"><code>{b.v}</code></pre>
  if (b.type === 'hr') return <hr className="md-hr" />
  return null
}

/** Markdown written by a model, drawn as headings, bold text, lists and tables. Pass `source` (text) or `blocks` (already parsed). Safe by construction:
    it builds React elements only, shows links as plain words, ignores images, and prints HTML tags as text. */
export function Markdown({ source, blocks, className = '' }) {
  const list = useMemo(() => blocks ?? parseMarkdown(source), [blocks, source])
  return <div className={`md ${className}`}>{list.map((b, i) => <MdBlock key={i} b={b} />)}</div>
}
