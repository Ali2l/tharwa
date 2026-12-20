import './PageHeader.css'
/** PageHeader: page title row for the five non-Overview pages. title (display face), meta (pills / small facts), actions (right). */
export function PageHeader({ title, meta, actions, strategy }) {
  return (
    <header className="pagehead">
      <div>
        <h1 className="display pagehead-title" style={strategy ? { color: `var(--${strategy}-ink)` } : undefined}>{title}</h1>
        {meta && <div className="pagehead-meta">{meta}</div>}
      </div>
      {actions && <div className="pagehead-actions">{actions}</div>}
    </header>
  )
}
