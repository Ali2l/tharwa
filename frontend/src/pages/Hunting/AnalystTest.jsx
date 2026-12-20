import { memo, useMemo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Pill, Delta, DataTable, EmptyState, Skeleton } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { analystTestModel, STATE_WORDS } from './analystTest.js'

const EASE = [0.16, 1, 0.3, 1]
const MARK = {
  pass: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="m3.6 8.4 3 3 5.8-6.6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>,
  fail: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.4 4.4l7.2 7.2M11.6 4.4l-7.2 7.2" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" /></svg>,
  unclear: <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.6 8h6.8" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" /></svg>,
  waiting: null,
}

/** "3 of 10 finished ideas" as ten ticks that fill up: a count, not a score. */
function Progress({ p, play }) {
  const still = useStill()
  const ticks = p.need > 0 && p.need <= 30 ? Array.from({ length: p.need }, (_, i) => i < p.done) : null
  return (
    <div className="at-progress" role="img" aria-label={p.words}>
      <span className="at-progress-words mono">{p.done >= p.need ? <><b>{p.done}</b> finished ideas ({p.need} needed)</> : <><b>{p.done}</b> of {p.need} finished ideas</>}</span>
      {ticks && <span className="at-ticks" aria-hidden="true">{ticks.map((on, i) => <motion.i key={i} className={on ? 'is-on' : ''} initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay: 0.2 + i * 0.03, duration: 0.35, ease: EASE }} />)}</span>}
      {p.extra && <span className="at-progress-extra">{p.extra}</span>}
    </div>
  )
}

/** One of the three questions: its answer in words, its number, and the line it has to pass. */
function Question({ q, i, play }) {
  const still = useStill()
  return (
    <motion.li className={`at-q is-${q.state}`} initial={still ? false : { opacity: 0, y: 12 }} animate={{ opacity: play ? 1 : 0, y: play ? 0 : 12 }} transition={{ delay: 0.15 + i * 0.1, duration: 0.5, ease: EASE }}>
      <div className="at-q-top"><span className="at-q-mark" aria-hidden="true">{MARK[q.state]}</span><span className="at-q-state">{STATE_WORDS[q.state]}</span></div>
      <h3 className="at-q-title">{q.title}</h3>
      <div className="display-tight at-q-value">{q.value ?? '–'}</div>
      <p className="at-q-pass">{q.passLine}</p>
      <p className="at-q-sub">{q.sub}</p>
    </motion.li>
  )
}

const columns = [
  { key: 'title', label: 'Idea', wrap: true, render: (r) => (
    <span className="at-idea"><span className="at-idea-title">{r.title}</span><span className="at-idea-dates mono">{r.opened}{r.closed ? ` – ${r.closed}` : ' – still open'}{r.provisional && <Pill tone="warn">so far</Pill>}</span></span>
  ) },
  { key: 'ret', label: 'Result', align: 'right', sortable: true, sortValue: (r) => r.ret, render: (r) => <Delta value={r.ret == null ? null : r.ret * 100} kind="pct" digits={1} /> },
  { key: 'excess', label: <span title="After trading costs, compared with the S&P 500">Ahead or behind</span>, align: 'right', sortable: true, sortValue: (r) => r.excess, render: (r) => (r.excess == null ? <span className="at-none">{r.provisional ? 'so far' : '–'}</span> : <Delta value={r.excess * 100} kind="pts" digits={1} />) },
  { key: 'pick', label: <span title="How many of the stocks it could have chosen instead did worse than its pick">Its pick</span>, align: 'right', sortable: true, sortValue: (r) => r.pick, hideBelow: 560, render: (r) => (r.pick == null ? <span className="at-none">–</span> : <span className="mono">{r.pickText}<small className="at-small">of the stocks it could have chosen</small></span>) },
  { key: 'wait', label: 'Waiting for a sign', hideBelow: 860, render: (r) => (r.waitText ? <span className={r.wait >= 0 ? 'up' : 'down'}>{r.waitText}</span> : <span className="at-none">–</span>) },
]

/** "Is the analyst worth it?": a test fixed before any results, in three questions, with the ideas behind it. Not available yet on an older bot. */
export const AnalystTest = memo(function AnalystTest({ poll }) {
  const [ref, seen] = useInViewOnce('0px')
  const m = useMemo(() => analystTestModel(poll.data), [poll.data])
  const loading = !poll.data && !poll.error
  return (
    <Tile id="hunt-test" eager order={5} strategy="hunt" calm label="Is the analyst worth it?" span={{ base: 12 }} className="at">
      <TileHeader kicker="A test fixed before any results" title="Is the analyst worth it?" aside={m ? <Pill tone={m.tag.tone} dot>{m.tag.label}</Pill> : null} />
      <div ref={ref} className="at-body">
        {loading ? <div className="at-skel"><Skeleton height={48} radius={12} /><Skeleton height={140} radius={14} /></div>
          : !m ? <p className="at-na">The test is not available yet. It will show here once the bot sends it.</p>
          : (
            <>
              <p className="display-tight at-lead">{m.summary}</p>
              <Progress p={m.progress} play={seen} />
              <ul className="at-qs">{m.questions.map((q, i) => <Question key={q.key} q={q} i={i} play={seen} />)}</ul>
              {m.money && <p className="at-money mono">{m.money}</p>}
              {m.wait && <p className="at-wait">{m.wait}</p>}
              {m.ideas.length > 0
                ? <div className="at-table"><DataTable caption="The ideas behind the test" columns={columns} rows={m.ideas} rowKey="id" dense pageKey="analyst-ideas" /></div>
                : <EmptyState compact title="No finished ideas yet." detail="The first one is counted when an idea closes." />}
              <div className="at-rule">{m.rule.map((l) => <p key={l}>{l}</p>)}</div>
            </>
          )}
      </div>
    </Tile>
  )
})
