import { memo } from 'react'
import { Tile, AuroraSurface, Pill, Skeleton } from '../../components'
import { heroWords, windowWords } from '../../data/readiness.js'
import { accountBadge } from '../../data/strategies.js'
import { useShellData } from '../../state/ShellData.jsx'
import { stamp } from '../../utils/figures.js'

const Count = ({ n, label, tone }) => (
  <div className={`rd-hcount ${tone ? `is-${tone}` : ''}`}>
    <dd className="display-tight rd-hcount-n">{n}</dd>
    <dt className="label rd-hcount-label">{label}</dt>
  </div>
)

/** The facts, plainly: how many checks are met, not yet met and need a look; when they were computed; what window they look at; and the fixed sentence. */
export const Hero = memo(function Hero({ model, loading, paused }) {
  const { overview } = useShellData()
  const badge = overview.data ? accountBadge(overview.data) : null
  const c = model?.counts
  return (
    <Tile eager order={0} flush beam spot="190 200 255" label="Readiness facts" span={{ base: 12 }} className="rd-hero">
      <AuroraSurface paused={paused} />
      <div className="rd-hero-body">
        <div className="rd-hero-top">
          <div>
            <div className="label rd-hero-label">Readiness</div>
            <div className="rd-hero-asof mono">{model?.asOf ? `Facts computed ${stamp(model.asOf, { zone: true })}` : loading ? '' : '–'}</div>
          </div>
          <div className="rd-hero-pills">
            {model?.windowDays ? <Pill tone="neutral">{windowWords(model.windowDays)}</Pill> : null}
            {badge && <Pill tone={badge.tone} dot title={badge.hint}>{badge.label}</Pill>}
          </div>
        </div>
        {loading || !c ? <Skeleton width="min(70%, 560px)" height={64} radius={16} className="rd-hero-skel" />
          : (
            <>
              <h2 className="display-tight rd-hero-line" aria-label={heroWords(c)}>{heroWords(c)}</h2>
              <dl className="rd-hcounts">
                <Count n={c.done} label="Met" />
                <Count n={c.not_yet} label="Not yet" />
                <Count n={c.attention} label={c.attention === 1 ? 'Needs a look' : 'Need a look'} tone={c.attention ? 'warn' : ''} />
              </dl>
            </>
          )}
        <p className="rd-disclaimer">{model?.disclaimer || (loading ? '' : 'These are facts about the bot and its record. They are not advice and do not predict profit.')}</p>
      </div>
    </Tile>
  )
})
