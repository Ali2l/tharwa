import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Pill, EmptyState, Skeleton, BigNumber } from '../../components'
import { useInViewOnce, useNow, useStill } from '../../hooks/ui.jsx'
import { hhmm, localDay, money, price } from '../../utils/figures.js'
import { fillsTotal, notional, nyDate, rebalanceHistory, rebalanceWhen, shares, weekdayDate } from './derive.js'

/** What the last monthly rebalance did: bought, sold, unfilled, notes, and the earlier rebalances.
    A rebalance that only bought (the opening one) reads as a receipt: the total invested, one bar per stock, every fill. */
export const LastRebalance = memo(function LastRebalance({ hold, activity, nextDate, startedAt }) {
  const [ref, seen] = useInViewOnce()
  const still = useStill()
  const last = hold.data?.last_rebalance
  const bought = last?.bought ?? [], sold = last?.sold ?? [], unfilled = last?.unfilled ?? []
  const inTotal = fillsTotal(bought), outTotal = fillsTotal(sold)
  const both = (inTotal ?? 0) + (outTotal ?? 0)
  const inShare = inTotal != null && outTotal != null && both > 0 ? inTotal / both : null
  // rebalance dates are New York dates: the feed row of the same New York day is this rebalance, the others are earlier ones
  const runs = rebalanceHistory(activity.data)
  const earlier = runs.filter((r) => !last?.date || nyDate(r.at) !== last.date).slice(0, 4)
  const run = last?.date ? runs.find((r) => nyDate(r.at) === last.date) : null
  const opening = bought.length > 0 && !sold.length && !unfilled.length && !earlier.length
  const first = opening && (!startedAt || nyDate(startedAt) === last.date)
  const failed = hold.error && !hold.data
  const enter = (i) => ({ initial: still ? false : { opacity: 0, x: 10 }, animate: { opacity: seen ? 1 : 0, x: seen ? 0 : 10 }, transition: still ? { duration: 0 } : { delay: 0.25 + i * 0.05, duration: 0.45, ease: [0.16, 1, 0.3, 1] } })
  let k = 0
  return (
    <Tile order={3} strategy="hold" label="Last rebalance" span={{ base: 12, xl: 4 }} className={`hold-rb-tile ${opening ? 'is-receipt' : ''}`} id="hold-rebalance">
      <TileHeader kicker={first ? 'First rebalance' : 'Last rebalance'} title={last ? weekdayDate(last.date) : 'None yet'}
        aside={last ? (
          <>
            <Pill tone="up">{bought.length} bought</Pill>
            {!opening && <Pill tone="down">{sold.length} sold</Pill>}
            {unfilled.length > 0 && <Pill tone="warn">{unfilled.length} unfilled</Pill>}
          </>
        ) : null} />
      <div className={`hold-rb-body ${opening ? 'hold-rb-body--receipt' : ''}`} ref={ref}>
        {failed ? <EmptyState compact tone="error" title="Rebalance could not load" action={{ label: 'Try again', onClick: hold.refresh }} />
          : !hold.data ? <Skeleton height={320} radius={16} />
          : !last ? <EmptyState title="No rebalance yet" detail={nextDate ? <NextLine date={nextDate} /> : undefined} />
          : opening ? <Receipt fills={bought} total={inTotal} at={run?.at} seen={seen} />
          : (
            <>
              {inShare != null && (
                <div className="hold-flow" aria-label={`Bought ${money(inTotal)}, sold ${money(outTotal)}`} role="img">
                  <div className="hold-flow-bar">
                    <motion.i className="is-in" style={{ flexGrow: inShare }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: seen ? 1 : 0 }} transition={{ delay: 0.2, duration: 0.9, ease: [0.16, 1, 0.3, 1] }} />
                    <motion.i className="is-out" style={{ flexGrow: 1 - inShare }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: seen ? 1 : 0 }} transition={{ delay: 0.35, duration: 0.9, ease: [0.16, 1, 0.3, 1] }} />
                  </div>
                  <div className="hold-flow-labels mono"><span className="up">Bought {money(inTotal)}</span><span className="down">Sold {money(outTotal)}</span></div>
                </div>
              )}
              <Section title="Bought" count={bought.length}>
                {bought.map((f) => <Fill key={`b${f.symbol}${f.client_order_id ?? ''}`} f={f} side="in" motionProps={enter(k++)} />)}
              </Section>
              <Section title="Sold" count={sold.length}>
                {sold.map((f) => <Fill key={`s${f.symbol}${f.client_order_id ?? ''}`} f={f} side="out" motionProps={enter(k++)} />)}
              </Section>
              {unfilled.length > 0 && (
                <Section title="Unfilled" count={unfilled.length} tone="warn">
                  {unfilled.map((u, i) => (
                    <motion.li key={`u${u.symbol}${i}`} className="hold-fill hold-fill--warn" {...enter(k++)}>
                      <span className="hold-fill-sym mono">{u.symbol ?? '–'}</span>
                      <span className="hold-fill-qty mono">{u.side ?? ''} {shares(u.quantity)}</span>
                      <span className="hold-fill-why">{unfilledWhy(u.reason)}</span>
                    </motion.li>
                  ))}
                </Section>
              )}
              {earlier.length > 0 && (
                <Section title="Earlier" count={earlier.length}>
                  {earlier.map((r) => (
                    <motion.li key={r.at.toISOString()} className="hold-earlier" {...enter(k++)}>
                      <span className="mono hold-earlier-date">{localDay(r.at)}</span><span className="hold-earlier-text">{r.text}</span>
                    </motion.li>
                  ))}
                </Section>
              )}
            </>
          )}
      </div>
    </Tile>
  )
})

/**
 * The opening rebalance as a receipt: what was invested and in how many stocks (with the average stake and the local time the
 * bot recorded it), a strip with one segment per stock sized by its cost, then every fill: shares x average price = cost.
 * A total is shown only when every fill has a quantity and a price (never a partial sum).
 */
function Receipt({ fills, total, at, seen }) {
  const still = useStill()
  const each = total != null && fills.length ? total / fills.length : null
  const ease = [0.16, 1, 0.3, 1]
  return (
    <div className="hold-rcpt">
      <div className="hold-rcpt-top">
        <div className="hold-rcpt-fig">
          <span className="label">Invested</span>
          {total == null ? <span className="hold-rcpt-nil">–</span> : <BigNumber text={money(total)} size="lg" glow delay={0.35} rounds={1} stagger={0.05} duration={1.3} currency="raised" />}
        </div>
        <dl className="hold-rcpt-facts">
          <div><dt>Stocks</dt><dd className="mono">{fills.length}</dd></div>
          <div><dt>Average</dt><dd className="mono">{money(each)}</dd></div>
          {at && <div><dt>Done</dt><dd className="mono">{hhmm(at)}</dd></div>}
        </dl>
      </div>
      <div className="hold-rcpt-strip" aria-hidden="true">
        {fills.map((f, i) => (
          <motion.i key={`${f.symbol}${i}`} title={`${f.symbol} ${money(notional(f))}`} style={{ flexGrow: notional(f) ?? 0 }}
            initial={still ? false : { scaleY: 0, opacity: 0 }} animate={{ scaleY: seen ? 1 : 0, opacity: seen ? 1 : 0 }}
            transition={still ? { duration: 0 } : { delay: 0.3 + i * 0.03, duration: 0.5, ease }} />
        ))}
      </div>
      <ul className="hold-rcpt-list" aria-label={`Bought ${fills.length} stocks`}>
        {fills.map((f, i) => (
          <motion.li key={`${f.symbol}${f.client_order_id ?? i}`} className="hold-fill hold-fill--in"
            initial={still ? false : { opacity: 0, y: 6 }} animate={{ opacity: seen ? 1 : 0, y: seen ? 0 : 6 }}
            transition={still ? { duration: 0 } : { delay: 0.45 + i * 0.03, duration: 0.4, ease }}>
            <span className="hold-fill-sym mono">{f.symbol ?? '–'}</span>
            <span className="hold-fill-qty mono">{shares(f.quantity)} × {price(f.price)}</span>
            <span className="hold-fill-amt mono">{money(notional(f))}</span>
          </motion.li>
        ))}
      </ul>
    </div>
  )
}

function Section({ title, count, tone, children }) {
  return (
    <section className={`hold-rb-sec ${tone ? `is-${tone}` : ''}`}>
      <h3 className="label hold-rb-sec-title">{title}{count ? <span className="mono"> {count}</span> : null}</h3>
      {count ? <ul className="hold-rb-list">{children}</ul> : <div className="hold-rb-none mono">–</div>}
    </section>
  )
}

function Fill({ f, side, motionProps }) {
  const n = notional(f)
  return (
    <motion.li className={`hold-fill hold-fill--${side}`} {...motionProps}>
      <span className="hold-fill-sym mono">{f.symbol ?? '–'}</span>
      <span className="hold-fill-qty mono">{shares(f.quantity)} × {price(f.price)}</span>
      <span className="hold-fill-amt mono">{money(n)}</span>
    </motion.li>
  )
}

/** "Too small to fill", never the program's own sentence. */
function unfilledWhy(reason) {
  if (reason == null || reason === '') return '–'
  return /minimum|notional|below|too small/i.test(String(reason)) ? 'Too small to fill' : 'Not filled'
}

/** The first rebalance is still ahead: when (an unfinished rebalance keeps its past date in the API, so this says overdue and the next session). A leaf with the clock. */
function NextLine({ date }) {
  const now = useNow()
  const w = rebalanceWhen(date, now)
  if (!w) return `Next: ${weekdayDate(date)}`
  return w.state === 'upcoming' ? `First rebalance: ${weekdayDate(date)}` : w.state === 'now' ? 'First rebalance: due now' : `First rebalance: ${weekdayDate(w.at.toISOString())}`
}
