import { memo, useMemo, useState } from 'react'
import { Tile, TileHeader, Seg, ProChart } from '../../components'
import { STRATEGY_LABEL, tok } from '../../design/tokens.js'
import { num, pointLabel } from '../../utils/figures.js'
import { indexedBasePoint } from '../../data/derive.js'
import { emptyKeys } from './model.js'

export const SERIES_DEFS = [
  { key: 'bench', label: 'Halal list', short: 'Halal', css: '--bench', kind: 'line', dashed: true },
  { key: 'hold', label: STRATEGY_LABEL.hold, short: 'Hold', css: '--hold', kind: 'line' },
  { key: 'hunt', label: STRATEGY_LABEL.hunt, short: 'Hunt', css: '--hunt', kind: 'line' },
  { key: 'crypto', label: STRATEGY_LABEL.crypto, short: 'Crypto', css: '--crypto', kind: 'line' },
  { key: 'portfolio', label: 'Portfolio', short: 'Total', css: '--accent', kind: 'area' },
]
const LEGEND_ORDER = ['portfolio', 'hold', 'hunt', 'crypto', 'bench']
const LOWER = {
  drawdown: { key: 'drawdown', label: 'DROP FROM PEAK  %', style: 'down' },
  spread: { key: 'spread', label: 'TOTAL MINUS HALAL LIST  pts', style: 'both' },
}
const LOWER_OPTIONS = [{ value: 'drawdown', label: 'Drop from peak' }, { value: 'spread', label: 'Ahead or behind' }]
const HEIGHT = { base: 360, md: 500 }

/** The main performance chart: portfolio and each strategy indexed to 100 against the benchmark, with a lower pane.
    The hovered day lives here (not on the page), so moving the crosshair re-renders only the legend.
    Rows are daily, or time-stamped market bars before ten closes (no benchmark then). A line with no value anywhere
    (the benchmark in market bars, a strategy that is switched off and never traded) keeps its legend chip, idle:
    a hollow swatch and "–" or "off", and nothing to toggle. `offKeys` lists the strategies switched off. */
export const Performance = memo(function Performance({ rows, ui, play, offKeys = [] }) {
  const { range, setRange, lower, setLower, hidden, toggle, focus, setFocus } = ui
  const [hoverRow, setHoverRow] = useState(null)
  const series = useMemo(() => SERIES_DEFS.map((d) => ({ ...d, color: tok(d.css) })), [])
  const colorOf = Object.fromEntries(series.map((s) => [s.key, s.color]))
  const idle = useMemo(() => emptyKeys(rows, LEGEND_ORDER), [rows])
  // no benchmark in these rows: the spread pane would be empty, so it is not offered
  const noSpread = idle.includes('bench')
  const pane = noSpread ? 'drawdown' : lower
  const row = hoverRow ?? rows.at(-1)
  // market bars since launch: while they span a week or less every range shows the same bars, so the range buttons are left out (as on Hold)
  const timed = typeof rows[0]?.time === 'number'
  const showRanges = !timed || (rows.at(-1).time - rows[0].time) / 86400 > 7
  return (
    <Tile eager={false} order={5} label="Performance" spot="201 211 255" span={{ base: 12 }} className="ov-perf">
      <TileHeader kicker={`All lines start at 100 · ${pointLabel(indexedBasePoint(rows))}`} title="Performance"
        aside={<div className="ov-perf-controls">
          <Seg label="Lower pane" value={pane} onChange={setLower} options={noSpread ? LOWER_OPTIONS.slice(0, 1) : LOWER_OPTIONS} />
          {showRanges && <Seg label="Range" value={range} onChange={setRange} options={[{ value: '1W', label: '1W' }, { value: '1M', label: '1M' }, { value: '3M', label: '3M' }]} />}
        </div>} />
      <div className="ov-perf-legend" role="group" aria-label="Chart lines" data-local-keys>
        <span className={`ov-perf-date mono ${hoverRow ? 'is-hover' : ''}`}>{pointLabel(row)}</span>
        {LEGEND_ORDER.map((k) => {
          const d = series.find((s) => s.key === k)
          if (idle.includes(k)) {
            const word = offKeys.includes(k) ? 'off' : '–'
            return (
              <span key={k} className="ov-lg is-idle" aria-label={`${d.label} ${word === 'off' ? 'switched off' : 'no line yet'}`}>
                <i className={`ov-lg-sw ${d.dashed ? 'is-dashed' : ''}`} style={{ '--c': colorOf[k] }} />
                <span className="ov-lg-label">{d.label}</span><span className="ov-lg-short" aria-hidden="true">{d.short}</span>
                <span className="ov-lg-val mono">{word}</span>
              </span>
            )
          }
          const v = row[k]
          return (
            <button key={k} type="button" className={`ov-lg ${hidden[k] ? 'is-off' : ''} ${focus === k ? 'is-focus' : ''}`} aria-pressed={!hidden[k]} aria-label={`${d.label} ${v == null ? 'no data' : num(v, 2)}`} title={`${hidden[k] ? 'Show' : 'Hide'} ${d.label}`}
              onClick={() => toggle(k)} onMouseEnter={() => setFocus(k)} onMouseLeave={() => setFocus(null)} onFocus={() => setFocus(k)} onBlur={() => setFocus(null)}>
              <i className={`ov-lg-sw ${d.dashed ? 'is-dashed' : ''}`} style={{ '--c': colorOf[k] }} />
              <span className="ov-lg-label">{d.label}</span><span className="ov-lg-short" aria-hidden="true">{d.short}</span>
              <span className="ov-lg-val mono">{v == null ? 'no data' : num(v, 2)}</span>
            </button>
          )
        })}
      </div>
      <ProChart rows={rows} series={series} lower={LOWER[pane]} range={range} hidden={hidden} focus={focus} baseline={100} play={play} onHover={setHoverRow} height={HEIGHT} label="Performance chart: portfolio, each strategy and the halal list, all starting at 100" />
    </Tile>
  )
})
