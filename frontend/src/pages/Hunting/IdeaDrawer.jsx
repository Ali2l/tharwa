import { useRef } from 'react'
import { motion } from 'motion/react'
import { api } from '../../api.js'
import { useHuntPolling } from '../../state/ShellData.jsx'
import { Drawer, Markdown, Button, Pill, Chip, Delta, Timeline, EmptyState, Skeleton } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { dayMonth, num, pct, pts } from '../../utils/figures.js'
import { Conviction, Fig, KindPill } from './bits.jsx'
import { toPlain } from '../../data/markdown.js'
import { STATUS_NOTE, eventItems, groupOf, ideaFigures, nyDay, toDate } from './derive.js'

const KICKER = { waiting: 'Waiting for a sign', open: 'Open idea', closed: 'Closed idea' }

/** The full idea at #/hunt/:id, over the board. Previous/next follow the board order. */
export function IdeaDrawer({ id, order, asOf, onClose, onGo }) {
  const keep = useRef(id)
  if (id != null) keep.current = id
  const showId = id ?? keep.current
  const idx = order.findIndex((t) => String(t.id) === String(showId))
  const summary = idx >= 0 ? order[idx] : null
  const prev = idx > 0 ? order[idx - 1] : null
  const next = idx >= 0 && idx < order.length - 1 ? order[idx + 1] : null
  const group = summary ? groupOf(summary.status) : null
  return (
    <Drawer open={id != null} onClose={onClose} width={680}
      kicker={group ? KICKER[group] : 'Idea'} title={summary?.proposal?.title ?? 'Idea'}
      footer={order.length > 1 && idx >= 0 ? (
        <div className="hunt-dr-nav">
          <Button size="sm" disabled={!prev} onClick={() => prev && onGo(prev.id)} aria-label={prev ? `Previous idea: ${prev.proposal?.title}` : 'No previous idea'}>{'‹'} Previous</Button>
          <span className="mono hunt-dr-pos">{idx + 1} of {order.length}</span>
          <Button size="sm" disabled={!next} onClick={() => next && onGo(next.id)} aria-label={next ? `Next idea: ${next.proposal?.title}` : 'No next idea'}>Next {'›'}</Button>
        </div>
      ) : null}>
      {showId != null && <IdeaDetail key={showId} id={showId} summary={summary} asOf={asOf} />}
    </Drawer>
  )
}

function IdeaDetail({ id, summary, asOf }) {
  const detail = useHuntPolling(`thesis-${id}`, () => api.getThesis(id))
  const t = detail.data ?? summary
  if (!t) {
    if (detail.error) return <EmptyState tone={detail.error.status === 404 ? 'quiet' : 'error'} title={detail.error.status === 404 ? 'No such idea' : 'Idea could not load'} action={detail.error.status === 404 ? undefined : { label: 'Try again', onClick: detail.refresh }} />
    return <div className="hunt-dr-skel"><Skeleton height={28} width="50%" /><Skeleton height={90} radius={14} /><Skeleton height={160} radius={14} /></div>
  }
  const p = t.proposal ?? {}
  const f = ideaFigures(t, asOf)
  const dl = toDate(p.deadline)
  const note = STATUS_NOTE[t.status]
  const story = String(p.story ?? '').trim()
  const events = detail.data ? eventItems(detail.data.events) : null
  return (
    <div className="hunt-dr">
      <div className="hunt-dr-tags">
        <KindPill kind={p.kind} />
        <Pill tone="neutral" className="hunt-dr-conv"><Conviction value={p.conviction} word={false} />{`${p.conviction ?? '–'} confidence`}</Pill>
        {t.active_scenario && <Pill tone="hunt">{t.active_scenario}</Pill>}
        {note && <Pill tone="warn">{note}</Pill>}
      </div>

      <dl className="hunt-dr-figs">
        {f.group === 'waiting' && <>
          <Fig label="Deadline"><span className="mono">{dl ? dayMonth(dl) : '–'}</span></Fig>
          <Fig label="Left"><span className="mono">{f.left == null ? '–' : f.left >= 0 ? `${f.left} days` : 'past'}</span></Fig>
          <Fig label="Created"><span className="mono">{nyDay(t.created_at)}</span></Fig>
          <Fig label="Planned hold"><span className="mono">{p.holding_days == null ? '–' : `${num(p.holding_days, 0)} days`}</span></Fig>
        </>}
        {f.group === 'open' && <>
          <Fig label="So far"><Delta value={f.result} kind="pct" digits={1} size="lg" /></Fig>
          <Fig label="Ahead or behind"><Delta value={f.rel} kind="pts" size="lg" /></Fig>
          <Fig label="Held"><span className="mono hunt-dr-big">{f.days == null ? '–' : `${f.days} days`}</span></Fig>
          <Fig label="Deadline"><span className="mono hunt-dr-big">{dl ? dayMonth(dl) : '–'}</span>{f.left != null && f.left >= 0 && <span className="mono hunt-dr-small">in {f.left} days</span>}</Fig>
        </>}
        {f.group === 'closed' && <>
          <Fig label="Result"><Delta value={f.result} kind="pct" digits={1} size="lg" /></Fig>
          <Fig label="Ahead or behind"><Delta value={f.rel} kind="pts" size="lg" /></Fig>
          <Fig label="Held"><span className="mono hunt-dr-big">{f.days == null ? '–' : `${f.days} days`}</span></Fig>
          <Fig label="Closed"><span className="mono hunt-dr-big">{nyDay(t.closed_at)}</span></Fig>
        </>}
      </dl>

      {f.group !== 'waiting' && (
        <section className="hunt-dr-sec">
          <h3 className="label hunt-dr-h">{f.group === 'closed' ? 'Score' : 'Against the S&P 500'}</h3>
          <Versus idea={f.result} bench={f.bench} rel={f.rel} happened={f.group === 'closed' ? f.happened : null} />
        </section>
      )}

      {story && (
        <section className="hunt-dr-sec">
          <h3 className="label hunt-dr-h">Story</h3>
          <Markdown className="hunt-dr-story" source={story} />
        </section>
      )}

      {(p.scenarios ?? []).length > 0 && (
        <section className="hunt-dr-sec">
          <h3 className="label hunt-dr-h">Scenarios <span className="mono">{p.scenarios.length}</span></h3>
          <ul className="hunt-dr-scen">
            {p.scenarios.map((s) => {
              const on = t.active_scenario && s.name === t.active_scenario
              return (
                <li key={s.name} className={`hunt-scen ${on ? 'is-on' : ''}`}>
                  <div className="hunt-scen-head"><span className="hunt-scen-name">{s.name}</span>{on && <Pill tone="hunt" dot>Active</Pill>}</div>
                  {s.description && <p className="hunt-scen-desc">{toPlain(s.description)}</p>}
                  <ul className="hunt-scen-picks">
                    {(s.picks ?? []).map((pk) => <li key={pk.symbol}><Chip strategy="hunt">{pk.symbol}</Chip><span>{toPlain(pk.reason)}</span></li>)}
                  </ul>
                </li>
              )
            })}
          </ul>
        </section>
      )}

      <section className="hunt-dr-sec">
        <dl className="hunt-dr-facts">
          <div className="hunt-fact"><dt className="label">The sign</dt><dd className="hunt-fact-text">{p.trigger ? toPlain(p.trigger) : '–'}</dd></div>
          <div className="hunt-fact is-wrong"><dt className="label">Wrong if</dt><dd className="hunt-fact-text">{p.proven_wrong_if ? toPlain(p.proven_wrong_if) : '–'}</dd></div>
          <div className="hunt-fact is-row"><dt className="label">Deadline</dt><dd className="mono">{dl ? dayMonth(dl) : '–'}</dd></div>
          <div className="hunt-fact is-row"><dt className="label">Planned hold</dt><dd className="mono">{p.holding_days == null ? '–' : `${num(p.holding_days, 0)} days`}</dd></div>
        </dl>
      </section>

      <section className="hunt-dr-sec">
        <h3 className="label hunt-dr-h">What happened</h3>
        {events ? <Timeline items={events} now={asOf} /> : detail.error ? <EmptyState compact tone="error" title="Events could not load" action={{ label: 'Try again', onClick: detail.refresh }} /> : <div className="hunt-dr-skel">{[0, 1, 2].map((i) => <Skeleton key={i} height={34} radius={8} />)}</div>}
      </section>
    </div>
  )
}

/** The idea and its benchmark as two bars from zero on one scale, with the difference. */
function Versus({ idea, bench, rel, happened }) {
  const still = useStill()
  const D = Math.max(5, Math.ceil(Math.max(Math.abs(idea ?? 0), Math.abs(bench ?? 0)) / 5) * 5)
  const rows = [{ k: 'Idea', v: idea, cls: 'is-idea' }, { k: 'S&P 500', v: bench, cls: 'is-bench' }]
  return (
    <div className="hunt-vs">
      {rows.map((r, i) => (
        <div key={r.k} className={`hunt-vs-row ${r.cls}`}>
          <span className="hunt-vs-k">{r.k}</span>
          <span className="hunt-vs-track" aria-hidden="true">
            <i className="hunt-vs-zero" />
            {r.v != null && <motion.i className={`hunt-vs-bar ${r.v < 0 ? 'is-neg' : ''}`} style={r.v >= 0 ? { left: '50%', width: `${(r.v / D) * 50}%`, originX: 0 } : { right: '50%', width: `${(-r.v / D) * 50}%`, originX: 1 }}
              initial={still ? false : { scaleX: 0 }} animate={{ scaleX: 1 }} transition={{ delay: 0.2 + i * 0.12, duration: 0.8, ease: [0.16, 1, 0.3, 1] }} />}
          </span>
          <span className={`hunt-vs-v mono ${r.v == null ? 'flat' : r.v < 0 ? 'down' : 'up'}`}>{pct(r.v, 1)}</span>
        </div>
      ))}
      <div className="hunt-vs-foot">
        <span className={`mono hunt-vs-rel ${rel == null ? 'flat' : rel < 0 ? 'down' : 'up'}`}>{pts(rel, 1)}</span>
        {happened != null && <Pill tone={happened ? 'up' : 'down'} dot>{happened ? 'Scenario happened' : 'Scenario did not happen'}</Pill>}
      </div>
    </div>
  )
}
