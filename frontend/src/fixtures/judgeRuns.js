// Sample analyst runs: the newest has a full briefing, then a failed run (credit), then an old run with notes only (like the real run of 27 Nov).
// The empty sample keeps none (just launched).
const NOTES = `**Market brief for Friday, Nov 27, 2026, at 10:15 ET (half-day session; stocks close at 1:00 PM ET)**

My search budget ran out after eight queries. Some items here are not independently confirmed, and I have marked those.

## market_view
- **Today:** Stocks are rebounding on thin holiday volume and chip stocks are leading. Futures were up about 1.7% for the S&P and 2.4% for the Nasdaq-100.
- **Bigger picture:** The market is still in a correction. On Nov 20 the S&P closed about 11.6% below its October record.
- **Tone:** This looks like a tactical bounce inside a damaged trend.

## What's moving and why
- **Memory and semiconductors are leading:** MU, SNDK and COHR rose about 10%. NVDA is lagging after the Financial Times reported it halted chip orders to four countries.
- **Rotation (21-day sector returns):** Gaining: Consumer Cyclical +5.9%, Consumer Defensive +4.2%. Losing: Technology -12.5%, Energy -13%.

## Scheduled catalysts (next two weeks)
| Date | Event | Upside case | Downside case |
|---|---|---|---|
| Tue Dec 1 | MRVL earnings | Custom-chip guidance raised; AI trade steadies | Guide-down gives back the bounce |
| Wed Dec 2 | CRM earnings | Stable bookings; low expectations allow a re-rating | AI pushing out its core software business is confirmed |
| Fri Dec 4 | November jobs report | Soft number lowers the risk of a bigger hike | Hot number makes a 50bp hike more likely |

## Candidate stories
1. **Memory rebound: MU, SNDK, WDC, STX.** These had the biggest 5-day losses and have the strongest bounce today. The trade is high-beta and tactical.
2. **MRVL into earnings.** A binary event 4 days out after a sharp run-up.
3. **HPQ post-earnings drift.** The quality of the beat needs scrutiny.

**Strategy status:** No open ideas and 8 free slots. Four binary events in eight trading days.
`

export function applyJudgeRuns(data) {
  if (!data.settings?.hunt) return
  if (!data.judgeRuns?.length) { data.judgeRuns = []; return }
  const at = (d, hhmm) => `${d}T${hhmm}:00+00:00`
  data.judgeRuns = [
    {
      id: 3, at: at('2026-11-25', '15:15'), ok: true, error: null, error_class: null, cost_usd: 0.745, usage: { input_tokens: 33962, output_tokens: 10212, web_search_requests: 8 },
      web_searches: 8, duration_seconds: 131, ideas_proposed: 2, ideas_opened: 2, ideas_rejected: 0, reviews: 0,
      briefing: {
        headline: 'Stocks are bouncing on a quiet holiday session, led by chip makers, but the bigger trend is still down.', mood: 'mixed',
        moving: [
          { symbols: [{ symbol: 'MU', listed: true }, { symbol: 'SNDK', listed: true }, { symbol: 'COHR', listed: false }], direction: 'up', why: 'Memory chip makers are rebounding after last week’s sharp fall.' },
          { symbols: [{ symbol: 'NVDA', listed: true }], direction: 'down', why: 'It opened higher, then turned lower after a report that it halted chip orders to four countries.' },
          { symbols: [{ symbol: 'JPM', listed: true }, { symbol: 'BLK', listed: true }], direction: 'up', why: 'Banks and asset managers are firmer as rates stay high.' },
        ],
        calendar: [
          { date: '2026-12-01', event: 'Marvell reports earnings', if_good: 'Custom chip demand confirmed; AI hardware stocks steady.', if_bad: 'A weak forecast gives back the bounce.' },
          { date: '2026-12-02', event: 'Salesforce reports earnings', if_good: 'Stable bookings allow a re-rating of software.', if_bad: 'AI eating into its core business is confirmed.' },
          { date: '2026-12-04', event: 'November jobs report', if_good: 'A soft number lowers the risk of a bigger rate rise.', if_bad: 'A hot number makes a bigger rate rise more likely.' },
        ],
        watching: [
          { title: 'Memory rebound', symbols: [{ symbol: 'MU', listed: true }, { symbol: 'WDC', listed: true }], stance: 'watch', note: 'Biggest losers last week, strongest bounce today; still a risky short-term move.' },
          { title: 'Marvell into earnings', symbols: [{ symbol: 'MRVL', listed: true }], stance: 'candidate', note: 'A yes-or-no event four days out, after a sharp run-up.' },
          { title: 'Tech after the sell-off', symbols: [{ symbol: 'NTNX', listed: false }], stance: 'avoid', note: 'The quarter was good, but the CEO is leaving with no successor named.' },
        ],
        caveats: ['Some price moves in my data were Wednesday’s close, not today’s.', 'My search budget ran out after eight queries.'],
      },
      brief: NOTES,
    },
    { id: 2, at: at('2026-11-25', '13:00'), ok: false, error: 'Traceback (most recent call last): anthropic.BadRequestError: credit balance is too low', error_class: 'credit', cost_usd: 0, usage: {}, web_searches: 0, duration_seconds: 3, ideas_proposed: 0, ideas_opened: 0, ideas_rejected: 0, reviews: 0, briefing: null, brief: null },
    { id: 1, at: at('2026-11-24', '15:15'), ok: true, error: null, cost_usd: 0.6, usage: { input_tokens: 30000, output_tokens: 9000, web_search_requests: 6 }, briefing: null, brief: NOTES },
  ]
}
