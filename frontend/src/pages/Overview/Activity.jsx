import { memo, useMemo } from 'react'
import { Tile, TileHeader, Wire, Pill } from '../../components'
import { useNow } from '../../hooks/ui.jsx'
import { useShellData } from '../../state/ShellData.jsx'
import { strategyState } from '../../data/strategies.js'
import { nextUtcDaily } from '../../design/markets.js'
import { countdown } from '../../utils/figures.js'
import { judgeFailureItem, toWireItems } from '../../data/derive.js'

/** The live badge: a pulsing dot and the time to the next crypto run. A leaf, so the clock re-renders only this. */
function LiveRun() {
  const now = useNow()
  const { settings, overview } = useShellData()
  if (strategyState('crypto', overview.data, settings.data) === 'off') return <Pill tone="neutral">Crypto off</Pill>
  const next = nextUtcDaily(now, settings.data?.crypto_swing?.run_after_utc ?? '00:05')
  return <Pill tone="up" dot live>Live · crypto run in <span className="mono">{countdown(next.getTime() - now.getTime(), false)}</span></Pill>
}

/** Latest activity as a wire feed: plain sentences, newest first. A failed AI judge run sits at the top, in amber. */
export const Activity = memo(function Activity({ items, judgeRuns, now, play }) {
  const rows = useMemo(() => {
    const list = toWireItems(items).slice(0, 7)
    const fail = judgeFailureItem(judgeRuns)
    return fail ? [fail, ...list.slice(0, 6)] : list
  }, [items, judgeRuns])
  return (
    <Tile eager={false} order={8} spot="61 242 166" label="Latest activity" span={{ base: 12 }} className="ov-act-tile">
      <TileHeader kicker="What the bot did" title="Latest activity" aside={<LiveRun />} />
      <div className="ov-act-body"><Wire items={rows} now={now} play={play} /></div>
    </Tile>
  )
})
