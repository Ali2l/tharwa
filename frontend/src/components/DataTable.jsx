import { useEffect, useMemo, useState } from 'react'
import { useViewportWidth } from '../hooks/ui.jsx'
import { EmptyState, Skeleton } from './Controls.jsx'
import { Pager, usePager } from './Pager.jsx'
import './DataTable.css'

/**
 * DataTable: dense, grid-aligned, sortable, mono figures.
 * Props:
 *  columns [{ key, label, align:'left'|'right', sortable?, mono?, width?, render?(row), sortValue?(row),
 *             hideBelow?: viewport px (column is dropped under that width, so the key columns stay on a phone), wrap?: allow text to wrap }]
 *  pageKey (names the table: adds the shared pager, 5 / 10 / 50 rows, size remembered per key; none for five rows or fewer), pageReset (changes send the table back to page 1; a sort does it too),
 *  rows, rowKey (field name or fn), defaultSort { key, dir:'asc'|'desc' }, onRowClick(row) (Enter or Space activates), dense,
 *  empty (node shown when rows is empty), loading (true shows skeleton rows instead of "nothing here"), maxHeight,
 *  selectedKey (the row to highlight, aria-selected; pair it with a Drawer), stickyFirst (first column stays while scrolling sideways),
 *  footer (object keyed by column key, or a node: a totals row), caption (screen-reader title)
 */
export function DataTable({ columns, rows, rowKey = 'id', defaultSort, onRowClick, dense = false, empty, loading = false, maxHeight, caption, selectedKey, stickyFirst = false, footer, pageKey, pageReset }) {
  const [sort, setSort] = useState(defaultSort ?? null)
  const vw = useViewportWidth()
  const cols = useMemo(() => columns.filter((c) => !c.hideBelow || vw >= c.hideBelow), [columns, vw])
  const sorted = useMemo(() => {
    if (!sort) return rows
    const col = columns.find((c) => c.key === sort.key)
    const val = (r) => (col?.sortValue ? col.sortValue(r) : r[sort.key])
    return [...rows].sort((a, b) => {
      const x = val(a), y = val(b)
      if (x == null && y == null) return 0
      if (x == null) return 1
      if (y == null) return -1
      const c = typeof x === 'string' ? x.localeCompare(y) : x - y
      return sort.dir === 'asc' ? c : -c
    })
  }, [rows, sort, columns])
  const pager = usePager(pageKey ?? null, sorted.length, `${pageReset ?? ''}|${sort?.key}|${sort?.dir}`)
  const paged = Boolean(pageKey) && pager.visible
  const shown = paged ? sorted.slice(pager.start, pager.end) : sorted
  // a row picked elsewhere (the map, the palette) may sit on another page: show that page
  useEffect(() => {
    if (!paged || selectedKey == null) return
    const at = sorted.findIndex((r, i) => (typeof rowKey === 'function' ? rowKey(r) : r[rowKey] ?? i) === selectedKey)
    if (at >= 0 && (at < pager.start || at >= pager.end)) pager.setPage(Math.floor(at / pager.size))
  }, [selectedKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const toggle = (c) => {
    if (!c.sortable) return
    setSort((s) => (s?.key === c.key ? { key: c.key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key: c.key, dir: c.align === 'right' ? 'desc' : 'asc' }))
  }
  const keyOf = (r, i) => (typeof rowKey === 'function' ? rowKey(r) : r[rowKey] ?? i)
  if (loading && !rows.length) {
    return <div className="dt-wrap" aria-busy="true">{[0, 1, 2, 3, 4].map((i) => <div className="dt-skel" key={i}><Skeleton height={dense ? 18 : 22} radius={6} /></div>)}</div>
  }
  if (!rows.length) return empty ?? <EmptyState compact title="Nothing here yet" />
  const activate = (r) => (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onRowClick(r) } }
  return (
    <>
    <div className={`dt-wrap ${stickyFirst ? 'dt-wrap--sticky' : ''}`} style={{ maxHeight }}>
      <table className={`dt ${dense ? 'dt--dense' : ''}`} aria-busy={loading || undefined}>
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead>
          <tr>
            {cols.map((c) => (
              <th key={c.key} scope="col" className={`${c.align === 'right' ? 'is-r' : ''} ${c.sortable ? 'is-sortable' : ''}`} style={{ width: c.width }}
                aria-sort={c.sortable ? (sort?.key === c.key ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none') : undefined}>
                {c.sortable ? (
                  <button type="button" onClick={() => toggle(c)}>
                    {c.label}<span className={`dt-arrow ${sort?.key === c.key ? 'on' : ''}`} aria-hidden="true">{sort?.key === c.key && sort.dir === 'asc' ? '▲' : '▼'}</span>
                  </button>
                ) : c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((r, i) => {
            const k = keyOf(r, i)
            const on = selectedKey != null && selectedKey === k
            return (
              <tr key={k} className={`${onRowClick ? 'is-click' : ''} ${on ? 'is-selected' : ''}`} aria-selected={selectedKey != null ? on : undefined} onClick={onRowClick ? () => onRowClick(r) : undefined}
                tabIndex={onRowClick ? 0 : undefined} onKeyDown={onRowClick ? activate(r) : undefined}>
                {cols.map((c) => (
                  <td key={c.key} className={`${c.align === 'right' ? 'is-r' : ''} ${c.mono !== false && c.align === 'right' ? 'mono' : ''} ${c.mono ? 'mono' : ''} ${c.wrap ? 'is-wrap' : ''}`}>
                    {c.render ? c.render(r) : r[c.key]}
                  </td>
                ))}
              </tr>
            )
          })}
        </tbody>
        {footer && (
          <tfoot>
            {footer && typeof footer === 'object' && !('$$typeof' in footer)
              ? <tr>{cols.map((c) => <td key={c.key} className={`${c.align === 'right' ? 'is-r mono' : ''}`}>{footer[c.key]}</td>)}</tr>
              : <tr><td colSpan={cols.length}>{footer}</td></tr>}
          </tfoot>
        )}
      </table>
    </div>
    {pageKey && <Pager pager={pager} />}
    </>
  )
}
