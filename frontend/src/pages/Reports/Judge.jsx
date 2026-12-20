import { memo, useId } from 'react'
import { motion } from 'motion/react'
import { Tile, TileHeader, Delta, Pill, Sparkline } from '../../components'
import { useInViewOnce, useStill } from '../../hooks/ui.jsx'
import { finiteNumber } from '../../utils/format.js'
import { dayMonth, money, num } from '../../utils/figures.js'
import { spendOf, trackOf, weekKey, weekShort } from './derive.js'
import { Fig } from './Fig.jsx'

const EASE = [0.16, 1, 0.3, 1]
const CONVICTION = { high: 'High', medium: 'Medium', low: 'Low' }
const pctText = (v) => (v == null ? '–' : `${num(v, 0)}%`) // a level: no sign

/** Hit rate as a glowing fuchsia ring that draws in (share of scored ideas that beat their benchmark). */
function HitRing({ value, size = 128, play }) {
  const still = useStill()
  const uid = useId().replace(/:/g, '')
  const v = finiteNumber(value)
  const stroke = 10, r = (size - stroke) / 2 - 4, c = 2 * Math.PI * r
  const frac = v == null ? 0 : Math.max(0, Math.min(1, v / 100))
  return (
    <div className="rp-ring" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true" style={{ overflow: 'visible' }}>
        <defs>
          <linearGradient id={`${uid}-g`} x1="0" y1="0" x2="1" y2="1"><stop offset="0" className="rp-ring-stop-a" /><stop offset="1" className="rp-ring-stop-b" /></linearGradient>
          <filter id={`${uid}-b`} x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="6" /></filter>
        </defs>
        <g transform={`rotate(-90 ${size / 2} ${size / 2})`}>
          <circle cx={size / 2} cy={size / 2} r={r} fill="none" className="rp-ring-track" strokeWidth={stroke} />
          {[0, 0.25, 0.5, 0.75].map((t) => <line key={t} className="rp-ring-tick" x1={size / 2 + (r + 9) * Math.cos(t * 2 * Math.PI)} y1={size / 2 + (r + 9) * Math.sin(t * 2 * Math.PI)} x2={size / 2 + (r + 13) * Math.cos(t * 2 * Math.PI)} y2={size / 2 + (r + 13) * Math.sin(t * 2 * Math.PI)} />)}
          {v != null && frac > 0 && <>
            <motion.circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={`url(#${uid}-g)`} strokeWidth={stroke + 4} strokeLinecap="round" strokeDasharray={c} opacity="0.55" filter={`url(#${uid}-b)`}
              initial={still ? false : { strokeDashoffset: c }} animate={{ strokeDashoffset: c * (1 - (play ? frac : 0)) }} transition={{ delay: 0.5, duration: 1.5, ease: [0.65, 0, 0.35, 1] }} />
            <motion.circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={`url(#${uid}-g)`} strokeWidth={stroke} strokeLinecap="round" strokeDasharray={c}
              initial={still ? false : { strokeDashoffset: c }} animate={{ strokeDashoffset: c * (1 - (play ? frac : 0)) }} transition={{ delay: 0.5, duration: 1.5, ease: [0.65, 0, 0.35, 1] }} />
          </>}
        </g>
      </svg>
      <div className="rp-ring-centre">
        <Fig text={pctText(v)} size="lg" delay={0.6} />
        <span className="rp-ring-label" title="Finished ahead of what it is compared with">did better</span>
      </div>
    </div>
  )
}

/** Spend per week across the stored reports (oldest to newest), the chosen week lit. Shown only with two or more weeks. */
function SpendBars({ weeks, current, play }) {
  const still = useStill()
  const list = [...weeks].reverse().map((w) => ({ key: weekKey(w), label: weekShort(w), usd: finiteNumber(w.judge_spend_usd) }))
  const max = Math.max(0, ...list.map((x) => x.usd ?? 0))
  if (list.length < 2 || max <= 0) return null
  return (
    <div className="rp-spendbars" role="img" aria-label={`Spend per week: ${list.map((x) => `${x.label} ${money(x.usd, 2)}`).join(', ')}`}>
      {list.map((x, i) => (
        <span key={x.key} className={`rp-spendbar ${x.key === current ? 'is-on' : ''}`} title={`${x.label}: ${money(x.usd, 2)}`}>
          <motion.i style={{ height: `${x.usd == null ? 0 : Math.max(4, (x.usd / max) * 100)}%`, originY: 1 }} initial={still ? false : { scaleY: 0 }} animate={{ scaleY: play ? 1 : 0 }} transition={{ delay: 0.3 + i * 0.05, duration: 0.7, ease: EASE }} />
        </span>
      ))}
    </div>
  )
}

/** The AI judge: its running track record (hit rate, average against the benchmark, by conviction) and what it cost that week. */
export const Judge = memo(function Judge({ week, weeks, cap }) {
  const [ref, seen] = useInViewOnce()
  const still = useStill()
  const t = trackOf(week)
  const s = spendOf(week)
  const capUsd = finiteNumber(cap)
  const hitHistory = [...weeks].reverse().map((w) => trackOf(w).hitRate)
  const showHistory = hitHistory.filter((v) => v != null).length >= 2
  return (
    <Tile order={4} strategy="hunt" label="The analyst" className="rp-judge-tile">
      <div ref={ref} className="rp-judge-in">
        <TileHeader kicker={week?.week_end ? `The analyst · as of ${dayMonth(String(week.week_end).slice(0, 10))}` : 'The analyst'} title="Track record" aside={t.count == null ? null : <Pill tone="hunt">{`${num(t.count, 0)} ${t.count === 1 ? 'idea' : 'ideas'} finished`}</Pill>} />
        <div className="rp-judge-grid">
          <section className="rp-jsec rp-track" aria-label="Hit rate">
            <HitRing value={t.hitRate} play={seen} />
            <dl className="rp-track-figs">
              <div><dt className="label" title="How far ahead of, or behind, what the ideas were compared with">Average ahead or behind</dt><dd><Delta value={t.meanExcess} kind="pts" digits={2} size="lg" /></dd></div>
              {showHistory && <div><dt className="label">By week</dt><dd><Sparkline data={hitHistory} color="var(--hunt)" height={40} play={seen} /></dd></div>}
            </dl>
          </section>
          <section className="rp-jsec" aria-label="By confidence">
            <div className="label rp-jsec-label" title="How sure the analyst said it was when it wrote the idea">By confidence</div>
            <div className="rp-conv-head" aria-hidden="true"><span /><span>Ideas</span><span>Did better</span><span /><span>Average</span></div>
            <ul className="rp-conv">
              {t.by.map((c, i) => (
                <li key={c.key} className={`rp-conv-row rp-conv--${c.key}`}>
                  <span className="rp-conv-name">{CONVICTION[c.key]}</span>
                  <span className="rp-conv-n mono">{c.count == null ? '–' : num(c.count, 0)}</span>
                  <span className="rp-conv-track" role="img" aria-label={`${CONVICTION[c.key]} confidence: ${pctText(c.hitRate)} did better`}>
                    <motion.i style={{ width: `${c.hitRate == null ? 0 : Math.max(0, Math.min(100, c.hitRate))}%` }} initial={still ? false : { scaleX: 0 }} animate={{ scaleX: seen ? 1 : 0 }} transition={{ delay: 0.7 + i * 0.1, duration: 0.9, ease: EASE }} />
                  </span>
                  <span className="rp-conv-hit mono">{pctText(c.hitRate)}</span>
                  <span className="rp-conv-ex"><Delta value={c.meanExcess} kind="pts" digits={2} size="sm" /></span>
                </li>
              ))}
            </ul>
          </section>
          <section className="rp-jsec rp-spend" aria-label="Spend">
            <div className="label rp-jsec-label">Spend this week</div>
            <div className="rp-spend-main"><Fig text={money(s.usd, 2)} size="xl" delay={0.8} /></div>
            <dl className="rp-spend-figs">
              <div><dt>Runs</dt><dd className="mono">{s.runs == null ? '–' : num(s.runs, 0)}</dd></div>
              <div><dt>Per run</dt><dd className="mono">{money(s.perRun, 2)}</dd></div>
              {capUsd != null && <div><dt>Daily cap</dt><dd className="mono">{money(capUsd, capUsd % 1 ? 2 : 0)}</dd></div>}
            </dl>
            <SpendBars weeks={weeks} current={week ? weekKey(week) : null} play={seen} />
          </section>
        </div>
      </div>
    </Tile>
  )
})
