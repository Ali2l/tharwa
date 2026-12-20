import { memo, useMemo } from 'react'
import { Tile, TileHeader, HeatMap, HeatLegend, Pill, EmptyState } from '../../components'
import { money, num, pct, price } from '../../utils/figures.js'
import { SECTOR_ORDER, sectorOf } from '../../data/derive.js'

const DOMAIN = 12
const HEIGHT = { base: 460, md: 380 }

/** Hold market map: every stock as a tile, area = weight, colour = profit or loss since bought (the "Since bought" pill says so). */
export const MarketMap = memo(function MarketMap({ positions, spotlight, play }) {
  const items = useMemo(() => (positions ?? []).map((p) => ({ id: p.symbol, label: p.symbol, group: sectorOf(p.symbol), weight: p.weight_pct, change: p.pnl_pct, sub: money(p.value), p })), [positions])
  const up = items.filter((i) => i.p.pnl > 0).length
  const pnl = items.reduce((a, i) => a + (i.p.pnl ?? 0), 0)
  return (
    <Tile eager={false} order={6} strategy="hold" calm label="Hold market map" span={{ base: 12, xl: 7 }} className="ov-map-tile">
      <TileHeader kicker="Hold" title="Market map"
        aside={items.length ? <><Pill tone="hold">{items.length} stocks</Pill><Pill tone={pnl >= 0 ? 'up' : 'down'}>{up} up</Pill><Pill tone="neutral">Since bought</Pill>
          <span className="ov-map-scale"><HeatLegend domain={DOMAIN} format={(n) => pct(n, 0)} /></span></> : null} />
      <div className="ov-map-body">
        {items.length ? (
          <HeatMap items={items} groups={SECTOR_ORDER} domain={DOMAIN} spotlightId={spotlight} height={HEIGHT} play={play} formatChange={(n) => pct(n, 1)}
            renderTip={(it) => (
              <>
                <div className="hm-tip-head"><b>{it.p.symbol}</b><span>{it.group}</span><span style={{ marginLeft: 'auto' }}>#{it.p.rank}</span></div>
                <dl>
                  <dt>Last price</dt><dd>{price(it.p.last_price)}</dd>
                  <dt title="Its share of everything Hold owns">Share</dt><dd>{num(it.p.weight_pct, 2)}%</dd>
                  <dt>Value</dt><dd>{money(it.p.value, 0)}</dd>
                  <dt>Since bought</dt><dd className={it.p.pnl >= 0 ? 'up' : 'down'}>{pct(it.p.pnl_pct, 1)}</dd>
                  <dt title="Profit earned on the owners’ money, from company filings">Quality</dt><dd>{it.p.flags?.includes('no_roe') || it.p.roe == null ? 'missing' : num(it.p.roe * 100, 1) + '%'}</dd>
                </dl>
              </>
            )} />
        ) : <EmptyState compact title="No stocks held yet" />}
      </div>
    </Tile>
  )
})
