import { memo } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, BarChart, Pill, EmptyState, Skeleton } from '../../components'
import { useStill } from '../../hooks/ui.jsx'
import { num, pct, pts } from '../../utils/figures.js'
import { Conviction } from './bits.jsx'
import { trackRecord } from './derive.js'

/** How the judge's closed ideas turned out: count, how many beat the benchmark, averages, each idea, and by conviction. */
export const TrackRecord = memo(function TrackRecord({ list, loading, play }) {
  const still = useStill()
  const tr = trackRecord(list)
  // nothing has closed: one quiet line, so the room goes to the analyst's briefing
  if (!loading && !tr.count) {
    return (
      <Tile id="hunt-track" order={6} strategy="hunt" calm label="Track record" span={{ base: 12 }} className="hunt-tr-line">
        <span className="label">Track record</span>
        <p>No closed ideas yet. The record starts when the first idea closes.</p>
      </Tile>
    )
  }
  return (
    <Tile id="hunt-track" order={6} strategy="hunt" label="Track record" span={{ base: 12 }} className="hunt-tr">
      <TileHeader kicker="The analyst" title="Track record" aside={tr.count ? <Pill tone="hunt">{tr.count} closed</Pill> : null} />
      {loading ? <div className="hunt-tr-skel"><Skeleton height={64} radius={12} /><Skeleton height={150} radius={12} /></div>
        : !tr.count ? <EmptyState compact title="No closed ideas yet" />
        : (
          <>
            <dl className="hunt-tr-stats">
              <div className="hunt-tr-stat">
                <dt className="label" title="Finished ahead of the S&P 500">Did better</dt>
                <dd className="display-tight hunt-tr-num">{tr.beat}<span className="hunt-tr-of">of {tr.count}</span></dd>
                <dd className="hunt-tr-dots" aria-hidden="true">
                  {Array.from({ length: tr.count }, (_, i) => (
                    <motion.i key={i} className={i < tr.beat ? 'is-on' : ''} initial={still ? false : { scale: 0 }} animate={{ scale: play ? 1 : 0 }} transition={{ delay: 0.3 + i * 0.08, type: 'spring', stiffness: 420, damping: 20 }} />
                  ))}
                </dd>
              </div>
              <div className="hunt-tr-stat"><dt className="label">Average result</dt><dd className={`display-tight hunt-tr-num ${tone(tr.meanResult)}`}>{pct(tr.meanResult, 1)}</dd></div>
              <div className="hunt-tr-stat"><dt className="label" title="How far ahead of, or behind, the S&P 500 the ideas finished, on average">Average ahead or behind</dt><dd className={`display-tight hunt-tr-num ${tone(tr.meanRel)}`}>{pts(tr.meanRel, 2)}</dd></div>
            </dl>
            <div className="hunt-tr-charts">
              <figure className="hunt-tr-fig">
                <figcaption className="label">Each idea ahead or behind the S&P 500 · pts</figcaption>
                <BarChart data={tr.bars} height={132} format={(n) => pts(n, 1)} play={play} />
              </figure>
              <figure className="hunt-tr-fig">
                <figcaption className="label">By confidence · ahead or behind the S&P 500</figcaption>
                <ConvictionStrips by={tr.by} play={play} />
              </figure>
            </div>
          </>
        )}
    </Tile>
  )
})

const tone = (v) => (v == null || Math.abs(v) < 0.05 ? 'flat' : v > 0 ? 'up' : 'down')

/** One row per conviction: each closed idea as a dot on a shared vs-benchmark axis, the average as a bar from zero. */
function ConvictionStrips({ by, play }) {
  const still = useStill()
  const vals = by.flatMap((b) => b.items.map((i) => Math.abs(i.rel)))
  const D = Math.max(5, Math.ceil(Math.max(0, ...vals) / 5) * 5)
  const at = (v) => 50 + (v / D) * 50
  return (
    <div className="hunt-cs">
      <div className="hunt-cs-scale mono" aria-hidden="true"><span>{pts(-D, 0)}</span><span>0</span><span>{pts(D, 0)}</span></div>
      <ul>
        {by.map((b, r) => (
          <li key={b.key} className="hunt-cs-row" aria-label={`${b.key} confidence: ${b.count} closed, ${b.beat} did better, average ${b.mean == null ? 'none' : pts(b.mean, 1)}`}>
            <Conviction value={b.key} className="hunt-cs-conv" />
            <span className="hunt-cs-track" aria-hidden="true">
              <i className="hunt-cs-zero" />
              {b.mean != null && (
                <motion.i className={`hunt-cs-mean ${b.mean >= 0 ? 'is-up' : 'is-down'}`} style={b.mean >= 0 ? { left: '50%', width: `${(b.mean / D) * 50}%`, originX: 0 } : { right: '50%', width: `${(-b.mean / D) * 50}%`, originX: 1 }}
                  initial={still ? false : { scaleX: 0 }} animate={{ scaleX: play ? 1 : 0 }} transition={{ delay: 0.4 + r * 0.12, duration: 0.8, ease: [0.16, 1, 0.3, 1] }} />
              )}
              {b.items.map((it, k) => (
                <motion.span key={it.id} className={`hunt-cs-dot ${it.rel >= 0 ? 'is-up' : 'is-down'}`} style={{ left: `${at(it.rel)}%` }} title={`${it.title ?? 'Idea'} · ${pts(it.rel, 1)}`}
                  initial={still ? false : { opacity: 0, scale: 0.3 }} animate={{ opacity: play ? 1 : 0, scale: play ? 1 : 0.3 }} transition={{ delay: 0.7 + r * 0.12 + k * 0.06, type: 'spring', stiffness: 380, damping: 18 }} />
              ))}
            </span>
            <span className="hunt-cs-fig mono">
              <span className={tone(b.mean)}>{b.mean == null ? '–' : pts(b.mean, 1)}</span>
              <span className="hunt-cs-n">{b.count ? `${b.beat} of ${num(b.count, 0)}` : 'none'}</span>
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}
