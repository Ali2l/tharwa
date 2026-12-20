import { memo, useMemo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, BigNumber, Pill, Chip, EmptyState, Skeleton } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { finiteNumber } from '../../utils/format.js'
import { dayMonth, money, num, price, qty } from '../../utils/figures.js'
import { coinOf, fillValue, groupReasons, leftOutGroups, noTurnUp, reasonWords, runLate } from './derive.js'

/** "Today" / "Yesterday" / "3 days ago" between two YYYY-MM-DD calendar days (UTC). */
function whenWord(day, asOf) {
  if (!day || !asOf) return null
  const a = Date.parse(`${day}T00:00:00Z`), b = Date.parse(`${String(asOf).slice(0, 10)}T00:00:00Z`)
  if (!Number.isFinite(a) || !Number.isFinite(b)) return null
  const n = Math.round((b - a) / 86_400_000)
  return n === 0 ? 'Today' : n === 1 ? 'Yesterday' : n > 1 ? `${n} days ago` : null
}

function Fig({ label, value, tone, delay }) {
  return (
    <div className={`crypto-run-fig ${tone ? `is-${tone}` : ''}`}>
      <dt className="label">{label}</dt>
      <dd><BigNumber text={value} size="md" tone={tone === 'up' || tone === 'down' ? tone : undefined} delay={delay} duration={1} /></dd>
    </div>
  )
}

/** Coins left out of the list before the rule ran, by the bot's own categories: a thin share bar, then each reason with its count
    and the example coins the bot named for it. */
function LeftOut({ groups, total, play, still }) {
  const sum = groups.reduce((s, g) => s + g.count, 0) || 1
  return (
    <div className="crypto-left">
      <div className="crypto-left-bar" aria-hidden="true">
        {groups.map((g, i) => (
          <motion.i key={g.key} style={{ flexGrow: g.count, '--o': 0.55 - i * 0.12 }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }}
            transition={{ delay: 0.5 + i * 0.08, duration: 0.8, ease: [0.16, 1, 0.3, 1] }} />
        ))}
      </div>
      <ul className="crypto-left-list" aria-label={`${total ?? sum} coins left out of the list`}>
        {groups.map((g, i) => (
          <li key={g.key} style={{ '--o': 0.55 - i * 0.12 }}>
            <i className="crypto-left-key" aria-hidden="true" />
            <span className="crypto-left-why">{g.words}</span>
            <span className="crypto-left-n mono">{num(g.count, 0)}</span>
            <span className="crypto-left-coins">{g.coins.map((c) => <Chip key={c}>{c}</Chip>)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** The last daily run: when, how it ended, what it bought and sold, which coins it skipped and why (plain words), and its attempts. */
export const LastRun = memo(function LastRun({ run, runs, loading, coins, asOf, runAt, pool, cfg, off, play, fixed = false }) {
  const still = useStill()
  const skipped = useMemo(() => groupReasons(run?.skipped), [run])
  const leftOut = run?.universe_skipped
  const leftGroups = useMemo(() => groupReasons(leftOut?.examples), [leftOut])
  const leftCats = useMemo(() => leftOutGroups(leftOut, pool), [leftOut, pool])
  const trades = useMemo(() => [
    ...(run?.buys ?? []).map((f) => ({ ...f, side: 'buy' })),
    ...(run?.sells ?? []).map((f) => ({ ...f, side: 'sell' })),
  ], [run])
  const earlier = useMemo(() => (runs ?? []).filter((r) => r.date !== run?.date).slice(0, 5), [runs, run])
  const nSkipped = Object.keys(run?.skipped ?? {}).length
  const attempts = finiteNumber(run?.attempts)
  const when = whenWord(run?.date, asOf)
  const aborted = run?.aborted_reason
  // today's run (and its retries) should be done by now but is not recorded: say so instead of a calm 'Done' on yesterday's run
  const late = !off && runLate(run, asOf ? new Date(asOf) : null, cfg)
  return (
    <Tile order={4} strategy="crypto" span={{ base: 12, xl: 5 }} label="Last daily run" className="crypto-last">
      <TileHeader kicker={when ? `Last daily run · ${when}` : 'Last daily run'} title={run?.date ? dayMonth(run.date) : 'No run yet'}
        aside={run ? late ? <Pill tone="warn" dot>Today’s run not recorded</Pill> : aborted ? <Pill tone="down" dot>Stopped</Pill> : <Pill tone="up" dot>Done</Pill> : null} />
      {loading && !run ? <div className="crypto-last-body"><Skeleton height={220} radius={14} /></div>
        : !run ? <div className="crypto-last-body crypto-last-body--empty"><EmptyState compact title={off ? 'Crypto is off' : 'Nothing bought or sold yet'} detail={off || !runAt ? undefined : `First run after ${runAt} UTC`} /></div>
        : (
          <div className="crypto-last-body">
            {aborted && <div className="crypto-last-abort" role="status"><b>Stopped</b><span>{reasonWords(aborted)}</span></div>}
            <dl className="crypto-run-figs">
              <Fig label="Coins" value={String(coins ?? '–')} delay={0.3} />
              <Fig label="Bought" value={String(run.buys?.length ?? 0)} tone={run.buys?.length ? 'up' : null} delay={0.38} />
              <Fig label="Sold" value={String(run.sells?.length ?? 0)} tone={run.sells?.length ? 'down' : null} delay={0.46} />
              <Fig label="Skipped" value={String(nSkipped)} delay={0.54} />
            </dl>
            <div className="crypto-last-sec">
              <div className="label crypto-last-cap">Trades</div>
              {trades.length ? (
                <ul className="crypto-trades">
                  {trades.map((t, i) => (
                    <motion.li key={t.client_order_id ?? `${t.side}-${t.symbol}-${i}`} className={`crypto-trade is-${t.side}`}
                      initial={still ? false : { opacity: 0, x: -10 }} animate={{ opacity: play ? 1 : 0, x: play ? 0 : -10 }} transition={{ delay: 0.4 + i * 0.08, duration: 0.45 }}>
                      <span className="crypto-trade-side">{t.side === 'buy' ? '▲ Bought' : '▼ Sold'}</span>
                      <b className="crypto-trade-sym">{coinOf(t.symbol)}</b>
                      <span className="crypto-trade-qty mono">{qty(t.quantity)}</span>
                      <span className="crypto-trade-px mono">@ {price(t.price)}</span>
                      <span className="crypto-trade-val mono">{money(fillValue(t), 0)}</span>
                    </motion.li>
                  ))}
                </ul>
              ) : <div className="crypto-last-none">No trades{noTurnUp(run) && <span className="crypto-last-why"> · {fixed ? 'no trend changed' : 'no coin turned up'}</span>}</div>}
            </div>
            {/* nothing skipped: the Skipped figure above already says 0, so no empty section repeats it */}
            {skipped.length > 0 && (
              <div className="crypto-last-sec">
                <div className="label crypto-last-cap">Skipped</div>
                <ul className="crypto-skips">
                  {skipped.map((g) => (
                    <li key={g.words} className="crypto-skip">
                      <span className="crypto-skip-why">{g.words}</span>
                      <span className="crypto-skip-coins">{g.coins.map((c) => <Chip key={c}>{c}</Chip>)}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {earlier.length > 0 && (
              <div className="crypto-last-sec">
                <div className="label crypto-last-cap">Earlier runs</div>
                <ul className="crypto-earlier">
                  {earlier.map((r) => (
                    <li key={r.date}>
                      <span className="mono crypto-earlier-date">{dayMonth(r.date)}</span>
                      <span className="crypto-earlier-text">
                        {(r.buys ?? []).map((f) => <span key={`b${f.symbol}`} className="up mono">▲ {coinOf(f.symbol)}</span>)}
                        {(r.sells ?? []).map((f) => <span key={`s${f.symbol}`} className="down mono">▼ {coinOf(f.symbol)}</span>)}
                        {!r.buys?.length && r.nBuy > 0 && <span className="up mono">▲ {r.nBuy} bought</span>}
                        {!r.sells?.length && r.nSell > 0 && <span className="down mono">▼ {r.nSell} sold</span>}
                        {!(r.buys?.length || r.sells?.length || r.nBuy || r.nSell) && <span className="crypto-last-none">No trades</span>}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <dl className="crypto-last-foot">
              {/* a retry happens only after a stopped attempt: 'Done on try 2' says the second one finished it */}
              <div><dt>Attempts</dt><dd className="mono">{attempts == null ? '–' : attempts > 1 && !aborted ? `Done on try ${attempts}` : attempts}</dd></div>
              {!fixed && <div><dt>Left out of the list</dt><dd className="mono">{leftOut == null ? '–' : finiteNumber(leftOut.count) ?? '–'}</dd></div>}
              {!fixed && !leftCats?.length && leftGroups.map((g) => <div key={g.words} className="crypto-last-left"><dt>{g.words}</dt><dd>{g.coins.map((c) => <Chip key={c}>{c}</Chip>)}</dd></div>)}
            </dl>
            {!fixed && leftCats?.length > 0 && <LeftOut groups={leftCats} total={finiteNumber(leftOut?.count)} play={play} still={still} />}
          </div>
        )}
    </Tile>
  )
})
