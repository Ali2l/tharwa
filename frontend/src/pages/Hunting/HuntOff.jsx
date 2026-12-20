import { memo } from 'react'
import { Tile, TileHeader, BigNumber, Pill, KeyValue } from '../../components'
import { finiteNumber } from '../../utils/format.js'
import { hhmm, money, num } from '../../utils/figures.js'
import { etInstant } from './analyst.js'
import { shareLabel } from '../../data/strategies.js'

/** The strategy is switched off: a calm, dim hero that still shows the cash it holds, and the fixed limits it will trade under once on. */
export const HuntOff = memo(function HuntOff({ sleeve, cfg, offInSettings }) {
  const n = finiteNumber(sleeve?.positions_count)
  const limits = limitRows(cfg)
  return (
    <div className="bento hunt-off">
      <Tile eager order={0} strategy="hunt" flush label="Hunting is off" span={{ base: 12, xl: 8 }} className="hunt-off-hero">
        <div className="hunt-light is-off" aria-hidden="true"><i /><i /></div>
        <Scope />
        <div className="hunt-off-body">
          <div className="label hunt-hero-label">Hunting</div>
          <h2 className="display hunt-off-title">Hunting is off</h2>
          <ul className="hunt-off-pills">
            <li><Pill tone="neutral" dot>{offInSettings ? 'Off in settings' : 'Unavailable'}</Pill></li>
            <li><Pill tone="neutral">{n ? `${n} positions` : 'No positions'}</Pill></li>
            {/* off in settings: the bot does not start Hunting or its AI judge at all (no runs, no ideas, no spend) */}
            <li><Pill tone="neutral">{offInSettings ? 'The analyst is not running' : 'Ideas hidden while off'}</Pill></li>
          </ul>
          <div className="hunt-off-cash">
            <div className="label hunt-hero-label">Cash held</div>
            <BigNumber text={money(sleeve?.cash)} size="hero" rounds={1} delay={0.3} duration={1.6} currency="raised" glow />
            <div className="hunt-off-share mono">{shareLabel(sleeve?.share_pct) ?? '–'}</div>
          </div>
        </div>
      </Tile>
      <Tile eager order={1} strategy="hunt" label="Limits" span={{ base: 12, xl: 4 }} className="hunt-off-rules">
        <TileHeader kicker="When on" title="Fixed limits" />
        {cfg?.run_times_et?.length > 0 && (
          <div className="hunt-off-sched">
            <div className="label">The analyst’s runs</div>
            <ol className="hunt-slots">{cfg.run_times_et.map((t) => <li key={t} className="hunt-slot is-later" title={`${t} in New York`}><span className="hunt-slot-glyph" aria-hidden="true">○</span><span className="hunt-slot-time mono">{hhmm(etInstant(new Date().toISOString().slice(0, 10), t))}</span></li>)}</ol>
          </div>
        )}
        {limits.length ? <KeyValue items={limits} className="hunt-off-kv" /> : <div className="hunt-off-none mono">–</div>}
      </Tile>
    </div>
  )
})

function limitRows(c) {
  if (!c) return []
  const f = (v) => finiteNumber(v)
  const conv = c.conviction_pct ?? {}
  return [
    f(c.daily_spend_cap_usd) != null && { label: 'Analyst spend a day', value: `up to ${money(c.daily_spend_cap_usd, 2)}` },
    f(c.max_open_theses) != null && { label: 'Open ideas', value: `up to ${num(c.max_open_theses, 0)}` },
    f(c.max_thesis_pct) != null && { label: 'Per idea', value: `up to ${num(c.max_thesis_pct, 0)}%` },
    f(c.max_stock_pct) != null && { label: 'Per stock', value: `up to ${num(c.max_stock_pct, 0)}%` },
    [conv.low, conv.medium, conv.high].every((v) => f(v) != null) && { label: 'Size by confidence', value: `${num(conv.low, 0)}% · ${num(conv.medium, 0)}% · ${num(conv.high, 0)}%` },
    f(c.min_hold_days) != null && f(c.max_hold_days) != null && { label: 'Hold', value: `${num(c.min_hold_days, 0)}–${num(c.max_hold_days, 0)} days` },
    f(c.max_picks_per_scenario) != null && { label: 'Stocks per idea', value: `up to ${num(c.max_picks_per_scenario, 0)}` },
    f(c.drawdown_pause_pct) != null && { label: 'Pauses when it falls from its high by', value: `−${num(c.drawdown_pause_pct, 0)}%` },
    f(c.underperform_pause_pts) != null && { label: 'Pauses when behind by', value: `${num(c.underperform_pause_pts, 0)} pts${f(c.underperform_after_days) != null ? ` after ${num(c.underperform_after_days, 0)} days` : ''}` },
  ].filter(Boolean)
}

/** A dormant hunting scope: rings and a crosshair, the sweep slowed and drained (decorative). */
function Scope() {
  return (
    <svg className="hunt-scope" viewBox="0 0 400 400" aria-hidden="true">
      <defs>
        <radialGradient id="hunt-scope-fade" cx="0.5" cy="0.5" r="0.5"><stop offset="0" stopColor="var(--hunt-ink)" stopOpacity="0.16" /><stop offset="1" stopColor="var(--hunt-ink)" stopOpacity="0" /></radialGradient>
      </defs>
      <circle cx="200" cy="200" r="196" fill="url(#hunt-scope-fade)" />
      {[60, 110, 160, 196].map((r) => <circle key={r} cx="200" cy="200" r={r} className="hunt-scope-ring" />)}
      <path d="M200 0V400M0 200H400" className="hunt-scope-cross" />
      <g className="hunt-scope-sweep"><path d="M200 200 L200 4 A196 196 0 0 1 338.6 61.4 Z" /></g>
      <circle cx="200" cy="200" r="5" className="hunt-scope-core" />
    </svg>
  )
}
