import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, BigNumber, Pill, Delta, EmptyState, Skeleton } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { money } from '../../utils/figures.js'

const EASE = [0.16, 1, 0.3, 1]
// the trend bar uses the same square-root scale as the 20-coin board, so a long trend and a fresh one both stay visible
const frac = (d, max) => (d == null ? 0 : Math.sqrt(Math.max(0, Math.min(d, max)) / max))

/** One followed coin, with room: its name, which way its trend points and for how long, whether Crypto holds it, and the bot's next move. */
const Card = memo(function Card({ c, i, play, focus, onFocus }) {
  const still = useStill()
  const up = c.state === 'bull', down = c.state === 'bear'
  const kind = up ? 'up' : down ? 'down' : 'none'
  const max = Math.max(90, c.days ?? 0)
  const on = focus === c.pair
  return (
    <motion.li className={`crypto-fx-card is-${kind} ${c.held ? 'is-held' : ''} ${on ? 'is-focus' : ''}`} initial={still ? false : { opacity: 0, y: 16 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 16 }} transition={{ delay: 0.15 + i * 0.12, duration: 0.6, ease: EASE }}
      onPointerEnter={(e) => e.pointerType === 'mouse' && onFocus(c.pair)} onPointerLeave={() => onFocus(null)}>
      <div id={`crypto-coin-${c.sym}`} tabIndex={-1} className="crypto-fx-in">
        <header className="crypto-fx-head">
          <div className="crypto-fx-id"><b className="display crypto-fx-sym">{c.sym}</b><span className="crypto-fx-name">{c.name}</span></div>
          <span className={`crypto-fx-trend is-${kind}`}>{up ? '▲ Trend up' : down ? '▼ Trend down' : 'No trend data'}</span>
        </header>
        <div className="crypto-fx-days">
          <p className="crypto-fx-days-text">{c.trend}</p>
          <div className="crypto-fx-track" aria-hidden="true">
            <motion.i className={`is-${kind}`} style={{ width: `${Math.max(c.days == null ? 0 : 4, frac(c.days, max) * 100)}%` }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay: 0.4 + i * 0.12, duration: 1, ease: EASE }} />
          </div>
        </div>
        <div className="crypto-fx-hold">
          {c.held ? (
            <>
              <Pill tone="crypto" dot>Crypto holds it</Pill>
              <span className="crypto-fx-value">{c.position?.value == null ? <span className="crypto-fx-dash">–</span> : <BigNumber text={money(c.position.value)} size="md" delay={0.4 + i * 0.12} duration={1.1} />}</span>
              {c.position?.pnl_pct != null && <span className="crypto-fx-pnl"><Delta value={c.position.pnl_pct} kind="pct" digits={1} arrow /><span className="crypto-fx-since">since bought</span></span>}
            </>
          ) : (
            <><Pill tone="neutral">Not held</Pill><span className="crypto-fx-cash">Its half is in cash.</span></>
          )}
        </div>
        <p className="crypto-fx-next"><span className="label">Next</span>{c.next}</p>
      </div>
    </motion.li>
  )
})

/** The followed coins of a fixed list (up to about five), one generous card each. The 20-coin board is for the top-coins rule. */
export const FixedCoins = memo(function FixedCoins({ cards, rule, loading, status, focus, onFocus, play }) {
  const held = cards.filter((c) => c.held).length
  return (
    <Tile order={2} strategy="crypto" calm span={{ base: 12 }} label="The coins it follows" className={`crypto-fx ${status === 'off' ? 'is-off' : ''}`}>
      <TileHeader kicker={rule.coinsText ? `${rule.coinsText} · each on its own trend` : 'Coins'} title="The coins it follows"
        aside={cards.length ? <>{status === 'off' && <Pill tone="neutral">Off</Pill>}<Pill tone="crypto" dot>{held} held</Pill></> : null} />
      <div className="crypto-fx-body">
        {loading && !cards.length ? <Skeleton height={280} radius={18} />
          : !cards.length ? <div className="crypto-coins-empty"><EmptyState compact title="No coins to follow" detail={status === 'off' ? 'Crypto is off' : undefined} /></div>
          : <ul className="crypto-fx-grid" style={{ '--n': Math.min(cards.length, 3) }}>{cards.map((c, i) => <Card key={c.sym} c={c} i={i} play={play} focus={focus} onFocus={onFocus} />)}</ul>}
      </div>
    </Tile>
  )
})
