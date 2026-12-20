import { useMemo, useState } from 'react'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { analystTestModel } from '../Hunting/analystTest.js'
import { useHuntPolling, useUI, usePaletteCommands } from '../../state/ShellData.jsx'
import { PageHeader, Seg, Tile, Skeleton, EmptyState } from '../../components'
import { FILTERS, filterCounts, filterGroups, readinessModel } from '../../data/readiness.js'
import { Hero } from './Hero.jsx'
import { Group } from './Group.jsx'
import './readiness.css'

const SPAN = { machine: { base: 12, xl: 6 }, strategies: { base: 12, xl: 6 } }

/** Readiness: what is ready and what is not, as facts. No score, no percentage, no verdict. */
export default function Readiness() {
  const ui = useUI()
  const poll = usePolling('readiness', api.getReadiness)
  const analystPoll = useHuntPolling('analyst-test', api.getAnalystTest)
  const analyst = useMemo(() => analystTestModel(analystPoll.data), [analystPoll.data])
  const extras = useMemo(() => (analyst ? { evidence_hunting: { tag: analyst.tag, summary: analyst.summary } } : undefined), [analyst])
  const [filter, setFilter] = useState('all')
  const model = useMemo(() => (poll.data ? readinessModel(poll.data) : null), [poll.data])
  const shown = useMemo(() => (model ? filterGroups(model.groups, filter) : []), [model, filter])
  const counts = model ? filterCounts(model.counts, model.total) : null
  const options = useMemo(() => FILTERS.map((f) => ({ value: f.value, label: <>{f.label} {counts && <b className="rd-seg-n">{counts[f.value]}</b>}</> })), [counts])
  const commands = useMemo(() => FILTERS.map((f) => ({ id: `rd-${f.value}`, label: `Readiness: show ${f.value === 'all' ? 'everything' : f.label.toLowerCase()}`, keywords: 'filter checks', run: () => setFilter(f.value) })), [])
  usePaletteCommands('Readiness', commands)

  const failed = poll.error && !poll.data
  const loading = !poll.data && !failed
  return (
    <>
      <PageHeader title="Readiness" />
      <div className="bento rd-page">
        {failed ? <Tile eager span={{ base: 12 }}><EmptyState tone="error" title="The readiness facts could not load" detail={poll.error.message} action={{ label: 'Try again', onClick: poll.refresh }} /></Tile>
          : (
            <>
              <Hero model={model} loading={loading} paused={ui.paused} />
              {loading ? [0, 1].map((i) => <Tile key={i} eager order={i + 1} span={{ base: 12, xl: 6 }}><Skeleton height={320} radius={18} /></Tile>)
                : !model.ready || !model.total ? <Tile eager calm span={{ base: 12 }}><EmptyState title="No readiness facts yet." detail="They appear once the bot has saved its first records." /></Tile>
                : (
                  <>
                    <div className="rd-filter"><span className="label">Show</span><div className="rd-filter-seg"><Seg label="Show checks" size="sm" value={filter} onChange={setFilter} options={options} /></div></div>
                    {shown.length ? shown.map((g, i) => <Group key={g.key} group={g} order={i + 1} span={SPAN[g.key] ?? { base: 12 }} extras={extras} />)
                      : <Tile eager calm span={{ base: 12 }}><EmptyState compact title="Nothing in this view." action={{ label: 'Show all', onClick: () => setFilter('all') }} /></Tile>}
                  </>
                )}
            </>
          )}
      </div>
    </>
  )
}
