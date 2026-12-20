import { useShellData } from '../state/ShellData.jsx'
import { strategyState } from '../data/strategies.js'
import { useNow } from '../hooks/ui.jsx'
import { MARKETS, SESSION_LABEL, marketStatus, nextUtcDaily } from '../design/markets.js'
import { countdown } from '../utils/figures.js'
import './ClockStrip.css'

/** ClockStrip: market clocks with session state and countdown. New York, London, Tokyo, Riyadh (home), crypto 24/7 with the bot's next daily run. */
export function ClockStrip() {
  const now = useNow()
  const { settings, overview } = useShellData()
  const cryptoOff = strategyState('crypto', overview.data, settings.data) === 'off'
  const runAt = settings.data?.crypto_swing?.run_after_utc ?? '00:05'
  const nextRun = nextUtcDaily(now, runAt)
  return (
    <div className="clocks" role="group" aria-label="Market clocks">
      {MARKETS.map((m) => {
        const s = marketStatus(m, now)
        return (
          <div className="clock" data-phase={s.phase} key={m.id} title={s.note ?? undefined}>
            <span className="clock-city">{m.city}{m.home && <i className="clock-home" title="Home">home</i>}</span>
            <span className="clock-time mono">{s.time}</span>
            <span className="clock-phase"><i className="phase-dot" aria-hidden="true" />{SESSION_LABEL[s.phase]}</span>
            <span className="clock-next mono">{s.nextLabel} {countdown(s.nextMs, false)}</span>
          </div>
        )
      })}
      <div className="clock" data-phase="always">
        <span className="clock-city">Crypto<i className="clock-home">UTC</i></span>
        <span className="clock-time mono">{now.toISOString().slice(11, 19)}</span>
        <span className="clock-phase"><i className="phase-dot" aria-hidden="true" />{SESSION_LABEL.always}</span>
        <span className="clock-next mono">{cryptoOff ? 'Crypto off' : `bot runs in ${countdown(nextRun.getTime() - now.getTime(), false)}`}</span>
      </div>
    </div>
  )
}
