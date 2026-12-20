import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Pill, Skeleton, EmptyState } from '../../components'
import { useNow, useStill } from '../../hooks/ui.jsx'
import { ago } from '../../data/derive.js'
import { hhmm, money, relDay } from '../../utils/figures.js'
import { judgeDay, toDate } from './derive.js'
import { MOOD, headlineOf, nextRun, runFacts, runStatus, searchesOf, todaySlots } from './analyst.js'

/** "45m ago": a leaf, so the one-second clock re-renders only this. */
export function Ago({ at }) {
  const now = useNow()
  return <>{at ? ago(at, now) : '–'}</>
}

const jumpToBriefing = () => document.getElementById('hunt-runs')?.scrollIntoView({ behavior: 'smooth', block: 'start' })

const SLOT_GLYPH = { ok: '✓', fail: '!', none: '–', later: '○' }
const SLOT_WORD = { ok: 'Done', fail: 'Failed', none: 'No run', later: 'Later' }

/** Today's run times in the viewer's clock (the market's New York time is the small note), or when the next run is. A leaf: it reads the clock. */
function Schedule({ runs, cfg }) {
  const now = useNow()
  const times = cfg?.run_times_et ?? []
  const slots = todaySlots(runs, now, times)
  const next = nextRun(now, times)
  if (!times.length) return null
  const anyLater = slots.some((s) => s.state === 'later')
  return (
    <div className="hunt-slots-wrap">
      {slots.length > 0 && (
        <ol className="hunt-slots">
          {slots.map((s) => (
            <li key={s.time} className={`hunt-slot is-${s.state}`} title={`${s.time} in New York · ${SLOT_WORD[s.state]}`}>
              <span className="hunt-slot-glyph" aria-hidden="true">{SLOT_GLYPH[s.state]}</span>
              <span className="hunt-slot-time mono">{hhmm(s.at)}</span>
              <span className="hunt-slot-cost mono">{s.run ? money(s.run.cost_usd, 2) : SLOT_WORD[s.state]}</span>
              <span className="sr-only">{SLOT_WORD[s.state]}</span>
            </li>
          ))}
        </ol>
      )}
      {next && !anyLater && <div className="hunt-jnext"><span className="hunt-slot-glyph" aria-hidden="true">○</span><span><b>{next.nextWords}</b></span></div>}
    </div>
  )
}

/** The analyst: how its last run went (in plain words), one clean sentence from it, today's spend against the daily cap, and when it runs. */
export const JudgeTile = memo(function JudgeTile({ runs, cfg, asOf, play }) {
  const still = useStill()
  const list = runs.data
  const last = list?.[0] ?? null
  const st = runStatus(last)
  const day = list && asOf ? judgeDay(list, asOf, cfg) : null
  const cap = day?.cap
  const spent = day?.spent
  const frac = cap ? Math.min(1, (spent ?? 0) / cap) : 0
  const left = cap != null && spent != null ? cap - spent : null
  const heat = cap && spent != null ? spent / cap : 0
  const noteRun = (list ?? []).find((r) => r.ok && (r.briefing || r.brief))
  const note = noteRun ? headlineOf(noteRun) : null
  const quick = last ? runFacts({ cost_usd: last.cost_usd, web_searches: searchesOf(last) }, money) : []
  return (
    <Tile eager order={1} strategy="hunt" label="The analyst" span={{ base: 12, xl: 4 }} className="hunt-judge">
      <TileHeader kicker="The analyst" title="Last run" aside={st ? <Pill tone={st.tone} dot>{st.word}</Pill> : null} />
      {runs.error && !list ? (
        <EmptyState compact tone="error" title="The analyst’s runs could not load" action={{ label: 'Try again', onClick: runs.refresh }} />
      ) : !list ? (
        <div className="hunt-judge-skel"><Skeleton height={64} radius={14} /><Skeleton height={14} width="60%" /><Skeleton height={10} /><Skeleton height={44} radius={12} /></div>
      ) : (
        <>
          {last ? (
            <div className={`hunt-jstatus is-${st.tone}`}>
              <span className="hunt-jstatus-glyph" aria-hidden="true">{st.tone === 'up' ? '✓' : '!'}</span>
              <div className="hunt-jstatus-text">
                <div className="display-tight hunt-jstatus-word">{st.word}</div>
                <div className="hunt-jstatus-sub mono">{st.reason ?? (quick.join(' · ') || '–')}</div>
              </div>
              <div className="hunt-jstatus-when mono"><span title="Local time">{hhmm(last.at)}</span><span className="hunt-jstatus-ago"><Ago at={toDate(last.at)} /></span></div>
            </div>
          ) : <EmptyState compact title="No runs yet" />}
          {note && (
            <figure className="hunt-jnote">
              <figcaption className="label">Latest note <span className="mono">{relDay(noteRun.at, asOf ?? toDate(noteRun.at))}</span></figcaption>
              <p className="hunt-jnote-text">{note.text}</p>
              <div className="hunt-jnote-foot">
                {note.mood ? <Pill tone={MOOD[note.mood].tone} dot>{MOOD[note.mood].label}</Pill> : <span />}
                <button type="button" className="hunt-jlink" onClick={jumpToBriefing}>Read the briefing</button>
              </div>
            </figure>
          )}

          <div className="hunt-spend">
            <div className="hunt-spend-head">
              <span className="label">Spent today</span>
              <span className={`mono hunt-spend-fig ${heat >= 1 ? 'is-over' : heat >= 0.8 ? 'is-warn' : ''}`}><b>{money(spent, 2)}</b> <span>of {money(cap, 2)}</span></span>
            </div>
            <div className="hunt-spend-track" role="meter" aria-label="Analyst spend today against the daily cap" aria-valuemin={0} aria-valuemax={cap ?? undefined} aria-valuenow={spent ?? undefined} aria-valuetext={`${money(spent, 2)} of ${money(cap, 2)}`}>
              <div className="hunt-spend-fill">
                {(day?.segments ?? []).map((s, i) => {
                  const w = cap && s.cost != null ? Math.min(100, (s.cost / cap) * 100) : 0
                  return (
                    <motion.i key={s.id} className={`hunt-spend-seg ${s.ok ? '' : 'is-fail'}`} title={`${hhmm(s.at)} · ${money(s.cost, 2)}${s.ok ? '' : ' · failed'}`}
                      initial={still ? false : { width: 0 }} animate={{ width: play ? `${w}%` : 0 }} transition={{ delay: 0.5 + i * 0.18, duration: 0.8, ease: [0.16, 1, 0.3, 1] }} />
                  )
                })}
              </div>
              <span className="hunt-spend-glow" style={{ width: `${frac * 100}%` }} aria-hidden="true" />
            </div>
            <div className="hunt-spend-foot mono">
              <span>{day ? `${day.runs.length} ${day.runs.length === 1 ? 'run' : 'runs'} today` : '–'}</span>
              <span>{left == null ? 'cap –' : left >= 0 ? `${money(left, 2)} left` : `${money(-left, 2)} over`}</span>
            </div>
          </div>

          <Schedule runs={list} cfg={cfg} />
        </>
      )}
    </Tile>
  )
})
