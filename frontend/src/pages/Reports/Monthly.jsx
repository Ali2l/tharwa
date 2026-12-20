import { memo, useEffect, useMemo, useRef } from 'react'
import { comparedWith } from '../../data/glossary.js'
import { Tile, TileHeader, Seg, DataTable, Delta, Pill, StrategyBadge, EmptyState } from '../../components'
import { useInViewOnce, useViewportWidth } from '../../hooks/ui.jsx'
import { pct, pts } from '../../utils/figures.js'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { STRATS } from './derive.js'
import { MonthlyChart, dropText } from './MonthlyChart.jsx'

/** The months picker: the shared segmented control in a strip that scrolls sideways when there are many months. */
function MonthPicker({ months, value, onChange }) {
  const box = useRef(null)
  useEffect(() => {
    const el = box.current?.querySelector('[aria-checked="true"]')
    if (el && box.current) box.current.scrollLeft = el.offsetLeft - box.current.clientWidth / 2 + el.offsetWidth / 2
  }, [value])
  return <div className="rp-scrollseg" ref={box}><Seg label="Month" value={value} onChange={onChange} options={months.map((m) => ({ value: m.key, label: m.short, hint: m.long }))} size="sm" /></div>
}

/** "off" or "paused" beside a strategy name (nothing when it is running): short words, so the table keeps its width. */
function StateNote({ state, paused }) {
  if (state === 'off') return <span className="rp-legend-note">off</span>
  if (state === 'paused' || (paused && state === 'active')) return <span className="rp-legend-note is-warn">paused</span>
  return null
}

/** Every month at a glance: per strategy, one dot per month, filled when it beat its benchmark. Click a dot to choose that month. */
function EveryMonth({ months, current, onMonth }) {
  return (
    <div className="rp-every">
      <div className="label rp-sub">Every month</div>
      <ul className="rp-every-list">
        {STRATS.map((s) => {
          const known = months.filter((m) => m.rows[s]?.rel != null)
          const beat = known.filter((m) => m.rows[s].rel > 0).length
          return (
            <li key={s} className="rp-every-row" style={STRATEGY_VARS[s]}>
              <StrategyBadge strategy={s} size="sm" />
              <span className="rp-every-dots" data-local-keys>
                {months.map((m) => {
                  const rel = m.rows[s]?.rel
                  const st = rel == null ? 'none' : rel > 0 ? 'beat' : 'miss'
                  return <button key={m.key} type="button" tabIndex={-1} className={`rp-every-dot is-${st} ${m.key === current ? 'is-cur' : ''}`} onClick={() => onMonth(m.key)}
                    title={`${m.long}: ${rel == null ? 'nothing to compare yet' : `${pts(rel, 2)} ahead or behind`}`} aria-label={`${m.long}: ${st === 'beat' ? 'beat' : st === 'miss' ? 'behind' : 'unknown'}`} />
                })}
              </span>
              <span className="rp-every-n mono">{known.length ? `${beat} of ${known.length}` : '–'}</span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** Monthly results per strategy against what it is compared with, with the worst drop of the month: grouped bars plus a table for the chosen month. */
export const Monthly = memo(function Monthly({ months, month, onMonth, states, paused }) {
  const [ref, seen] = useInViewOnce()
  const vw = useViewportWidth()
  const columns = useMemo(() => [
    { key: 'name', label: 'Strategy', render: (r) => (
      <span className="rp-mt-name"><StrategyBadge strategy={r.name} /><StateNote state={r.state} paused={paused} /></span>
    ) },
    { key: 'ret', label: 'Return', align: 'right', render: (r) => <Delta value={r.ret} kind="pct" digits={2} /> },
    { key: 'bench', label: 'Compared with', align: 'right', hideBelow: 480, render: (r) => <span className="rp-mt-bench" title={`Compared with ${comparedWith(r.name)}`}>{pct(r.bench, 2)}<small className="rp-bname">{comparedWith(r.name)}</small></span> },
    { key: 'rel', label: <span title="How far ahead of, or behind, what it is compared with">Ahead or behind</span>, align: 'right', render: (r) => <Delta value={r.rel} kind="pts" digits={2} /> },
    { key: 'drop', label: <span title="The biggest fall from a high point during the month">Worst drop</span>, align: 'right', render: (r) => <span className={r.drop >= 0.005 ? 'down' : 'flat'}>{dropText(r.drop)}</span> },
  ], [paused])
  const rows = month ? STRATS.map((name) => ({ name, state: states[name], ...(month.rows[name] ?? { ret: null, bench: null, rel: null, drop: null }) })) : []
  const height = vw <= 640 ? 300 : 360
  return (
    <Tile order={5} label="Monthly results" spot="201 211 255" calm className="rp-monthly-tile">
      <div ref={ref}>
        <TileHeader kicker="Each strategy against what it is compared with" title="Monthly results" aside={months.length > 1 ? <MonthPicker months={months} value={month?.key} onChange={onMonth} /> : null} />
        {!months.length ? <EmptyState title="No monthly results yet" icon={<span className="rp-empty-glyph">{'▥'}</span>} /> : (
          <div className="rp-month-body">
            <div className="rp-month-chartcol">
              <ul className="rp-legend" aria-label="Chart key">
                {STRATS.map((s) => <li key={s}><StrategyBadge strategy={s} size="sm" /><StateNote state={states[s]} paused={paused} /></li>)}
                <li><i className="rp-legend-bench" aria-hidden="true" /><span>Compared with</span></li>
              </ul>
              <MonthlyChart months={months} selected={month?.key} onSelect={onMonth} play={seen} height={height} />
            </div>
            <div className="rp-month-tablecol">
              <div className="rp-month-title">
                <h3 className="display-tight">{month?.long ?? '–'}</h3>
                {month && <Pill tone={month.known && month.beat === month.known ? 'up' : 'neutral'}>{month.known ? `${month.beat} of ${month.known} did better` : 'Nothing to compare yet'}</Pill>}
              </div>
              {vw > 640 ? <DataTable columns={columns} rows={rows} rowKey="name" caption={`Results for ${month?.long ?? 'the month'}`} /> : (
                <ul className="rp-mrows" aria-label={`Results for ${month?.long ?? 'the month'}`}>
                  {rows.map((r) => (
                    <li key={r.name} className="rp-mrow">
                      {columns[0].render(r)}
                      <Delta value={r.ret} kind="pct" digits={2} size="lg" />
                      <span className="rp-mrow-sub mono">
                        <span>Compared with {comparedWith(r.name)} <b className="flat">{pct(r.bench, 2)}</b></span>
                        <span>Ahead or behind <Delta value={r.rel} kind="pts" digits={2} size="sm" /></span>
                        <span>Drop <b className={r.drop >= 0.005 ? 'down' : 'flat'}>{dropText(r.drop)}</b></span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              <EveryMonth months={months} current={month?.key} onMonth={onMonth} />
            </div>
          </div>
        )}
      </div>
    </Tile>
  )
})
