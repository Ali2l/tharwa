import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Seg, Chip, Pill, EmptyState, Pager, usePager } from '../../components'
import { useStill, useViewportWidth } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { pct } from '../../utils/figures.js'
import { filterRows, moveScale, REASONS, weekLabel } from './derive.js'
import { moversModel } from './movers.js'

const EASE = [0.16, 1, 0.3, 1]
const FLAGS = [
  { key: 'idea', label: 'Idea', strategy: 'hunt', hint: 'Hunting had an idea for it' },
  { key: 'hunt', label: 'Hunting', strategy: 'hunt', hint: 'Hunting held it' },
  { key: 'hold', label: 'Hold', strategy: 'hold', hint: 'Hold held it' },
]

/** The reason a big move was not held (or "Held"), as a coloured label; a rejection carries its recorded reason. */
export function Reason({ reason, withDetail = true }) {
  return (
    <span className="rp-why">
      <span className={`rp-reason rp-r--${reason.tone}`}><i aria-hidden="true" />{reason.label}</span>
      {withDetail && reason.detail && <span className="rp-why-detail">{reason.detail}</span>}
    </span>
  )
}

/** One move as a bar from the zero line: solid and glowing when a strategy held the stock, hatched when it did not. */
function MoveBar({ row, scale, delay, play }) {
  const still = useStill()
  const w = row.move == null ? 0 : (Math.min(Math.abs(row.move), scale) / scale) * 50
  return (
    <span className="rp-mbar" aria-hidden="true">
      <i className="rp-mbar-axis" />
      {row.dir && (
        <motion.i className={`rp-mbar-fill is-${row.dir} ${row.held ? 'is-held' : 'is-open'}`}
          style={{ width: `${w}%`, [row.dir === 'up' ? 'left' : 'right']: '50%', originX: row.dir === 'up' ? 0 : 1 }}
          initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay, duration: 0.95, ease: EASE }} />
      )}
    </span>
  )
}

function Flag({ on, strategy, label }) {
  return (
    <span className={`rp-flag ${on ? 'is-on' : ''}`} style={STRATEGY_VARS[strategy]} title={`${label}: ${on ? 'yes' : 'no'}`}>
      <i aria-hidden="true" /><span className="sr-only">{on ? 'yes' : 'no'}</span>
    </span>
  )
}

const moveText = (r) => (r.move == null ? '–' : pct(r.move, 1))

/**
 * The centrepiece: the week's biggest 5-day moves among the stocks the bot may trade, largest first, as a table whose
 * bars form a tornado. Solid bar = a strategy held it; hatched = not held. Reason labels say why a move was not held.
 */
export const MovesBoard = memo(function MovesBoard({ week, rows, tally, filter, onFilter, hot, onHot, huntState, paused }) {
  const still = useStill()
  const vw = useViewportWidth()
  const phone = vw < 900 // one card per move below 900 px: the eight-column table needs the width
  const scale = moveScale(rows)
  const shown = filterRows(rows, filter)
  const pager = usePager('reports-moves', shown.length, `${week?.week_end}|${filter}`)
  const pageRows = shown.slice(pager.start, pager.end)
  const reasonFilter = filter?.startsWith('reason:') ? filter.slice(7) : null
  const mv = moversModel(rows)
  const options = [
    { value: 'all', label: <>All <b className="rp-seg-n">{rows.length}</b></>, hint: 'Every big move' },
    { value: 'missed', label: <>Not owned, rose <b className="rp-seg-n">{mv.notOwnedRose}</b></>, hint: 'The bot did not own it, and it rose' },
    { value: 'caught', label: <>Owned <b className="rp-seg-n">{mv.owned}</b></>, hint: 'The bot held it, or Hunting had an idea for it' },
    { value: 'falls', label: <>Not owned, fell <b className="rp-seg-n">{mv.notOwnedFell}</b></>, hint: 'It fell, and the bot did not own it' },
  ]
  const huntPill = huntState === 'off' ? <Pill tone="neutral" dot>Hunting off</Pill> : huntState === 'paused' ? <Pill tone="warn" dot>Hunting paused</Pill> : paused && huntState === 'active' ? <Pill tone="warn" dot>Bot paused</Pill> : null

  if (!week) {
    return (
      <Tile eager order={1} calm label="Biggest moves" spot="201 211 255" className="rp-board-tile">
        <TileHeader kicker="Weekly report" title="Biggest moves" aside={huntPill} />
        <EmptyState title="No weekly report yet" icon={<span className="rp-empty-glyph">{'↕'}</span>} />
      </Tile>
    )
  }
  const bodyKey = `${week.week_end}|${filter}`
  return (
    <Tile eager order={1} calm label="Biggest moves" spot="201 211 255" className="rp-board-tile">
      <TileHeader kicker={`Week ${weekLabel(week)} · stocks the bot may trade`} title="Biggest moves"
        aside={<>{huntPill}<span className="rp-key" aria-hidden="true"><span className="rp-key-item"><i className="rp-key-sw is-held" />Owned</span><span className="rp-key-item"><i className="rp-key-sw is-open" />Not owned</span></span></>} />
      {rows.length > 0 && (
        <div className="rp-board-bar">
          {/* a reason filter narrows "Missed", so the control keeps a checked option (and its tab stop) */}
          <Seg label="Show moves" value={reasonFilter ? 'missed' : filter} onChange={onFilter} options={options} size="sm" />
          {reasonFilter && (
            <button type="button" className="rp-clear" onClick={() => onFilter('all')} aria-label={`Clear filter: ${REASONS[reasonFilter]?.label ?? reasonFilter}`}>
              <span className={`rp-reason rp-r--${REASONS[reasonFilter]?.tone ?? 'other'}`}><i aria-hidden="true" />{REASONS[reasonFilter]?.label ?? 'Other'}</span><span aria-hidden="true" className="rp-clear-x">{'×'}</span>
            </button>
          )}
          <span className="rp-board-count mono" role="status">{shown.length === rows.length ? `${rows.length} moves` : `${shown.length} of ${rows.length}`}</span>
        </div>
      )}
      {!rows.length ? <EmptyState compact title="No big moves in this report" />
        : !shown.length ? <EmptyState compact title="None this week" action={{ label: 'Show all', onClick: () => onFilter('all') }} />
        : phone ? (
          <ol className="rp-cards" key={bodyKey} aria-label={`Biggest 5-day moves, week of ${weekLabel(week)}`}>
            {pageRows.map((r, i) => (
              <motion.li key={r.key} id={`rp-move-${r.symbol}`} className={`rp-card ${hot === r.symbol ? 'is-hot' : ''}`}
                initial={still ? false : { opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.25 + i * 0.035, duration: 0.4, ease: EASE }}>
                <div className="rp-card-top">
                  <span className="rp-card-rank mono">{r.rank}</span>
                  <Chip>{r.symbol}</Chip>
                  <span className="rp-card-flags">{FLAGS.filter((f) => r[f.key]).map((f) => <span key={f.key} className="rp-tag" style={STRATEGY_VARS[f.strategy]}>{f.label}</span>)}</span>
                  <Reason reason={r.reason} withDetail={false} />
                </div>
                <div className="rp-card-bar"><MoveBar row={r} scale={scale} delay={0.35 + i * 0.035} play /><span className={`rp-move mono ${r.dir ?? 'flat'}`}>{moveText(r)}</span></div>
                {r.reason.detail && <div className="rp-why-detail">{r.reason.detail}</div>}
              </motion.li>
            ))}
            {shown.length < rows.length && <li><button type="button" className="rp-showall" onClick={() => onFilter('all')}>Show all {rows.length} moves</button></li>}
          </ol>
        ) : (
          <div className="rp-table-wrap">
            <table className="rp-table">
              <caption className="sr-only">Biggest 5-day moves among the stocks the bot may trade, week of {weekLabel(week)}, largest first</caption>
              <thead>
                <tr>
                  <th scope="col" className="rp-c-rank is-r">#</th>
                  <th scope="col" className="rp-c-sym">Stock</th>
                  <th scope="col" className="rp-c-bar"><span className="rp-axis mono" aria-hidden="true"><span>{pct(-scale, 0)}</span><span>0</span><span>{pct(scale, 0)}</span></span><span className="sr-only">Move bar</span></th>
                  <th scope="col" className="rp-c-move is-r">5-day move</th>
                  {FLAGS.map((f) => <th key={f.key} scope="col" className="rp-c-flag" title={f.hint}>{f.label}<span className="sr-only">: {f.hint}</span></th>)}
                  <th scope="col" className="rp-c-why">Reason</th>
                </tr>
              </thead>
              <tbody key={bodyKey}>
                {pageRows.map((r, i) => (
                  <motion.tr key={r.key} id={`rp-move-${r.symbol}`} className={`${hot === r.symbol ? 'is-hot' : ''} is-${r.outcome ?? 'flat'}`}
                    onPointerEnter={() => onHot(r.symbol)} onPointerLeave={() => onHot(null)}
                    initial={still ? false : { opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.25 + i * 0.035, duration: 0.45, ease: EASE }}>
                    <td className="rp-c-rank is-r mono">{r.rank}</td>
                    <th scope="row" className="rp-c-sym"><Chip>{r.symbol}</Chip></th>
                    <td className="rp-c-bar"><MoveBar row={r} scale={scale} delay={0.4 + i * 0.035} play /></td>
                    <td className={`rp-c-move is-r mono ${r.dir ?? 'flat'}`}>{moveText(r)}</td>
                    {FLAGS.map((f) => <td key={f.key} className="rp-c-flag"><Flag on={r[f.key]} strategy={f.strategy} label={f.label} /></td>)}
                    <td className="rp-c-why"><Reason reason={r.reason} /></td>
                  </motion.tr>
                ))}
              </tbody>
            </table>
            {shown.length < rows.length && <button type="button" className="rp-showall" onClick={() => onFilter('all')}>Show all {rows.length} moves</button>}
          </div>
        )}
      {shown.length > 0 && <Pager pager={pager} label="moves" />}
    </Tile>
  )
})
