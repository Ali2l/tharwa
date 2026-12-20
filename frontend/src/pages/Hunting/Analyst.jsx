import { memo, useEffect, useMemo, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Tile, TileHeader, Pill, Markdown, MdBlock, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { parseMarkdown, splitSections } from '../../data/markdown.js'
import { money } from '../../utils/figures.js'
import { parseDate } from '../../utils/format.js'
import { MOOD, STANCE, briefingModel, dateWords, orderedRuns, runFacts, runStatus, whenWords } from './analyst.js'

const EASE = [0.16, 1, 0.3, 1]
const MOOD_GLYPH = { calm: '◔', mixed: '◑', nervous: '◕' }

/** A ticker. One that is not on the bot's stock list is drawn dim and dashed (the bot cannot trade it). */
function Tickers({ list }) {
  if (!list?.length) return null
  return (
    <span className="hunt-tks">
      {list.map((s) => <span key={s.symbol} className={`hunt-tk mono ${s.listed ? '' : 'is-dim'}`} title={s.listed ? undefined : 'Not on the bot’s stock list'}>{s.symbol}</span>)}
    </span>
  )
}

const Block = ({ n, title, children, className = '' }) => (
  <section className={`hunt-ana-sec ${className}`}>
    <h3 className="label hunt-ana-h">{title}{n != null && <span className="mono hunt-ana-n">{n}</span>}</h3>
    {children}
  </section>
)

/** The structured briefing: the lead, what is moving, what is coming up (good and bad side by side), the stories being watched, the caveats. */
function Briefing({ b, play }) {
  const still = useStill()
  const mood = b.mood ? MOOD[b.mood] : null
  const rise = (i) => ({ initial: still ? false : { opacity: 0, y: 12 }, animate: { opacity: play ? 1 : 0, y: play ? 0 : 12 }, transition: { delay: 0.1 + i * 0.07, duration: 0.5, ease: EASE } })
  return (
    <div className="hunt-brief">
      <header className="hunt-lead">
        {mood && <span className={`hunt-mood is-${mood.tone}`}><span className="hunt-mood-glyph" aria-hidden="true">{MOOD_GLYPH[b.mood]}</span>{mood.label}</span>}
        <p className="display-tight hunt-lead-text">{b.headline}</p>
      </header>
      {b.moving.length > 0 && (
        <Block title="What is moving" n={b.moving.length}>
          <ul className="hunt-moving">
            {b.moving.map((m, i) => (
              <motion.li key={i} className={`hunt-move is-${m.direction}`} {...rise(i)}>
                <span className="hunt-move-dir" aria-hidden="true">{m.direction === 'up' ? '▲' : m.direction === 'down' ? '▼' : '◆'}</span>
                <div className="hunt-move-body"><Tickers list={m.symbols} /><p>{m.why}</p></div>
                <span className="sr-only">{m.direction === 'up' ? 'Going up' : m.direction === 'down' ? 'Going down' : 'Mixed'}</span>
              </motion.li>
            ))}
          </ul>
        </Block>
      )}
      {b.calendar.length > 0 && (
        <Block title="Coming up" n={b.calendar.length}>
          <ol className="hunt-cal">
            {b.calendar.map((c, i) => (
              <motion.li key={`${c.date}|${c.event}`} className="hunt-cal-row" {...rise(i)}>
                <div className="hunt-cal-when"><span className="mono hunt-cal-date">{dateWords(c.date)}</span><span className="hunt-cal-event">{c.event}</span></div>
                {(c.good || c.bad) && (
                  <div className="hunt-cal-ifs">
                    <div className="hunt-if is-good"><span className="label">If it goes well</span><p>{c.good || '–'}</p></div>
                    <div className="hunt-if is-bad"><span className="label">If it goes badly</span><p>{c.bad || '–'}</p></div>
                  </div>
                )}
              </motion.li>
            ))}
          </ol>
        </Block>
      )}
      {b.watching.length > 0 && (
        <Block title="Stories it is watching" n={b.watching.length}>
          <ul className="hunt-watch">
            {b.watching.map((w, i) => {
              const st = STANCE[w.stance]
              return (
                <motion.li key={w.title} className={`hunt-story is-${w.stance}`} {...rise(i)}>
                  <div className="hunt-story-top"><Pill tone={st.tone} dot>{st.label}</Pill><Tickers list={w.symbols} /></div>
                  <h4 className="hunt-story-title">{w.title}</h4>
                  {w.note && <p className="hunt-story-note">{w.note}</p>}
                </motion.li>
              )
            })}
          </ul>
        </Block>
      )}
      {b.caveats.length > 0 && (
        <aside className="hunt-caveats" aria-label="Caveats">
          <span className="label">Worth knowing</span>
          <ul>{b.caveats.map((c, i) => <li key={i}>{c}</li>)}</ul>
        </aside>
      )}
    </div>
  )
}

/** An old run (notes only): the notes as a readable layout. The first section shows; the rest sit behind "Read all". */
function NotesReadable({ brief }) {
  const [all, setAll] = useState(false)
  const { intro, sections } = useMemo(() => splitSections(parseMarkdown(brief)), [brief])
  const hidden = Math.max(0, sections.length - 1)
  const shown = all ? sections : sections.slice(0, 1)
  return (
    <div className="hunt-notes-read">
      {intro.length > 0 && <div className="hunt-notes-intro">{intro.map((b, i) => <MdBlock key={i} b={b} />)}</div>}
      {shown.map((s, i) => (
        <section key={`${s.title}|${i}`} className="hunt-notes-sec">
          <h3 className="display-tight hunt-notes-title">{s.title}</h3>
          <Markdown blocks={s.blocks} />
        </section>
      ))}
      {!sections.length && !intro.length && <p className="hunt-notes-none">This run left no notes.</p>}
      {hidden > 0 && <button type="button" className="hunt-readall" aria-expanded={all} onClick={() => setAll((v) => !v)}>{all ? 'Show less' : `Read all (${hidden} more ${hidden === 1 ? 'section' : 'sections'})`}</button>}
    </div>
  )
}

/** The raw notes, closed until asked for, drawn as real headings, lists and tables. */
function FullNotes({ brief }) {
  const [open, setOpen] = useState(false)
  const still = useStill()
  return (
    <div className="hunt-fullnotes">
      <button type="button" className="hunt-fullnotes-btn" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        The analyst’s full notes
        <svg className="hunt-fullnotes-chev" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="m2.6 4.4 3.4 3.4 3.4-3.4" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
      </button>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div className="hunt-fullnotes-body" initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} transition={{ duration: still ? 0 : 0.35, ease: EASE }}>
            <div className="hunt-fullnotes-in"><Markdown source={brief} /></div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}

/** One run in full: when it ran and what it cost, then its briefing (or its notes, or the plain reason it failed). */
function RunView({ run, now, play }) {
  const st = runStatus(run)
  const b = briefingModel(run.briefing)
  const facts = runFacts(run, money)
  const at = parseDate(run.at)
  return (
    <div className="hunt-run-view">
      <div className="hunt-run-facts">
        <Pill tone={st.tone} dot>{st.word}</Pill>
        <span className="mono hunt-run-when" title={at ? `${at.toLocaleString('en-GB', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hour12: false })} in New York` : undefined}>Ran {whenWords(run.at, now)}</span>
        {facts.map((f) => <span key={f} className="mono hunt-run-fact">{f}</span>)}
      </div>
      {!run.ok && <p className="hunt-run-fail" role="status">{st.reason}</p>}
      {b ? <Briefing b={b} play={play} /> : run.ok && run.brief ? <NotesReadable brief={run.brief} /> : run.ok ? <p className="hunt-notes-none">This run left no briefing.</p> : null}
      {b && run.brief && <FullNotes brief={run.brief} />}
    </div>
  )
}

/** The earlier runs as a compact list; choosing one opens it in the same layout. */
function RunList({ runs, selected, onSelect, now }) {
  return (
    <ol className="hunt-runlist" aria-label="Runs">
      {runs.map((r) => {
        const st = runStatus(r)
        const ideas = r.ideas_proposed
        return (
          <li key={r.id ?? r.at}>
            <button type="button" className={`hunt-runitem ${selected === (r.id ?? r.at) ? 'is-on' : ''} ${r.ok ? '' : 'is-fail'}`} aria-pressed={selected === (r.id ?? r.at)} onClick={() => onSelect(r.id ?? r.at)}>
              <span className="hunt-runitem-top"><span className="mono hunt-runitem-when">{whenWords(r.at, now)}</span><Pill tone={st.tone} dot>{st.word}</Pill></span>
              <span className="mono hunt-runitem-meta">{r.cost_usd == null ? '–' : money(r.cost_usd, 2)}{ideas != null ? ` · ${ideas} ${ideas === 1 ? 'idea' : 'ideas'}` : ''}</span>
              {!r.ok && st.reason && <span className="hunt-runitem-why">{st.reason}</span>}
            </button>
          </li>
        )
      })}
    </ol>
  )
}

/** "What the analyst saw": the chosen run (the latest at first) as a briefing a non-specialist can read in half a minute, and the earlier runs beside it. */
export const Analyst = memo(function Analyst({ runs, asOf }) {
  const [ref, seen] = useInViewOnce('0px')
  const list = useMemo(() => orderedRuns(runs.data), [runs.data])
  const [pick, setPick] = useState(null)
  const now = asOf ?? new Date()
  const run = list.find((r) => (r.id ?? r.at) === pick) ?? list[0] ?? null
  useEffect(() => { setPick(null) }, [runs.data?.[0]?.id])
  return (
    <Tile id="hunt-runs" eager order={2} strategy="hunt" calm label="What the analyst saw" span={{ base: 12 }} className="hunt-ana">
      <TileHeader kicker="The analyst" title="What the analyst saw" aside={list.length ? <Pill tone="hunt">{list.length} {list.length === 1 ? 'run' : 'runs'}</Pill> : null} />
      <div ref={ref} className="hunt-ana-body">
        {runs.error && !runs.data ? <EmptyState compact tone="error" title="The analyst’s runs could not load" action={{ label: 'Try again', onClick: runs.refresh }} />
          : !runs.data ? <div className="hunt-ana-skel"><Skeleton height={56} radius={14} /><Skeleton height={120} radius={14} /><Skeleton height={120} radius={14} /></div>
          : !run ? <EmptyState compact title="No runs yet" detail="The analyst reads the news a few times each trading day." />
          : (
            <div className={`hunt-ana-grid ${list.length > 1 ? 'has-list' : ''}`}>
              <RunView key={run.id ?? run.at} run={run} now={now} play={seen} />
              {list.length > 1 && <aside className="hunt-ana-side"><h3 className="label">Runs</h3><RunList runs={list} selected={run.id ?? run.at} onSelect={setPick} now={now} /></aside>}
            </div>
          )}
      </div>
    </Tile>
  )
})
