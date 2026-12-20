import { useMemo, useState } from 'react'
import { useShellData } from '../state/ShellData.jsx'
import { pct, price } from '../utils/figures.js'
import './Ticker.css'

/** Ticker: the scrolling tape. A pinned "Since bought" chip says what every figure means: profit or loss since the position was bought
    (Portfolio uses its return since the start). Portfolio first, then every Hold stock by weight, then crypto positions.
    Stops while the pointer is over it, while it has keyboard focus, after a tap, and when the bot is paused. */
export function Ticker() {
  const { hold, crypto, overview } = useShellData()
  const [held, setHeld] = useState(false)
  const items = useMemo(() => {
    const stocks = [...(hold.data?.positions ?? [])].sort((a, b) => b.weight_pct - a.weight_pct).map((p) => ({ k: p.symbol, sym: p.symbol, px: p.last_price, ch: p.pnl_pct }))
    const coins = (crypto.data?.positions ?? []).filter((c) => c.last_price != null).map((c) => ({ k: c.pair, sym: c.pair.split('/')[0], px: c.last_price, ch: c.pnl_pct }))
    return [...stocks, ...coins]
  }, [hold.data, crypto.data])
  const total = overview.data?.total
  if (!items.length && !total) return <div className="ticker" aria-hidden="true" />
  const dir = (n) => (n == null || n === 0 ? 'flat' : n > 0 ? 'up' : 'down')
  const still = items.length === 0 // only the portfolio figure: one static item, nothing to scroll
  const group = (copy) => (
    <div className="ticker-group" key={copy} aria-hidden={copy ? true : undefined}>
      {total && <span className="tk tk-total"><b>Portfolio</b><span className="tk-px mono">{price(total.value)}</span><span className={`tk-ch mono ${dir(total.return_pct_since_start)}`}>{pct(total.return_pct_since_start, 2)}</span></span>}
      {items.map((it) => <span className="tk" key={it.k}><b>{it.sym}</b><span className="tk-px mono">{price(it.px)}</span><span className={`tk-ch mono ${dir(it.ch)}`}>{pct(it.ch, 1)}</span></span>)}
    </div>
  )
  return (
    <div className={`ticker ${held ? 'is-held' : ''}`} role="region" aria-label="Ticker: last prices and profit or loss since bought" tabIndex={0} onClick={() => setHeld((h) => !h)}>
      <span className="ticker-lead" aria-hidden="true">Since bought</span>
      <div className="ticker-view"><div className={`ticker-track ${still ? 'is-static' : ''}`}>{(still ? [0] : [0, 1]).map(group)}</div></div>
    </div>
  )
}
