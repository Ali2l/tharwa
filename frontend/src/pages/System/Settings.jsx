import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Pill, Skeleton, EmptyState } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { STRATEGY_LABEL, STRATEGY_VARS } from '../../design/tokens.js'
import { autoPauseRows, generalRows, shareSplit, strategySettingRows, SETTINGS_KEY } from './model.js'

/** A switch, read only: a lit dot and the word. Never drawn as a toggle, so it never looks clickable. */
function Switch({ on }) {
  return <span className={`sys-sw ${on ? 'is-on' : 'is-off'}`}><i aria-hidden="true" />{on ? 'On' : 'Off'}</span>
}

/** One setting's value, raw: numbers as given (with the unit their name declares), lists and maps as chips. */
function Value({ row }) {
  if (row.kind === 'switch') return <Switch on={row.value} />
  if (row.kind === 'empty') return <span className="mono sys-set-num">–</span>
  if (row.kind === 'number') return <span className="sys-set-numwrap"><span className="mono sys-set-num">{String(row.value)}</span>{row.unit && <span className="sys-set-unit">{row.unit}</span>}</span>
  if (row.kind === 'list') return <span className="sys-set-chips">{row.value.length ? row.value.map((v, i) => <span key={`${v}-${i}`} className="sys-set-chip mono">{v}</span>) : <span className="mono sys-set-num">–</span>}</span>
  if (row.kind === 'map') {
    return (
      <span className="sys-set-chips">
        {row.value.length ? row.value.map(([k, v]) => <span key={k} className="sys-set-chip mono"><span className="sys-set-chip-k">{k}</span> {v == null ? '–' : String(v)}</span>) : <span className="mono sys-set-num">–</span>}
        {row.unit && row.value.length > 0 && <span className="sys-set-unit sys-set-unit--chips">{row.unit}</span>}
      </span>
    )
  }
  return <span className="mono sys-set-text">{row.value}</span>
}

function Rows({ rows }) {
  return (
    <dl className="sys-set-list">
      {rows.map((r) => (
        <div key={r.key} className={`sys-set-row is-${r.kind}`}>
          <dt className="sys-set-label">{r.label}</dt>
          <dd className="sys-set-val"><Value row={r} /></dd>
        </div>
      ))}
    </dl>
  )
}

/** The budget split from the settings, drawn in each strategy's colour. Widths are the raw percentages. */
function Split({ items, play }) {
  const still = useStill()
  const total = items.reduce((a, b) => a + (b.value ?? 0), 0)
  if (!total) return null
  return (
    <div className="sys-split">
      <div className="sys-split-bar" role="img" aria-label={items.map((s) => `${s.label} ${s.value ?? 'unknown'}%`).join(', ')}>
        {items.map((s, i) => (
          <motion.span key={s.key} className="sys-split-seg" style={{ ...STRATEGY_VARS[s.key], flexGrow: s.value ?? 0, originX: 0 }}
            initial={still ? false : { scaleX: 0, opacity: 0 }} animate={{ scaleX: play ? 1 : 0, opacity: play ? 1 : 0 }} transition={{ delay: 0.2 + i * 0.12, duration: 0.9, ease: [0.16, 1, 0.3, 1] }} />
        ))}
      </div>
      <ul className="sys-split-legend">
        {items.map((s) => (
          <li key={s.key} style={STRATEGY_VARS[s.key]}><i aria-hidden="true" /><span className="sys-split-name">{s.label}</span><span className="mono sys-split-val">{s.value == null ? '–' : `${s.value}%`}</span></li>
        ))}
      </ul>
    </div>
  )
}

const ReadOnly = <Pill tone="neutral">Read only</Pill>
const loadingBody = <div className="sys-set-loading">{[0, 1, 2, 3, 4].map((k) => <Skeleton key={k} height={18} />)}</div>
const errorBody = (settings) => <EmptyState compact tone="error" title="Settings not loaded" detail={settings.error?.message} action={{ label: 'Try again', onClick: settings.refresh }} />

/** General settings, the budget split and the auto-pause rules side by side for the three strategies. */
export const GeneralSettings = memo(function GeneralSettings({ settings, play }) {
  const st = settings.data
  const rows = generalRows(st)
  const auto = autoPauseRows(st)
  return (
    <Tile order={2} calm span={{ base: 12 }} label="General settings" className="sys-general" id="sys-settings">
      <TileHeader kicker="Settings" title="General" aside={ReadOnly} />
      {settings.error && !st ? errorBody(settings) : !st ? loadingBody : (
        <div className="sys-general-body">
          <section className="sys-general-col" aria-label="Budget split">
            <div className="label sys-sub">Split</div>
            <Split items={shareSplit(st)} play={play} />
          </section>
          <section className="sys-general-col" aria-label="Bot">
            <div className="label sys-sub">Bot</div>
            <Rows rows={rows} />
          </section>
          <section className="sys-general-col sys-general-col--auto" aria-label="Auto-pause">
            <div className="label sys-sub">Auto-pause</div>
            <table className="sys-auto">
              <thead>
                <tr><th scope="col"><span className="sr-only">Rule</span></th>{['hold', 'hunt', 'crypto'].map((k) => <th key={k} scope="col" style={STRATEGY_VARS[k]}><span className="sys-auto-head"><i aria-hidden="true" />{STRATEGY_LABEL[k]}</span></th>)}</tr>
              </thead>
              <tbody>
                {auto.map((r) => (
                  <tr key={r.key}>
                    <th scope="row">{r.label}{r.unit && <span className="sys-set-unit">{r.unit}</span>}</th>
                    {r.cells.map((c) => <td key={c.key} className="mono">{c.value == null ? '–' : String(c.value)}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        </div>
      )}
    </Tile>
  )
})

/** One strategy's own settings: switch in the header, every other value raw. */
export const StrategySettings = memo(function StrategySettings({ strategy, settings, order, span = { base: 12, lg: 4 } }) {
  const st = settings.data
  const block = st?.[SETTINGS_KEY[strategy]]
  const rows = strategySettingRows(st, strategy)
  return (
    <Tile order={order} calm strategy={strategy} span={span} label={`${STRATEGY_LABEL[strategy]} settings`} className={`sys-strat-set ${block?.enabled === false ? 'is-off' : ''}`}>
      <header className="sys-strat-head">
        <div className="sys-strat-id">
          <i className="sys-strat-dot" aria-hidden="true" />
          <h2 className="display-tight sys-strat-name">{STRATEGY_LABEL[strategy]}</h2>
        </div>
        {block && typeof block.enabled === 'boolean' && <Switch on={block.enabled} />}
      </header>
      {settings.error && !st ? errorBody(settings) : !st ? loadingBody : !rows ? <EmptyState compact title="No settings" /> : <Rows rows={rows} />}
    </Tile>
  )
})
