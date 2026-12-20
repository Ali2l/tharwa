import { memo, useMemo, useState } from 'react'
import { Tile, TileHeader, Seg, ProChart, Skeleton, EmptyState } from '../../components'
import { useInViewOnce } from '../../hooks/ui.jsx'
import { tok } from '../../design/tokens.js'
import { dayMonth, money, num, pointLabel, pts } from '../../utils/figures.js'
import { DAILY_MIN } from '../../data/series.js'
import { indexedBasePoint } from '../../data/derive.js'

const SERIES_DEFS = [
  { key: 'bench', label: 'Halal list', short: 'Halal', css: '--bench', kind: 'line', dashed: true },
  { key: 'hold', label: 'Hold', short: 'Hold', css: '--hold', kind: 'area' },
]
const LEGEND = ['hold', 'bench']
const LOWER = {
  drawdown: { key: 'drawdown', label: 'DROP FROM PEAK  %', style: 'down' },
  spread: { key: 'spread', label: 'HOLD MINUS HALAL LIST  pts', style: 'both' },
}
// the same three ranges as the Overview and Crypto charts
export const RANGES = [{ value: '1W', days: 7 }, { value: '1M', days: 30 }, { value: '3M', days: 90 }]
const HEIGHT = { base: 340, md: 460 }

/** Hold against its benchmark, indexed to 100 at the start, with drop from peak (or the difference) underneath.
    The hovered day lives here, so moving the crosshair re-renders only the legend. */
export const HoldChart = memo(function HoldChart({ rows, history, ui }) {
  const { range, setRange, lower, setLower, hidden, toggle } = ui
  const [ref, seen] = useInViewOnce()
  const [hoverRow, setHoverRow] = useState(null)
  const [focus, setFocus] = useState(null)
  const series = useMemo(() => SERIES_DEFS.map((d) => ({ ...d, color: tok(d.css) })), [])
  const colorOf = Object.fromEntries(series.map((s) => [s.key, s.color]))
  // the since-launch (intraday) series is drawn before there are ten daily closes; history failing alone then is not an error
  const failed = history.error && !history.data && !rows?.length
  const row = hoverRow ?? rows?.at(-1)
  // the benchmark is known only at daily closes: until those draw the chart, there is no benchmark line and no difference pane
  const hasBench = !!rows?.some((r) => r.bench != null)
  const timed = typeof rows?.[0]?.time === 'number'
  const spanDays = timed && rows.length > 1 ? (rows.at(-1).time - rows[0].time) / 86400 : null
  const showRanges = !timed || spanDays > RANGES[0].days
  const lowerKey = hasBench ? lower : 'drawdown'
  const legend = hasBench ? LEGEND : LEGEND.filter((k) => k !== 'bench')
  const base = indexedBasePoint(rows)
  return (
    <Tile order={2} strategy="hold" calm label="Hold against the halal list" span={{ base: 12, xl: 8 }} className="hold-perf" id="hold-performance">
      <TileHeader kicker={rows?.length ? `All lines start at 100 · ${timed ? pointLabel(base) : dayMonth(base?.date)}` : 'All lines start at 100'} title="Against the halal list"
        aside={rows?.length && (hasBench || showRanges) ? (
          <div className="hold-perf-controls">
            {hasBench && <Seg label="Lower pane" value={lower} onChange={setLower} options={[{ value: 'drawdown', label: 'Drop from peak' }, { value: 'spread', label: 'Against the halal list' }]} />}
            {showRanges && <Seg label="Range" value={range} onChange={setRange} options={RANGES.map((r) => ({ value: r.value, label: r.value }))} />}
          </div>
        ) : null} />
      <div ref={ref}>
        {failed ? <EmptyState tone="error" title="History could not load" detail={history.error.message} action={{ label: 'Try again', onClick: history.refresh }} />
          : !rows ? <div className="hold-perf-skel"><Skeleton height={460} radius={18} /></div>
          : !rows.length ? <EmptyState title="No history yet" />
          : (
            <>
              <div className="hold-legend" role="group" aria-label="Chart lines" data-local-keys>
                <span className={`hold-legend-date mono ${hoverRow ? 'is-hover' : ''}`}>{pointLabel(row)}</span>
                <span className="hold-legend-value mono">{money(row.value)}</span>
                {legend.map((k) => {
                  const d = series.find((s) => s.key === k)
                  const v = row[k]
                  return (
                    <button key={k} type="button" className={`hold-lg ${hidden[k] ? 'is-off' : ''} ${focus === k ? 'is-focus' : ''}`} aria-pressed={!hidden[k]} aria-label={`${d.label} ${v == null ? 'no data' : num(v, 2)}`} title={`${hidden[k] ? 'Show' : 'Hide'} ${d.label}`}
                      onClick={() => toggle(k)} onMouseEnter={() => setFocus(k)} onMouseLeave={() => setFocus(null)} onFocus={() => setFocus(k)} onBlur={() => setFocus(null)}>
                      <i className={`hold-lg-sw ${d.dashed ? 'is-dashed' : ''}`} style={{ '--c': colorOf[k] }} />
                      <span className="hold-lg-label">{d.label}</span>
                      <span className="hold-lg-val mono">{v == null ? 'no data' : num(v, 2)}</span>
                    </button>
                  )
                })}
                {hasBench
                  ? <span className={`hold-legend-spread mono ${row.spread == null ? 'flat' : row.spread >= 0 ? 'up' : 'down'}`}>{row.spread == null ? '–' : `${pts(row.spread, 2)} ${row.spread >= 0 ? 'ahead' : 'behind'}`}</span>
                  : <span className="hold-legend-spread hold-legend-later mono"><i className="hold-lg-sw is-dashed" style={{ '--c': colorOf.bench }} aria-hidden="true" />Halal list from {DAILY_MIN} daily closes</span>}
              </div>
              <ProChart rows={rows} series={series} lower={LOWER[lowerKey]} range={showRanges ? range : RANGES.at(-1).value} ranges={RANGES} hidden={hidden} focus={focus} baseline={100} play={seen} onHover={setHoverRow} height={HEIGHT}
                label={hasBench ? 'Hold against the halal list, both indexed to 100 at the start' : 'Hold since launch, indexed to 100 at the launch'} />
            </>
          )}
      </div>
    </Tile>
  )
})
