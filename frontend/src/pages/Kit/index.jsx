import { useMemo, useState } from 'react'
import { api } from '../../api.js'
import usePolling from '../../hooks/usePolling.js'
import { useShellData, useValueSeries } from '../../state/ShellData.jsx'
import { useInViewOnce } from '../../hooks/ui.jsx'
import {
  PageHeader, Tile, TileHeader, Pill, StatePill, StrategyBadge, Button, Seg, Tabs, TabPanel, Drawer, ConfirmDialog, StrategyControl, Icon, EmptyState, Skeleton, Stat, StatRow, KeyValue,
  Tooltip, TableToolbar, BarList, RankBar, Meter, BarChart, StatusGrid, Timeline, Chip, DataTable, Delta, BigNumber, Sparkline, AreaChart, Wire, Ring, HeatMap, HeatLegend, ProChart,
} from '../../components'
import { performanceRows, toWireItems } from '../../data/derive.js'
import { valueSeries } from '../../data/series.js'
import { money, num, pct } from '../../utils/figures.js'
import { tok } from '../../design/tokens.js'
import './kit.css'

/* The kit: every shared component in its data, loading, empty and error states. Hidden route #/kit (not in the navigation).
   It is the designers' visual reference and a regression check: if a shared change breaks something, it shows here. */
function Section({ id, title, span = { base: 12, xl: 6 }, children, order = 1 }) {
  return (
    <Tile eager order={order} span={span} label={title} className="kit-tile" id={id}>
      <TileHeader kicker="Component" title={title} />
      <div className="kit-body">{children}</div>
    </Tile>
  )
}
const States = ({ children }) => <div className="kit-states">{children}</div>
const Cap = ({ children }) => <div className="label kit-cap">{children}</div>

export default function Kit() {
  const { hold, crypto, system, theses, intraday } = useShellData()
  const activity = usePolling('kit-activity', () => api.getActivity(6))
  const reports = usePolling('kit-reports', api.getReports)
  const history = usePolling('kit-history', api.getHistory)
  const total = useValueSeries('total', history) // daily once it has 10 days, intraday before
  const totalRows = useMemo(() => (total.points ? performanceRows(total.points) : null), [total])
  const intraRows = useMemo(() => performanceRows(valueSeries({ key: 'total', daily: [], intraday: intraday.data }).points), [intraday.data]) // always the intraday kind
  const lineSeries = useMemo(() => [
    { key: 'bench', label: 'Benchmark', color: tok('--bench'), kind: 'line', dashed: true },
    { key: 'hold', label: 'Hold', color: tok('--hold'), kind: 'line' },
    { key: 'crypto', label: 'Crypto', color: tok('--crypto'), kind: 'line' },
    { key: 'portfolio', label: 'Portfolio', color: tok('--accent'), kind: 'area' },
  ], [])
  const [seg, setSeg] = useState('a')
  const [tab, setTab] = useState('one')
  const [drawer, setDrawer] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [filter, setFilter] = useState('')
  const [sel, setSel] = useState(null)
  const [ref, seen] = useInViewOnce()
  const stocks = hold.data?.positions ?? []
  const shown = stocks.filter((p) => p.symbol.toLowerCase().includes(filter.toLowerCase()))
  const cols = useMemo(() => [
    { key: 'symbol', label: 'Symbol', sortable: true, render: (p) => <Chip strategy="hold">{p.symbol}</Chip> },
    { key: 'weight_pct', label: 'Weight', align: 'right', sortable: true, render: (p) => `${num(p.weight_pct, 2)}%` },
    { key: 'last_price', label: 'Price', align: 'right', hideBelow: 520, render: (p) => num(p.last_price, 2) },
    { key: 'pnl_pct', label: 'Since bought', align: 'right', sortable: true, render: (p) => <Delta value={p.pnl_pct} kind="pct" digits={1} /> },
  ], [])
  const monthly = (reports.data?.monthly ?? []).map((m) => ({ label: `${String(m.month).slice(2)} ${String(m.sleeve ?? '')[0] ?? ''}`, value: m.return_pct }))
  const health = Object.entries(system.data?.health ?? {}).map(([k, ok]) => ({ key: k, label: k[0].toUpperCase() + k.slice(1), ok }))
  const events = (theses.data?.[0]?.events ?? []).slice(0, 4).map((e, i) => ({ id: i, at: new Date(e.at ?? e.created_at ?? Date.now()), title: e.kind ?? 'event', detail: e.detail?.reason ?? e.detail?.verdict }))
  const ranking = (hold.data?.ranking ?? []).slice(0, 6).map((r) => ({ key: r.symbol, label: r.symbol, value: r.weight_pct, display: `${num(r.weight_pct, 2)}%`, strategy: 'hold' }))
  const spark = hold.data ? stocks.slice(0, 20).map((p) => p.pnl_pct) : []
  return (
    <>
      <PageHeader title="Kit" meta={<><Pill tone="neutral">Hidden page · #/kit</Pill><Pill tone="neutral">Check ?fixtures=empty too</Pill></>} />
      <div className="bento" ref={ref}>
        <Section id="kit-controls" title="Buttons, tabs, segmented, pills" order={1}>
          <States>
            <Button>Ghost</Button><Button variant="solid">Solid</Button><Button variant="warn">Warn</Button><Button variant="up">Up</Button><Button variant="danger">Danger</Button><Button size="sm">Small</Button>
          </States>
          <States><StrategyControl strategy="hold" /><StrategyControl strategy="hunt" /><StrategyControl strategy="crypto" /><Button size="sm" icon={Icon.refresh}>Refresh</Button><Button size="sm" icon={Icon.key}>Key</Button></States>
          <States><Seg label="Demo" value={seg} onChange={setSeg} options={[{ value: 'a', label: 'One' }, { value: 'b', label: 'Two' }, { value: 'c', label: 'Three' }]} /></States>
          <Tabs idBase="kit" label="Demo tabs" value={tab} onChange={setTab} tabs={[{ value: 'one', label: 'Positions', count: stocks.length }, { value: 'two', label: 'Ranking' }, { value: 'three', label: 'History' }]} />
          <TabPanel idBase="kit" value="one" current={tab}><Cap>Positions panel</Cap></TabPanel>
          <TabPanel idBase="kit" value="two" current={tab}><Cap>Ranking panel</Cap></TabPanel>
          <TabPanel idBase="kit" value="three" current={tab}><Cap>History panel</Cap></TabPanel>
          <States><StatePill state="running" /><StatePill state="paused" /><StatePill state="waiting" /><StatePill state="error" /><Pill tone="hold">hold</Pill><Pill tone="hunt">hunt</Pill><Pill tone="crypto">crypto</Pill><Pill tone="up" dot live>live</Pill>
            <StrategyBadge strategy="hold" /><StrategyBadge strategy="hunt" /><StrategyBadge strategy="crypto" /><Chip strategy="crypto">BTC</Chip><Chip>NVDA</Chip></States>
          <States>
            <Button onClick={() => setDrawer(true)}>Open drawer</Button><Button onClick={() => setConfirm(true)}>Open dialog</Button>
            <Tooltip content="A short explanation on hover or focus"><Button size="sm">Hover me</Button></Tooltip>
          </States>
        </Section>

        <Section id="kit-numbers" title="Numbers" order={2}>
          <BigNumber text={money(105310)} size="xl" currency="raised" />
          <StatRow items={[{ label: 'Today', value: '+$5.63', sub: '+0.01%', tone: 'up' }, { label: 'Since start', value: '+5.31%', sub: '+$5,310', tone: 'up' }, { label: 'Against benchmark', value: '−1.20 pts', tone: 'down' }, { label: 'Missing', value: '–', sub: 'no data' }]} />
          <KeyValue columns={2} items={[{ label: 'Last price', value: '211.40' }, { label: 'Weight', value: '3.91%' }, { label: 'Since bought', value: '+12.2%', tone: 'up' }, { label: 'Return on equity', value: 'missing' }]} />
        </Section>

        <Section id="kit-bars" title="Bars, meters, bar chart" order={3}>
          <Cap>Ranking (weight)</Cap><BarList rows={ranking} play={seen} />
          <States>
            <div className="kit-w"><Meter label="Drop from peak" value={6.2} max={20} limit={15} warnAt={10} display="6.2%" play={seen} /></div>
            <div className="kit-w"><Meter label="Near the limit" value={16} max={20} limit={15} display="16.0%" play={seen} /></div>
            <Meter variant="arc" label="VIX" value={18.4} max={60} warnAt={30} limit={45} play={seen} />
            <RankBar value={64} strategy="hunt" play={seen} /><RankBar value={30} tone="down" play={seen} />
          </States>
          <Cap>Bar chart (monthly)</Cap><BarChart data={monthly.length ? monthly : [{ label: 'Sep', value: 1.2 }, { label: 'Oct', value: -0.8 }, { label: 'Nov', value: 2.4 }]} format={(n) => pct(n, 1)} play={seen} />
          <Cap>Empty</Cap><BarChart data={[]} />
        </Section>

        <Section id="kit-status" title="Health, timeline, wire" order={4}>
          <StatusGrid items={health.length ? health : [{ key: 'a', label: 'Loading', ok: null }]} />
          <StatusGrid columns={3} items={[{ key: 'a', label: 'Broker', ok: true }, { key: 'b', label: 'Database', ok: false, detail: 'locked' }, { key: 'c', label: 'Internet', ok: null }]} />
          <Cap>Timeline</Cap><Timeline items={events.length ? events : [{ id: 1, at: new Date(), title: 'Idea opened', tone: 'up' }]} play={seen} />
          <Cap>Wire</Cap><Wire items={toWireItems(activity.data).slice(0, 4)} now={new Date('2026-11-25T21:00:00Z')} play={seen} />
        </Section>

        <Section id="kit-data" title="Table with toolbar" span={{ base: 12 }} order={5}>
          <TableToolbar filter={filter} onFilter={setFilter} placeholder="Filter stocks" count={shown.length} total={stocks.length}><Seg label="Demo" size="sm" value={seg} onChange={setSeg} options={[{ value: 'a', label: 'All' }, { value: 'b', label: 'Up' }]} /></TableToolbar>
          <DataTable caption="Stocks" columns={cols} rows={shown} rowKey="symbol" dense defaultSort={{ key: 'weight_pct', dir: 'desc' }} onRowClick={(r) => setSel(r.symbol)} selectedKey={sel} stickyFirst maxHeight={300}
            footer={{ symbol: 'Total', weight_pct: `${num(shown.reduce((a, p) => a + p.weight_pct, 0), 1)}%` }} />
          <div className="kit-grid3">
            <div><Cap>Loading</Cap><DataTable columns={cols} rows={[]} loading /></div>
            <div><Cap>Empty</Cap><DataTable columns={cols} rows={[]} /></div>
            <div><Cap>Error</Cap><EmptyState compact tone="error" title="Could not load" action={{ label: 'Try again', onClick: () => {} }} /></div>
          </div>
        </Section>

        <Section id="kit-series" title="Value since launch" span={{ base: 12 }} order={6}>
          <Cap>{`Total · ${total.mode === 'intraday' ? 'intraday series (under 10 daily closes)' : total.mode === 'daily' ? 'daily history' : total.mode}`}</Cap>
          {totalRows == null ? <Skeleton height={300} /> : <ProChart rows={totalRows} series={lineSeries} lower={{ key: 'drawdown', label: 'DROP FROM PEAK  %', style: 'down' }} baseline={100} play={seen} height={300} label="Total, Hold and Crypto indexed to 100 since launch" />}
          <div className="kit-grid3">
            <div><Cap>Intraday, pro chart</Cap><ProChart rows={intraRows} series={lineSeries.slice(1)} baseline={100} play={seen} height={200} label="Intraday series" /></div>
            <div><Cap>Intraday, area chart</Cap><AreaChart data={intraRows} series={[{ key: 'portfolio', label: 'Total', color: tok('--accent'), fill: true }]} height={200} play={seen} /></div>
            <div><Cap>Intraday, sparkline</Cap><Sparkline data={intraRows.map((r) => r.portfolio)} color="var(--accent)" height={80} play={seen} /></div>
          </div>
        </Section>

        <Section id="kit-charts" title="Charts" span={{ base: 12 }} order={7}>
          <div className="kit-grid3">
            <div><Cap>Sparkline</Cap><Sparkline data={spark.length ? spark : [1, 3, 2, 5, 4]} color="var(--hold)" height={80} play={seen} /></div>
            <div><Cap>Sparkline with a gap</Cap><Sparkline data={[3, 4, null, null, 6, 5, 7, 9]} color="var(--crypto)" height={80} play={seen} /></div>
            <div><Cap>Empty</Cap><Sparkline data={[]} height={80} /></div>
          </div>
          <div className="kit-grid3">
            <div><Cap>Area chart</Cap><AreaChart data={[{ date: '2026-11-01', a: 100 }, { date: '2026-11-02', a: 102 }, { date: '2026-11-03', a: null }, { date: '2026-11-04', a: 104 }, { date: '2026-11-05', a: 103 }]} series={[{ key: 'a', label: 'Demo', color: tok('--accent'), fill: true }]} height={160} play={seen} /></div>
            <div><Cap>Area chart, empty</Cap><AreaChart data={[]} series={[]} /></div>
            <div><Cap>Ring</Cap><Ring size={150} segments={[{ key: 'hold', value: 60, share: 60, cash: 5 }, { key: 'hunt', value: 25, share: 25, cash: 10 }, { key: 'crypto', value: 15, share: null, cash: null }]} centre={{ value: '93%', label: 'invested' }} /></div>
          </div>
          <div className="kit-grid3">
            <div><Cap>Heat map legend</Cap><HeatLegend domain={12} format={(n) => pct(n, 0)} /></div>
            <div><Cap>Skeleton</Cap><Skeleton height={18} /><Skeleton height={18} width="60%" style={{ marginTop: 8 }} /></div>
            <div><Cap>Heat map</Cap><HeatMap height={140} items={stocks.slice(0, 8).map((p) => ({ id: p.symbol, label: p.symbol, group: 'All', weight: p.weight_pct, change: p.pnl_pct }))} groups={['All']} play={seen} /></div>
          </div>
        </Section>
      </div>
      <Drawer open={drawer} onClose={() => setDrawer(false)} kicker="Idea" title="Drawer, in a portal" footer={<Button onClick={() => setDrawer(false)}>Done</Button>}>
        <KeyValue items={[{ label: 'Opened', value: '12 Nov' }, { label: 'Conviction', value: 'high' }]} />
      </Drawer>
      <ConfirmDialog open={confirm} glyph title="Close this idea?" line="Its picks are sold at the next open." pills={['Sells its picks', 'Cannot be undone']} confirmLabel="Close idea" cancelLabel="Keep it" tone="danger" onCancel={() => setConfirm(false)} onConfirm={() => setConfirm(false)} />
    </>
  )
}
