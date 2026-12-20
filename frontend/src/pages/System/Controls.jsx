import { memo, useMemo, useRef } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Tile, AuroraSurface, Pill, StatePill, Button, Icon, Skeleton, EmptyState } from '../../components'
import { CommandHint } from '../../components/CommandHint.jsx'
import { controlCommand, strategyCommand } from '../../data/telegramCommands.js'
import { useStill } from '../../hooks/ui.jsx'
import { STRATEGY_VARS } from '../../design/tokens.js'
import { hhmm, money, pct, stamp } from '../../utils/figures.js'
import { plainWords } from '../../data/derive.js'
import { accountBadge, botPausedLabel, limitLabel, pausedLabel } from '../../data/strategies.js'
import { tradingCount } from './model.js'
import { Circuit } from './Circuit.jsx'

const SPIN = <svg className="sys-spin" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><circle cx="6" cy="6" r="4.6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeDasharray="20 10" strokeLinecap="round" /></svg>
const CHECK = <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.2 6.4 4.8 9 9.8 3.4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
const CROSS = <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 3l6 6M9 3 3 9" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>

/** The outcome of the last action on one target, shown under its control. A success shows only while it still matches the live state. */
function Result({ r, current, name }) {
  const still = useStill()
  const show = r && (!r.ok || (r.action === 'pause') === current)
  return (
    <div className="sys-result-slot" aria-live="polite">
      <AnimatePresence initial={false}>
        {show && (
          <motion.div key={r.id} className={`sys-result mono ${r.ok ? (r.action === 'pause' ? 'is-paused' : 'is-resumed') : 'is-failed'}`}
            initial={still ? false : { opacity: 0, y: -4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }} transition={{ duration: 0.3, ease: [0.16, 1, 0.3, 1] }}>
            {r.ok ? CHECK : CROSS}
            <span className="sys-result-text" title={r.ok ? undefined : plainWords(r.message)}>
              <span className="sr-only">{name}: </span>
              {r.ok
                ? <>{r.action === 'pause' ? 'Paused' : 'Resumed'} {hhmm(r.at)}</>
                : <>Not {r.action === 'pause' ? 'paused' : 'resumed'} {'·'} {plainWords(r.message)}</>}
            </span>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}

/** Drop from peak against the level where the strategy pauses itself (both from the API: overview and settings). */
function LimitBar({ drop, limit, play, delay }) {
  const still = useStill()
  const frac = drop == null || limit == null || limit <= 0 ? 0 : Math.max(0, Math.min(1, drop / limit))
  const tone = drop == null || limit == null ? 'none' : frac >= 1 ? 'down' : frac >= 0.7 ? 'warn' : 'ok'
  const dropText = drop == null ? '–' : drop < 0.05 ? 'At peak' : pct(-drop, 1)
  return (
    <div className={`sys-limit is-${tone}`} role="meter" aria-label="Drop from peak, against the auto-pause level" aria-valuemin={0} aria-valuemax={limit ?? undefined} aria-valuenow={drop ?? undefined} aria-valuetext={drop == null ? 'unknown' : `${dropText}, pauses at ${limit == null ? 'unknown' : `${limit}%`}`}>
      <div className="sys-limit-head">
        <span className="sys-limit-label">From peak</span>
        <span className="sys-limit-val mono">{dropText}</span>
        <span className="sys-limit-cap mono">{limitLabel(limit) ?? 'pauses at –'}</span>
      </div>
      <div className="sys-limit-track">
        <motion.i className="sys-limit-fill" style={{ originX: 0 }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? Math.max(frac, drop != null && drop > 0 ? 0.015 : 0) : 0 }} transition={{ delay, duration: 1.1, ease: [0.16, 1, 0.3, 1] }} />
        <span className="sys-limit-end" />
      </div>
    </div>
  )
}

const MODE_PILL = {
  active: (r, botPaused) => <StatePill state="active" paused={botPaused} />,
  held: () => <Pill tone="warn" dot>{botPausedLabel}</Pill>,
  paused: (r) => <Pill tone="warn" dot>{pausedLabel(r.stateReason)}</Pill>,
  off: () => <StatePill state="off" />,
}

const StrategyCard = memo(function StrategyCard({ r, i, botPaused, pending, result, onAsk, cardRef, play, isCopy, hint }) {
  const still = useStill()
  const busy = pending != null
  const action = r.mode === 'paused' ? 'resume' : 'pause'
  return (
    <motion.li ref={cardRef} className={`sys-card is-${r.mode} ${busy ? 'is-busy' : ''}`} style={STRATEGY_VARS[r.key]} aria-label={`${r.label} strategy`}
      initial={still ? false : { opacity: 0, x: 18 }} animate={{ opacity: play ? 1 : 0, x: play ? 0 : 18 }} transition={{ delay: 0.3 + i * 0.1, duration: 0.6, ease: [0.16, 1, 0.3, 1] }}>
      <div className="sys-card-top">
        <div className="sys-card-id">
          <i className="sys-card-dot" aria-hidden="true" />
          <h3 className="display-tight sys-card-name">{r.label}</h3>
          {MODE_PILL[r.mode](r, botPaused)}
        </div>
        <div className="sys-card-act">
          {r.mode === 'off'
            ? <span className="sys-card-offnote">Switched off</span>
            : (
              <CommandHint command={strategyCommand(r.key, action === 'resume')}><Button size="sm" variant={action === 'resume' ? 'up' : 'ghost'} icon={busy ? SPIN : action === 'resume' ? Icon.play : Icon.pause} aria-disabled={isCopy || busy || !r.present || undefined}
                aria-label={`${action === 'resume' ? 'Resume' : 'Pause'} ${r.label}`} onClick={() => onAsk(action, r.key)}>
                {busy ? (pending === 'pause' ? 'Pausing' : 'Resuming') : action === 'resume' ? 'Resume' : 'Pause'}
              </Button></CommandHint>
            )}
        </div>
      </div>
      {/* the result sits beside the figures, so a success never changes the card's height */}
      <div className="sys-card-row">
        <div className="sys-card-fig mono">
          <span>{money(r.value)}</span>
          <span className="sys-card-sep" aria-hidden="true">{'·'}</span>
          <span>{r.count == null ? '–' : r.count} {r.countWord}</span>
        </div>
        <Result r={result} current={r.mode === 'paused'} name={r.label} />
      </div>
      <LimitBar drop={r.drop} limit={r.limit} play={play} delay={0.9 + i * 0.12} />
    </motion.li>
  )
})

/**
 * Controls: the page's hero. The whole bot on the left (its state, one switch), a wire to each strategy,
 * and each strategy's own switch with its distance to the automatic pause.
 */
export function Controls({ overview, rows, botPaused, ctl, play }) {
  const still = useStill()
  const boardRef = useRef(null)
  const hubRef = useRef(null)
  const cardRefs = useRef([])
  // stable ref callbacks, so the memoised cards do not re-render on every page render
  const setCard = useMemo(() => [0, 1, 2, 3, 4].map((i) => (el) => { cardRefs.current[i] = el }), [])
  const o = overview.data
  const badge = o ? accountBadge(o) : null
  const asOf = o?.as_of ? new Date(o.as_of) : null
  const v2Off = o?.bot?.v2_enabled === false
  const state = !o ? null : v2Off ? 'off' : botPaused ? 'paused' : 'running'
  const busyAll = ctl.pending.all != null
  const trading = tradingCount(rows)
  return (
    <Tile eager order={0} flush beam={!botPaused} label="Controls" spot="190 200 255" span={{ base: 12, xl: 8 }} className={`sys-hero ${botPaused ? 'is-paused' : ''}`} id="sys-controls">
      <AuroraSurface paused={botPaused} />
      <div className="sys-hero-body">
        <div className="sys-hero-top">
          <div>
            <div className="label sys-hero-label">Controls</div>
            <div className="sys-hero-asof mono">{asOf ? stamp(asOf, { zone: true }) : '–'}</div>
          </div>
          <div className="sys-hero-tags">
            {ctl.tokenOn && (
              <span className="sys-token-pill">
                <Pill tone="neutral" dot>Token kept</Pill>
                <button type="button" className="sys-token-forget" onClick={ctl.forgetToken}>Forget</button>
              </span>
            )}
            {badge && <Pill tone={badge.tone} dot title={badge.hint}>{badge.label}</Pill>}
          </div>
        </div>

        {overview.error && !o ? (
          <div className="sys-hero-error"><EmptyState tone="error" title="Cannot reach the bot" detail={overview.error.message} action={{ label: 'Try again', onClick: overview.refresh }} /></div>
        ) : !o ? (
          <div className="sys-board sys-board--loading"><Skeleton height={220} radius={18} /><div className="sys-cards">{[0, 1, 2].map((k) => <Skeleton key={k} height={96} radius={14} />)}</div></div>
        ) : (
          <div className="sys-board" ref={boardRef}>
            <div className="sys-master">
              <div className="label sys-master-label">Whole bot</div>
              <div className="sys-master-word-slot">
                <AnimatePresence initial={false}>
                  <motion.div key={state} className={`display sys-master-word is-${state}`}
                    initial={still ? false : { opacity: 0, y: '0.5em', filter: 'blur(6px)' }} animate={{ opacity: 1, y: 0, filter: 'blur(0px)' }} exit={{ opacity: 0, y: '-0.5em', filter: 'blur(6px)' }}
                    transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>
                    {state === 'off' ? 'Off' : state === 'paused' ? 'Paused' : 'Running'}
                  </motion.div>
                </AnimatePresence>
              </div>
              <div className="sys-master-sub mono">
                <b>{trading}</b> of {rows.length} strategies trading
              </div>
              <div className="sys-master-act">
                <CommandHint command={controlCommand('all', botPaused)}><Button variant={botPaused ? 'up' : 'ghost'} icon={busyAll ? SPIN : botPaused ? Icon.play : Icon.pause} aria-disabled={ctl.isCopy || busyAll || v2Off || undefined}
                  onClick={() => ctl.request(botPaused ? 'resume' : 'pause', 'all')}>{busyAll ? (botPaused ? 'Resuming' : 'Pausing') : botPaused ? 'Resume bot' : 'Pause bot'}</Button></CommandHint>
              </div>
              <Result r={ctl.results.all} current={botPaused} name="Whole bot" />
              <span className="sys-hub-anchor" ref={hubRef} aria-hidden="true" />
            </div>
            <ul className="sys-cards" aria-label="Strategies">
              {rows.map((r, i) => (
                <StrategyCard key={r.key} r={r} i={i} botPaused={botPaused} pending={ctl.pending[r.key]} result={ctl.results[r.key]} onAsk={ctl.request} play={play} isCopy={ctl.isCopy} hint={ctl.hint}
                  cardRef={setCard[i]} />
              ))}
            </ul>
            <Circuit boardRef={boardRef} hubRef={hubRef} cardRefs={cardRefs} rows={rows} botPaused={botPaused} play={play} />
          </div>
        )}
      </div>
    </Tile>
  )
}
