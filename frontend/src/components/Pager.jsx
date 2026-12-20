import { useCallback, useEffect, useState } from 'react'
import { DEFAULT_SIZE, PAGE_SIZES, normalizeSize, pageModel, readSize, writeSize } from '../data/pager.js'
import { Seg } from './Controls.jsx'
import './Pager.css'

const SIZE_OPTIONS = PAGE_SIZES.map((n) => ({ value: n, label: String(n) }))

/**
 * usePager: the one pager for every table and growing list. `key` names the table (its page size is remembered per key in localStorage),
 * `total` is the number of rows after filtering, `resetKey` sends the table back to page 1 when it changes (a filter, a sort).
 * Returns the page model ({ visible, start, end, from, to, pages, page, ... }) plus setPage and setSize. Slice your rows with
 * `rows.slice(pager.start, pager.end)`; with five rows or fewer `visible` is false and start/end cover every row.
 */
export function usePager(key, total, resetKey) {
  const [size, setSizeState] = useState(() => (key ? readSize(key) : DEFAULT_SIZE))
  const [page, setPage] = useState(0)
  useEffect(() => { setPage(0) }, [resetKey])
  const setSize = useCallback((next) => {
    const n = normalizeSize(next)
    setSizeState(n)
    setPage(0)
    if (key) writeSize(key, n)
  }, [key])
  const model = pageModel({ total, size, page })
  return { ...model, setPage, setSize }
}

/** Pager: "1 to 10 of 25", a page size chooser (5, 10, 50) and previous / next. Draws nothing for five rows or fewer. */
export function Pager({ pager, label = 'rows', className = '' }) {
  if (!pager?.visible) return null
  const go = (delta) => (e) => { e.currentTarget.blur?.(); pager.setPage(pager.page + delta) }
  return (
    <nav className={`pager ${className}`} aria-label="Pages">
      <span className="pager-range mono" role="status">{pager.from} to {pager.to} of {pager.total}</span>
      <div className="pager-controls">
        <span className="pager-size"><span className="label pager-size-label">Rows</span><Seg label={`${label} per page`} size="sm" value={pager.size} onChange={pager.setSize} options={SIZE_OPTIONS} /></span>
        <span className="pager-steps">
          <button type="button" className="pager-btn" aria-label="Previous page" aria-disabled={!pager.hasPrev || undefined} onClick={pager.hasPrev ? go(-1) : undefined}>
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M8.6 2.8 4.4 7l4.2 4.2" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </button>
          <span className="pager-page mono" aria-hidden="true">{pager.page + 1}<i>/</i>{pager.pages}</span>
          <button type="button" className="pager-btn" aria-label="Next page" aria-disabled={!pager.hasNext || undefined} onClick={pager.hasNext ? go(1) : undefined}>
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M5.4 2.8 9.6 7l-4.2 4.2" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </button>
        </span>
      </div>
    </nav>
  )
}
