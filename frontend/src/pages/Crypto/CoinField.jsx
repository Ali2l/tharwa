import { memo, useMemo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, BigNumber, Pill, Delta, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useMeasure, useStill } from '../../hooks/ui.jsx'
import { money } from '../../utils/figures.js'
import { coinsByRank, moodOf } from './derive.js'

// Trend age uses a square-root scale (labelled 1w, 1m, 3m...): a fresh change stays visible next to a months-long trend. Every bar also prints its days.
const MARKS = [[7, '1w'], [30, '1m'], [91, '3m'], [182, '6m'], [365, '1y']]
const frac = (d, max) => Math.sqrt(Math.max(0, Math.min(d, max)) / max)
const dayText = (d) => (d == null ? '–' : `${d}d`)
const STATE_WORD = { bull: 'Trend up', bear: 'Trend down' }

/** A coin's sentence for screen readers and the inspector. */
function sentence(c) {
  const st = STATE_WORD[c.state] ?? 'No trend data'
  const age = c.days == null ? '' : `, ${c.days} ${c.days === 1 ? 'day' : 'days'} since it changed`
  const rank = c.volume_rank == null ? '' : `, rank ${c.volume_rank} by volume`
  return `${c.sym}${rank}: ${st}${age}${c.held ? ', held' : ', not held'}`
}

/** One coin as a column: trend-up bars rise above the band, trend-down bars hang below it; the band carries the coin, its rank, and the held mark. */
function Column({ c, i, max, focus, onFocus, play, still, tab }) {
  const up = c.state === 'bull', down = c.state === 'bear'
  const f = c.days == null ? null : frac(c.days, max)
  const bar = (dir) => {
    if (f == null) return <span className={`crypto-bar crypto-bar--${dir} is-unknown`} aria-hidden="true" />
    return (
      <motion.span className={`crypto-bar crypto-bar--${dir}`} aria-hidden="true" style={{ '--f': f }}
        initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay: 0.25 + i * 0.045, duration: 0.9, ease: [0.16, 1, 0.3, 1] }} />
    )
  }
  const days = (dir) => (
    <motion.span className={`crypto-bar-days crypto-bar-days--${dir} mono`} style={{ '--f': f ?? 0.16 }} aria-hidden="true"
      initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 0.75 + i * 0.045, duration: 0.4 }}>{dayText(c.days)}</motion.span>
  )
  const on = focus === c.pair
  return (
    <li className={`crypto-col ${up ? 'is-up' : down ? 'is-down' : 'is-none'} ${c.held ? 'is-held' : ''} ${on ? 'is-focus' : ''}`}>
      <button type="button" id={`crypto-coin-${c.sym}`} className="crypto-col-btn" tabIndex={tab ? 0 : -1} aria-label={sentence(c)} aria-pressed={on}
        onPointerEnter={(e) => e.pointerType === 'mouse' && onFocus(c.pair)} onFocus={() => onFocus(c.pair)} onClick={() => onFocus(c.pair)}>
        <span className="crypto-col-zone crypto-col-zone--up">{up && <>{days('up')}{bar('up')}</>}</span>
        <span className="crypto-col-band">
          {c.held && <i className="crypto-col-held" aria-hidden="true" />}
          <b className="crypto-col-sym">{c.sym}</b>
          <span className="crypto-col-rank mono">{c.volume_rank == null ? '–' : `#${c.volume_rank}`}</span>
        </span>
        <span className="crypto-col-zone crypto-col-zone--down">{down && <>{bar('down')}{days('down')}</>}{!up && !down && <span className="crypto-col-none mono" aria-hidden="true">–</span>}</span>
      </button>
    </li>
  )
}

/** Phone: one coin per row, trend-down bars to the left of the centre line, trend-up bars to the right. */
function Row({ c, i, max, focus, onFocus, play, still, tab }) {
  const up = c.state === 'bull', down = c.state === 'bear'
  const f = c.days == null ? null : frac(c.days, max)
  const on = focus === c.pair
  const bar = (dir) => (f == null
    ? <span className={`crypto-hbar crypto-hbar--${dir} is-unknown`} aria-hidden="true" />
    : <motion.span className={`crypto-hbar crypto-hbar--${dir}`} style={{ '--f': f }} aria-hidden="true"
        initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay: 0.2 + i * 0.04, duration: 0.8, ease: [0.16, 1, 0.3, 1] }} />)
  return (
    <li className={`crypto-row ${up ? 'is-up' : down ? 'is-down' : 'is-none'} ${c.held ? 'is-held' : ''} ${on ? 'is-focus' : ''}`}>
      <button type="button" id={`crypto-coin-${c.sym}`} className="crypto-row-btn" tabIndex={tab ? 0 : -1} aria-label={sentence(c)} aria-pressed={on} onFocus={() => onFocus(c.pair)} onClick={() => onFocus(c.pair)}>
        <span className="crypto-row-rank mono">{c.volume_rank == null ? '–' : c.volume_rank}</span>
        <span className="crypto-row-sym">{c.held && <i className="crypto-col-held" aria-hidden="true" />}<b>{c.sym}</b></span>
        <span className="crypto-row-half crypto-row-half--down">{down && bar('down')}</span>
        <span className="crypto-row-half crypto-row-half--up">{up && bar('up')}</span>
        <span className={`crypto-row-days mono ${up ? 'up' : down ? 'down' : ''}`}>{up || down ? `${up ? '▲' : '▼'} ${dayText(c.days)}` : 'no data'}</span>
      </button>
    </li>
  )
}

/** The inspector under the field: the focused coin (the volume leader when nothing is focused). */
function Inspector({ c }) {
  if (!c) return null
  const p = c.position
  return (
    <div className="crypto-insp">
      <span className={`crypto-insp-sym display-tight ${c.held ? 'is-held' : ''}`}>{c.sym}</span>
      <dl className="crypto-insp-list">
        <div><dt>Volume rank</dt><dd className="mono">{c.volume_rank == null ? '–' : `#${c.volume_rank}`}</dd></div>
        <div><dt>Trend</dt><dd className={c.state === 'bull' ? 'up' : c.state === 'bear' ? 'down' : 'flat'}>{c.state === 'bull' ? '▲ Up' : c.state === 'bear' ? '▼ Down' : '–'}</dd></div>
        <div><dt>Since change</dt><dd className="mono">{c.days == null ? '–' : `${c.days} ${c.days === 1 ? 'day' : 'days'}`}</dd></div>
        <div><dt>Held</dt><dd>{c.held ? <span className="crypto-insp-held">Yes</span> : 'No'}</dd></div>
        {c.held && <div><dt>Value</dt><dd className="mono">{money(p?.value)}</dd></div>}
        {c.held && <div><dt>Since bought</dt><dd><Delta value={p?.pnl_pct} kind="pct" digits={1} /></dd></div>}
      </dl>
    </div>
  )
}

/**
 * Market mood, the page's centrepiece: the 20 coins in volume order. Up-trends rise above the band and down-trends hang below it,
 * so the balance of the whole market reads at a glance; bar length is the days since the trend last changed, the band carries
 * the coin, its volume rank and an orange mark when the bot holds it. Hover, focus or tap a coin to inspect it (linked with the slots).
 */
export const CoinField = memo(function CoinField({ universe, positions, loading, status, focus, onFocus, play }) {
  const still = useStill()
  const [ref, { width }] = useMeasure()
  // the bars grow when the field itself scrolls into view (not when the tile's top edge first peeks in)
  const [fieldRef, fieldSeen] = useInViewOnce()
  const grow = play && fieldSeen
  const coins = useMemo(() => coinsByRank(universe, positions), [universe, positions])
  const mood = useMemo(() => moodOf(universe), [universe])
  const maxDays = Math.max(30, ...coins.map((c) => c.days ?? 0))
  const marks = MARKS.filter(([d]) => d <= maxDays)
  const rows = width > 0 && width < 600
  const inspected = coins.find((c) => c.pair === focus) ?? coins[0]
  // one tab stop for the whole field; arrow keys, Home and End move between coins
  const tabPair = inspected?.pair
  const onKeys = (e) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key]
    if (step == null && e.key !== 'Home' && e.key !== 'End') return
    const list = [...e.currentTarget.querySelectorAll('button')]
    const i = list.indexOf(document.activeElement)
    if (i < 0) return
    e.preventDefault()
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? list.length - 1 : Math.max(0, Math.min(list.length - 1, i + step))
    list[next].focus()
  }
  const pills = mood.total ? (
    <>
      {status === 'off' && <Pill tone="neutral">Off</Pill>}
      <Pill tone="crypto" dot>{mood.held} held</Pill>
      {mood.unknown > 0 && <Pill tone="neutral">{mood.unknown} no data</Pill>}
    </>
  ) : null
  return (
    <Tile order={2} strategy="crypto" calm span={{ base: 12 }} label="Market mood" className={`crypto-coins ${status === 'off' ? 'is-off' : ''}`}>
      <TileHeader kicker={mood.total ? `Top ${mood.total} coins · by volume` : 'Coins'} title="Market mood" aside={pills} />
      <div ref={ref} className="crypto-coins-body" onPointerLeave={() => onFocus(null)}>
        {loading && !coins.length ? <Skeleton height={360} radius={18} />
          : !coins.length ? <div className="crypto-coins-empty"><EmptyState compact title="No coins checked yet" detail={status === 'off' ? 'Crypto is off' : undefined} /></div>
          : (
            <>
              <div className="crypto-mood" role="img" aria-label={`${mood.up} of ${mood.total} coins trend up, ${mood.down} trend down${mood.unknown ? `, ${mood.unknown} have no data` : ''}`}>
                <div className="crypto-mood-fig is-up"><BigNumber text={String(mood.up)} size="xl" tone="up" delay={0.3} duration={1.2} /><span className="label">Trend up</span></div>
                <div className="crypto-mood-bar" aria-hidden="true">
                  <motion.i className="is-up" style={{ flexGrow: mood.up }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay: 0.3, duration: 1, ease: [0.16, 1, 0.3, 1] }} />
                  {mood.unknown > 0 && <i className="is-none" style={{ flexGrow: mood.unknown }} />}
                  <motion.i className="is-down" style={{ flexGrow: mood.down }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay: 0.3, duration: 1, ease: [0.16, 1, 0.3, 1] }} />
                </div>
                <div className="crypto-mood-fig is-down"><BigNumber text={String(mood.down)} size="xl" tone="down" delay={0.3} duration={1.2} /><span className="label">Trend down</span></div>
              </div>
              {rows ? (
                <div className="crypto-rows-wrap">
                  <ol className="crypto-rows" aria-label="Coins by volume rank" ref={fieldRef} onKeyDown={onKeys} data-local-keys>
                    {coins.map((c, i) => <Row key={c.pair} c={c} i={i} max={maxDays} focus={focus} onFocus={onFocus} play={grow} still={still} tab={c.pair === tabPair} />)}
                  </ol>
                  {(mood.up === 0 || mood.down === 0) && (
                    <motion.div className="crypto-rows-note" aria-hidden="true" initial={still ? false : { opacity: 0 }} animate={{ opacity: grow ? 1 : 0 }} transition={{ delay: 1.1, duration: 0.6 }}>
                      {mood.down === 0 && <span className="is-down">No coin trending down</span>}
                      {mood.up === 0 && <span className="is-up">No coin trending up</span>}
                    </motion.div>
                  )}
                </div>
              ) : (
                <div className="crypto-sky" ref={fieldRef}>
                  <div className="crypto-sky-grid" aria-hidden="true">
                    {marks.map(([d, l]) => (
                      <span key={d} className="crypto-sky-mark" style={{ '--f': frac(d, maxDays) }}><i /><em className="mono">{l}</em></span>
                    ))}
                    {marks.map(([d, l]) => (
                      <span key={`d${d}`} className="crypto-sky-mark is-down" style={{ '--f': frac(d, maxDays) }}><i /><em className="mono">{l}</em></span>
                    ))}
                  </div>
                  <ol className="crypto-sky-cols" aria-label="Coins by volume rank" style={{ '--n': coins.length }} onKeyDown={onKeys} data-local-keys>
                    {coins.map((c, i) => <Column key={c.pair} c={c} i={i} max={maxDays} focus={focus} onFocus={onFocus} play={grow} still={still} tab={c.pair === tabPair} />)}
                  </ol>
                  {/* a side with no coin at all says so, so an empty half reads as the market's state, not a missing chart */}
                  {[['up', mood.up, '▲ No coin trending up'], ['down', mood.down, '▼ No coin trending down']].map(([k, n, words]) => n === 0 && (
                    <motion.span key={k} className={`crypto-sky-note is-${k}`} aria-hidden="true" initial={still ? false : { opacity: 0 }} animate={{ opacity: grow ? 1 : 0 }} transition={{ delay: 1.1, duration: 0.6 }}>
                      <span>{words}</span>
                    </motion.span>
                  ))}
                </div>
              )}
              <Inspector c={inspected} />
            </>
          )}
      </div>
    </Tile>
  )
})
