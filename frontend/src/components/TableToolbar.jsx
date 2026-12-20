import { Icon } from './Button.jsx'
import './Blocks.css'

/** TableToolbar: the strip above a table: a filter box, the count, and room for your own controls (Seg, buttons). Single keys never fire while the box has focus.
    Props: filter, onFilter(text), placeholder, count (shown), total, children (right side). */
export function TableToolbar({ filter, onFilter, placeholder = 'Filter', count, total, children, label = 'Filter rows' }) {
  return (
    <div className="tbar">
      {onFilter && (
        <label className="tbar-search"><span className="tbar-icon" aria-hidden="true">{Icon.search}</span>
          <input type="search" value={filter ?? ''} placeholder={placeholder} aria-label={label} onChange={(e) => onFilter(e.target.value)} />
        </label>
      )}
      {count != null && <span className="tbar-count mono" role="status">{total != null && total !== count ? `${count} of ${total}` : count}</span>}
      {children && <div className="tbar-right">{children}</div>}
    </div>
  )
}
