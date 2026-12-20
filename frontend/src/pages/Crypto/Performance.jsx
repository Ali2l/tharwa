import { memo, useMemo, useState } from 'react'
import { motion } from 'motion/react'
import { useStill, useViewportWidth } from '../../hooks/ui.jsx'
import { Tile, TileHeader, Seg, ProChart } from '../../components'
import { tok } from '../../design/tokens.js'
import { finiteNumber } from '../../utils/format.js'
import { dayMonth, num } from '../../utils/figures.js'
import { indexedBasePoint } from '../../data/derive.js'
import { coinOf } from './derive.js'

export const SERIES_DEFS = [
  { key: 'basket', label: 'Coin basket', short: 'Basket', css: '--bench', kind: 'line', dashed: true },
  { key: 'btc', label: 'Bitcoin', short: 'BTC', css: '--ink', kind: 'line', dashed: true },
  { key: 'crypto', label: 'Crypto', short: 'Crypto', css: '--crypto', kind: 'area' },
]
const LEGEND_ORDER = ['crypto', 'btc', 'basket']
export const LOWER = {
  drawdown: { key: 'drawdown', label: 'DROP FROM PEAK  %', style: 'down' },
  basket: { key: 'vsBasket', label: 'CRYPTO MINUS COIN BASKET  pts', style: 'both' },
  btc: { key: 'vsBtc', label: 'CRYPTO MINUS BITCOIN  pts', style: 'both' },
}
const HEIGHT = { base: 340, md: 460 }

/** Crypto against Bitcoin and the coin basket, all indexed to 100, with a lower pane (drop from peak or the gap to either).
    The last run's trades are marked on the line. The hovered day lives here, so the crosshair re-renders only the legend. */
export const Performance = memo(function Performance({ rows, ui, run, runs, play }) {
  const vw = useViewportWidth()
  const { range, setRange, lower, setLower, hidden, toggle, focus, setFocus } = ui
  const [hoverRow, setHoverRow] = useState(null)
  const series = useMemo(() => SERIES_DEFS.map((d) => ({ ...d, color: tok(d.css) })), [])
  const colorOf = Object.fromEntries(series.map((s) => [s.key, s.color]))
  // every daily run is marked; the coin names sit only on the newest one (and not on a phone, where they would crowd the axis)
  const markers = useMemo(() => {
    const dates = new Set(rows.map((r) => r.date))
    const all = (runs?.length ? runs : run ? [run] : []).filter((r) => r?.date && dates.has(r.date))
    const names = (list) => (list ?? []).map((f) => coinOf(f.symbol)).join(' ')
    return all.flatMap((r, i) => {
      const label = i === 0 && vw >= 768
      return [
        ...(r.sells?.length || r.nSell ? [{ time: r.date, kind: 'sell', text: label ? names(r.sells) : '' }] : []),
        ...(r.buys?.length || r.nBuy ? [{ time: r.date, kind: 'buy', text: label ? names(r.buys) : '' }] : []),
      ]
    })
  }, [run, runs, rows, vw])
  const row = hoverRow ?? rows.at(-1)
  return (
    <Tile order={5} label="Crypto performance" strategy="crypto" span={{ base: 12 }} className="crypto-perf">
      <TileHeader kicker={`All lines start at 100 · ${dayMonth(indexedBasePoint(rows)?.date)}`} title="Performance"
        aside={<div className="crypto-perf-controls">
          <Seg label="Lower pane" value={lower} onChange={setLower} options={[{ value: 'drawdown', label: 'Drop from peak' }, { value: 'basket', label: 'Vs basket' }, { value: 'btc', label: 'Vs Bitcoin' }]} />
          <Seg label="Range" value={range} onChange={setRange} options={[{ value: '1W', label: '1W' }, { value: '1M', label: '1M' }, { value: '3M', label: '3M' }]} />
        </div>} />
      <div className="crypto-perf-legend" role="group" aria-label="Chart lines" data-local-keys>
        <span className={`crypto-perf-date mono ${hoverRow ? 'is-hover' : ''}`}>{dayMonth(row.date)}</span>
        {LEGEND_ORDER.map((k) => {
          const d = series.find((s) => s.key === k)
          const v = row[k]
          return (
            <button key={k} type="button" className={`crypto-lg ${hidden[k] ? 'is-off' : ''} ${focus === k ? 'is-focus' : ''}`} aria-pressed={!hidden[k]} aria-label={`${d.label} ${v == null ? 'no data' : num(v, 2)}`} title={`${hidden[k] ? 'Show' : 'Hide'} ${d.label}`}
              onClick={() => toggle(k)} onMouseEnter={() => setFocus(k)} onMouseLeave={() => setFocus(null)} onFocus={() => setFocus(k)} onBlur={() => setFocus(null)}>
              <i className={`crypto-lg-sw ${d.dashed ? 'is-dashed' : ''}`} style={{ '--c': colorOf[k] }} />
              <span className="crypto-lg-label">{d.label}</span><span className="crypto-lg-short" aria-hidden="true">{d.short}</span>
              <span className="crypto-lg-val mono">{v == null ? 'no data' : num(v, 2)}</span>
            </button>
          )
        })}
      </div>
      <ProChart rows={rows} series={series} lower={LOWER[lower]} range={range} hidden={hidden} focus={focus} baseline={100} play={play} onHover={setHoverRow} height={HEIGHT} markers={markers}
        label="Performance chart: Crypto, Bitcoin and the coin basket indexed to 100" />
    </Tile>
  )
})

/**
 * The first daily reading only (day one): every line sits at its 100 baseline and nothing is compared yet. Drawn as a starting
 * line: each series' start dot on the baseline day, its dotted track (dotted = waiting, as on the run dial) up to the next daily
 * run, which records the second reading and starts the chart. A series without a baseline reading shows "–" and no dot.
 */
export const StartLine = memo(function StartLine({ point, runAt, off, play }) {
  const still = useStill()
  const base = { crypto: finiteNumber(point?.value) > 0, btc: finiteNumber(point?.btc_index) > 0, basket: finiteNumber(point?.benchmark_index) > 0 }
  const show = play || still
  const ease = [0.16, 1, 0.3, 1]
  return (
    <Tile order={5} label="Crypto performance" strategy="crypto" span={{ base: 12 }} className="crypto-perf crypto-start">
      <TileHeader kicker={`All lines start at 100 · ${point?.date ? dayMonth(point.date) : '–'}`} title="Performance" />
      <div className="crypto-start-body">
        <ol className="crypto-start-lanes" aria-label={`Crypto, Bitcoin and the coin basket start at 100 on ${point?.date ? dayMonth(point.date) : 'the first day'}; ${off ? 'Crypto is off' : 'the first comparison comes with the next daily run'}`}>
          {LEGEND_ORDER.map((k, i) => {
            const d = SERIES_DEFS.find((s) => s.key === k)
            return (
              <li key={k} className={`crypto-start-lane is-${k} ${base[k] ? '' : 'is-none'}`} style={{ '--c': `var(${d.css})` }}>
                <span className="crypto-start-name"><i className={`crypto-lg-sw ${d.dashed ? 'is-dashed' : ''}`} /><span className="crypto-lg-label">{d.label}</span><span className="crypto-lg-short">{d.short}</span></span>
                <span className="crypto-start-val mono">{base[k] ? num(100, 2) : '–'}</span>
                <span className="crypto-start-track" aria-hidden="true">
                  <motion.i className="crypto-start-rest" initial={still ? false : { scaleX: 0 }} animate={{ scaleX: show ? 1 : 0 }} transition={{ delay: 0.5 + i * 0.12, duration: 1.4, ease }} />
                  {base[k] && <motion.b className="crypto-start-dot" initial={still ? false : { scale: 0, opacity: 0 }} animate={{ scale: show ? 1 : 0, opacity: show ? 1 : 0 }} transition={{ delay: 0.3 + i * 0.12, duration: 0.5, ease }} />}
                </span>
              </li>
            )
          })}
        </ol>
        <motion.div className="crypto-start-next" aria-hidden="true" initial={still ? false : { opacity: 0 }} animate={{ opacity: show ? 1 : 0 }} transition={{ delay: 1.6, duration: 0.6 }}>
          <span className="label">{off ? 'Crypto is off' : 'Next run'}</span>
          {!off && <span className="mono">{runAt ?? '–'} UTC</span>}
        </motion.div>
        <div className="crypto-start-axis mono" aria-hidden="true"><span>{point?.date ? dayMonth(point.date) : '–'}</span></div>
      </div>
    </Tile>
  )
})
