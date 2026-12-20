import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { Tile, TileHeader, DataTable, TableToolbar, Seg, Pill, Delta, EmptyState } from '../../components'
import { finiteNumber } from '../../utils/format.js'
import { money, num, pct, price, signedMoney, tone } from '../../utils/figures.js'
import { asPct, flagLabel, zoneOf } from './derive.js'
import { STATUS, isLeaving, statusOf } from './why.js'

const VIEWS = [{ value: 'all', label: 'All' }, { value: 'up', label: 'Gaining' }, { value: 'down', label: 'Losing' }, { value: 'leaving', label: 'Leaving' }, { value: 'flag', label: 'Flagged' }]

/** Sum of a field, or null when any row lacks it (a partial total is never shown as the total). */
function total(rows, get) {
  let s = 0
  for (const r of rows) { const v = finiteNumber(get(r)); if (v == null) return null; s += v }
  return s
}

/** All Hold positions, sortable: weight, value, profit or loss, rank, return on equity, momentum and flags. */
export const Positions = memo(function Positions({ hold, rules, selected, onSelect, view, setView, scrollKey }) {
  const [filter, setFilter] = useState('')
  const wrap = useRef(null)
  const all = hold.data?.positions ?? []
  const maxW = Math.max(0, ...all.map((p) => finiteNumber(p.weight_pct) ?? 0))
  const shown = useMemo(() => all.filter((p) => {
    if (filter && !String(p.symbol).toLowerCase().includes(filter.toLowerCase().trim())) return false
    if (view === 'up') return finiteNumber(p.pnl) > 0
    if (view === 'down') return finiteNumber(p.pnl) < 0
    if (view === 'flag') return (p.flags?.length ?? 0) > 0
    if (view === 'leaving') return isLeaving(p)
    return true
  }), [all, filter, view])

  // a stock picked on the map: bring its row into view (only when the pick came from elsewhere)
  useEffect(() => {
    if (!scrollKey || !selected) return
    const t = setTimeout(() => wrap.current?.querySelector('tr[aria-selected="true"]')?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 80)
    return () => clearTimeout(t)
  }, [scrollKey]) // eslint-disable-line react-hooks/exhaustive-deps

  const columns = useMemo(() => [
    { key: 'symbol', label: 'Stock', sortable: true, render: (p) => <span className="hold-pos-sym"><i aria-hidden="true" /><b className="mono">{p.symbol}</b></span> },
    { key: 'weight_pct', label: <span title="Its share of everything Hold owns">Share</span>, align: 'right', sortable: true, render: (p) => <span className="hold-bar-cell" style={{ '--w': maxW > 0 ? (finiteNumber(p.weight_pct) ?? 0) / maxW : 0 }}>{finiteNumber(p.weight_pct) == null ? '–' : `${num(p.weight_pct, 2)}%`}</span> },
    { key: 'value', label: 'Value', align: 'right', sortable: true, hideBelow: 520, render: (p) => money(p.value, 0) },
    { key: 'pnl', label: 'Profit or loss', align: 'right', sortable: true, hideBelow: 641, render: (p) => <span className={tone(p.pnl)}>{signedMoney(p.pnl, 0)}</span> },
    { key: 'pnl_pct', label: 'Since bought', align: 'right', sortable: true, render: (p) => <Delta value={p.pnl_pct} kind="pct" digits={1} /> },
    { key: 'plan', label: 'Plan', sortable: true, hideBelow: 520, sortValue: (p) => (statusOf(p) ? ['leaving', 'off_list', 'keep_band', 'keep_top', 'unknown'].indexOf(statusOf(p)) : 9),
      render: (p) => { const k = statusOf(p); return k ? <span className={`hold-st is-${STATUS[k].tone}`} title={STATUS[k].label}><i aria-hidden="true" />{STATUS[k].short}</span> : null } },
    { key: 'rank', label: 'Rank', align: 'right', sortable: true, hideBelow: 768, render: (p) => <RankCell rank={p.rank} rules={rules} /> },
    { key: 'roe', label: <span title="Profit earned on the owners’ money, from company filings">Quality</span>, align: 'right', sortable: true, hideBelow: 900, render: (p) => { const v = asPct(p.roe); return v == null ? <span className="warn">missing</span> : `${num(v, 1)}%` } },
    { key: 'momentum', label: <span title="Price change over the last 12 months, ignoring the latest month">12-month trend</span>, align: 'right', sortable: true, hideBelow: 900, render: (p) => { const v = asPct(p.momentum); return v == null ? <span className="warn">missing</span> : pct(v, 1) } },
    { key: 'last_price', label: 'Price', align: 'right', sortable: true, hideBelow: 1280, render: (p) => price(p.last_price) },
    { key: 'avg_cost', label: 'Cost', align: 'right', sortable: true, hideBelow: 1280, render: (p) => price(p.avg_cost) },
    { key: 'flags', label: 'Flags', hideBelow: 1100, sortValue: (p) => (p.flags?.length ? p.flags.join(',') : null), sortable: true, render: (p) => (p.flags?.length ? <span className="hold-flags">{p.flags.map((f) => <Pill key={f} tone="warn">{flagLabel(f)}</Pill>)}</span> : null) },
  ], [maxW, rules])

  const cost = total(shown, (p) => (finiteNumber(p.quantity) == null || finiteNumber(p.avg_cost) == null ? null : p.quantity * p.avg_cost))
  const pnl = total(shown, (p) => p.pnl)
  const footer = shown.length ? {
    symbol: <span className="hold-foot-label">{shown.length === all.length ? 'All' : 'Shown'} {shown.length}</span>,
    weight_pct: (() => { const w = total(shown, (p) => p.weight_pct); return w == null ? '–' : `${num(w, 1)}%` })(),
    value: money(total(shown, (p) => p.value), 0),
    pnl: <span className={tone(pnl)}>{signedMoney(pnl, 0)}</span>,
    pnl_pct: <Delta value={pnl != null && cost ? (pnl / cost) * 100 : null} kind="pct" digits={1} />,
  } : undefined

  const counts = { up: all.filter((p) => finiteNumber(p.pnl) > 0).length, down: all.filter((p) => finiteNumber(p.pnl) < 0).length, flag: all.filter((p) => p.flags?.length).length, leaving: all.filter(isLeaving).length }
  const failed = hold.error && !hold.data
  return (
    <Tile order={4} strategy="hold" calm label="Hold positions" span={{ base: 12 }} className="hold-pos-tile" id="hold-positions">
      <TileHeader kicker="Every stock" title="Positions" aside={all.length ? <><Pill tone="up">{counts.up} gaining</Pill><Pill tone="down">{counts.down} losing</Pill>{counts.leaving > 0 && <Pill tone="down">{counts.leaving} leaving</Pill>}{counts.flag > 0 && <Pill tone="warn">{counts.flag} flagged</Pill>}</> : null} />
      <div className="hold-pos-body" ref={wrap}>
        {failed ? <EmptyState tone="error" title="Stocks could not load" detail={hold.error.message} action={{ label: 'Try again', onClick: hold.refresh }} />
          : (
            <>
              {all.length > 0 && (
                <TableToolbar filter={filter} onFilter={setFilter} placeholder="Filter stocks" count={shown.length} total={all.length} label="Filter stocks">
                  <Seg label="Show" size="sm" value={view} onChange={setView} options={VIEWS} />
                </TableToolbar>
              )}
              <DataTable caption="Hold positions" columns={columns} rows={shown} rowKey="symbol" dense defaultSort={{ key: 'rank', dir: 'asc' }} stickyFirst pageKey="hold-positions" pageReset={`${filter}|${view}`}
                onRowClick={(r) => onSelect(selected === r.symbol ? null : r.symbol)} selectedKey={selected} loading={!hold.data} footer={footer}
                empty={<EmptyState compact title={all.length ? 'No stocks match' : 'No stocks yet'} action={all.length ? { label: 'Show all', onClick: () => { setFilter(''); setView('all') } } : undefined} />} />
            </>
          )}
      </div>
    </Tile>
  )
})

function RankCell({ rank, rules }) {
  const z = zoneOf(rank, rules)
  return (
    <span className={`hold-rank hold-rank--${z}`}>
      {z === 'keep' && <span className="hold-rank-tag">kept</span>}
      {z === 'out' && <span className="hold-rank-tag is-out">out</span>}
      <span className="mono">{finiteNumber(rank) == null ? '–' : `#${rank}`}</span>
    </span>
  )
}
