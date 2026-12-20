import { memo, useMemo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Pill, Chip, DataTable, BigNumber, EmptyState } from '../../components'
import { useInViewOnce, useNow, useStill, useViewportWidth } from '../../hooks/ui.jsx'
import { dustLine, matchModel, momentWords, moneyModel, ordersModel, staleLine } from '../../data/account.js'
import { money, price, relDay, shares } from '../../utils/figures.js'

const EASE = [0.16, 1, 0.3, 1]
const TICK = <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><path d="m6 13.4 4.8 4.8L20 8" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
const CROSS = <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><path d="M7.5 7.5l11 11M18.5 7.5l-11 11" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" /></svg>
const QUESTION = <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><path d="M9.6 10a3.6 3.6 0 1 1 5.2 3.2c-1.2.7-1.8 1.4-1.8 2.6M13 19.6v.1" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" /></svg>

/** (a) Where the money is: one bar for the whole Alpaca account, the part Crypto uses lit, the part held back for an unconfirmed order hatched. */
function Money({ account, reserved, play }) {
  const still = useStill()
  const m = moneyModel(account, reserved)
  return (
    <section className="crypto-acct-money" aria-label="Where the money is">
      <div className="label">Where the money is</div>
      <div className="crypto-acct-use">
        <span className="crypto-acct-use-label">Crypto uses</span>
        <BigNumber text={money(m.uses, 0)} size="lg" delay={0.3} stagger={0.05} duration={1} currency="raised" />
        <span className="crypto-acct-use-of">of the <b className="mono">{money(m.total, 0)}</b> in this account</span>
      </div>
      <div className="crypto-acct-bar" role="img" aria-label={m.useShare == null ? 'Share of the account used by Crypto is not known' : `Crypto uses ${Math.round(m.useShare * 100)} percent of the account`}>
        <motion.i className="is-use" style={{ width: `${(m.useShare ?? 0) * 100}%` }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay: 0.3, duration: 0.9, ease: EASE }} />
        {m.resShare != null && <motion.i className="is-res" style={{ left: `${(m.useShare ?? 0) * 100}%`, width: `${m.resShare * 100}%` }} initial={still ? false : { opacity: 0 }} animate={{ opacity: play ? 1 : 0 }} transition={{ delay: 1, duration: 0.5 }} />}
      </div>
      <dl className="crypto-acct-legend">
        <div><dt><i className="is-use" aria-hidden="true" />Crypto strategy</dt><dd className="mono">{money(m.uses, 0)}</dd></div>
        <div><dt><i className="is-cash" aria-hidden="true" />Cash in the account</dt><dd className="mono">{money(m.cash, 0)}</dd></div>
        {m.strategyCash != null && <div><dt><i className="is-scash" aria-hidden="true" />Crypto's own cash</dt><dd className="mono">{money(m.strategyCash, 0)}</dd></div>}
        {m.reserved != null && <div className="is-reserved"><dt><i className="is-res" aria-hidden="true" />Reserved for an unconfirmed order</dt><dd className="mono">{money(m.reserved, 0)}</dd></div>}
      </dl>
    </section>
  )
}

/** (b) Do the bot's records match the account: green, red with each difference in plain words, or grey. */
function Match({ match, now }) {
  const m = matchModel(match)
  const when = momentWords(m.checkedAt, now)
  const view = { ok: { cls: 'ok', mark: TICK, head: 'Records match the account', sub: when ? `Checked ${when}` : '' },
    bad: { cls: 'bad', mark: CROSS, head: 'Records differ from the account', sub: when ? `Checked ${when}` : '' },
    unknown: { cls: 'unknown', mark: QUESTION, head: 'Not checked yet', sub: 'The bot compares its records with the account every night.' } }[m.state]
  return (
    <section className={`crypto-acct-match is-${view.cls}`} aria-label="Records against the account">
      <div className="label">Records against the account</div>
      <div className="crypto-acct-match-row" role="status">
        <span className="crypto-acct-match-mark">{view.mark}</span>
        <div><div className="display-tight crypto-acct-match-head">{view.head}</div>{view.sub && <div className="crypto-acct-match-sub mono">{view.sub}</div>}</div>
      </div>
      {m.state === 'bad' && (
        <ul className="crypto-acct-diffs">
          {m.differences.length ? m.differences.map((d) => <li key={d.text}>{d.text}</li>) : <li>The two do not agree, and the bot did not say where.</li>}
        </ul>
      )}
    </section>
  )
}

/** The Alpaca paper account behind Crypto: where the money is, whether the records match, and the recent real orders. Hidden when Crypto is simulated. */
export const Account = memo(function Account({ account, reservedCash }) {
  const now = useNow()
  const [ref, seen] = useInViewOnce('0px')
  const orders = useMemo(() => ordersModel(account?.orders), [account?.orders])
  const dust = dustLine(account?.dust, money)
  const stale = staleLine(account)
  const vw = useViewportWidth()
  const narrow = vw < 560 // a phone: when, side and coin share one cell, so status and value still fit
  const columns = useMemo(() => narrow ? [
    { key: 'coin', label: 'Order', sortable: true, render: (r) => (
      <span className="crypto-acct-order"><span className="crypto-acct-order-top"><Pill tone={r.side === 'buy' ? 'up' : 'down'}>{r.side === 'buy' ? 'Buy' : 'Sell'}</Pill><Chip>{r.coin}</Chip></span><span className="crypto-acct-when mono">{r.at ? relDay(r.at, now) : '–'}</span></span>
    ) },
    { key: 'status', label: 'Status', sortable: true, sortValue: (r) => r.status.label, wrap: true, render: (r) => (
      <span className="crypto-acct-status"><Pill tone={r.status.tone} dot>{r.status.label}</Pill>{r.note && <span className="crypto-acct-note">{r.note}</span>}</span>
    ) },
    { key: 'value', label: 'Value', align: 'right', sortable: true, render: (r) => money(r.value, 2) },
  ] : [
    { key: 'at', label: 'When', sortValue: (r) => r.at?.getTime() ?? 0, sortable: true, mono: true, render: (r) => (r.at ? relDay(r.at, now) : '–') },
    { key: 'side', label: 'Side', sortable: true, render: (r) => <Pill tone={r.side === 'buy' ? 'up' : 'down'}>{r.side === 'buy' ? 'Buy' : 'Sell'}</Pill> },
    { key: 'coin', label: 'Coin', sortable: true, render: (r) => <Chip>{r.coin}</Chip> },
    { key: 'status', label: 'Status', sortable: true, sortValue: (r) => r.status.label, wrap: true, render: (r) => (
      <span className="crypto-acct-status"><Pill tone={r.status.tone} dot>{r.status.label}</Pill>{r.note && <span className="crypto-acct-note">{r.note}</span>}</span>
    ) },
    { key: 'quantity', label: 'Quantity', align: 'right', sortable: true, hideBelow: 700, render: (r) => shares(r.quantity) },
    { key: 'price', label: 'Price', align: 'right', sortable: true, hideBelow: 700, render: (r) => price(r.price) },
    { key: 'value', label: 'Value', align: 'right', sortable: true, render: (r) => money(r.value, 2) },
    { key: 'fee', label: 'Fee', align: 'right', sortable: true, hideBelow: 520, render: (r) => money(r.fee, 2) },
  ], [now, narrow])
  return (
    <Tile order={4} strategy="crypto" calm label="Alpaca account" span={{ base: 12 }} className={`crypto-acct ${account?.stale ? 'is-stale' : ''}`} id="crypto-account">
      <TileHeader kicker="Real orders, practice money" title="Alpaca account" aside={<Pill tone="crypto" dot>Alpaca paper</Pill>} />
      {stale && <div className="crypto-acct-stale" role="status"><svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.6 15 14H1z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" /><path d="M8 6.2v3.6M8 11.7v.2" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" /></svg>{stale}</div>}
      <div className="crypto-acct-body" ref={ref}>
        <div className="crypto-acct-top">
          <Money account={account} reserved={reservedCash} play={seen} />
          <Match match={account?.match} now={now} />
        </div>
        <section className="crypto-acct-orders" aria-label="Recent orders">
          <div className="label">Recent orders</div>
          <DataTable caption="Recent Alpaca orders" columns={columns} rows={orders} rowKey="id" dense pageKey="crypto-orders"
            empty={<EmptyState compact title="No orders yet." detail="Crypto buys when a coin turns up." />} />
        </section>
        {dust && <p className="crypto-acct-dust">{dust}</p>}
      </div>
    </Tile>
  )
})
