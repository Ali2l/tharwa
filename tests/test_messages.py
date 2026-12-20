"""Literal Telegram catalogue examples and formatter/structure contracts.

Expected text is copied from docs/telegram-messages.md, sections 6.1–6.7.
Rule-corrected examples are identified at their literals; the spec is never read
at test runtime. Summary fragments are checked inside real containing messages.
"""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import pytest

from mrmrktkt.dashboard import messages as m

RIYADH = ZoneInfo("Asia/Riyadh")


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=RIYADH)


# Literal specification examples; rule corrections are documented below.
EXPECTED = {
    'daily_summary:1': """✅ <b>Total $132,412 · up $412 (+0.3%) since yesterday</b>
Hold $80,089 · +$301
Crypto $19,912 · +$111 · no trades
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)""",
    'daily_summary:2': """✅ <b>Total $131,930 · down $482 (-0.4%) since yesterday</b>
Hold $79,560 · -$529
Crypto $19,959 · +$47 · sold SOL, bought AVAX
Hunting off · $32,411 in cash
Since 25 Nov: +$2,284 (+1.8%)""",
    'daily_summary:3': """✅ <b>Total $132,390 · down $22 since yesterday</b>
Hold $80,089 · US market was closed
Crypto $19,890 · -$22 · no trades
Hunting off · $32,411 in cash
Since 25 Nov: +$2,744 (+2.1%)""",
    'daily_summary:4': """✅ <b>Total $132,412 · up $412 (+0.3%) since yesterday</b>
Hold $80,089 · +$301
Crypto $19,912 · +$111 · no trades
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)
This week: +$1,120 (+0.9%)""",
    'daily_summary:5': """✅ <b>Total $129,727 · up $81 since launch</b>
Hold $77,843 · +$56 · 25 stocks bought yesterday
Crypto $19,473 · +$25 · no coins yet
Hunting off · $32,411 in cash""",
    # Rule correction: mandatory warning money/action lines (§2.2).
    'daily_summary:6': """⚠️ <b>Total $132,301 · up $301 (+0.2%) since yesterday</b>
Hold $80,089 · +$301
Crypto $19,801 · didn't run last night
Hunting off · $32,411 in cash
Since 25 Nov: +$2,655 (+2.0%)
Crypto check failed: coin prices won't load · next try tonight about 3 am
Your stocks, coins and cash are still yours.
Nothing for you to do.""",
    'daily_summary:7': """✅ <b>Total $130,624 · up $30 since yesterday</b>
Hold $79,025 · US market was closed
Crypto $19,188 · +$30 · no trades
Hunting off · $32,411 in cash
Since 25 Nov: +$978 (+0.8%)
Tomorrow about 6 pm: monthly rebalance""",
    # Rule correction: mandatory warning money/action lines (§2.2).
    'daily_summary:8': """⚠️ <b>Total $120,359 · up $96 (+0.1%) since yesterday</b>
Hold $68,036 · +$96
Crypto $19,912 · no change · no trades
Hunting off · $32,411 in cash
Since 25 Nov: -$9,287 (-7.2%)
Hold is paused by its safety rule (day 5) · /resume_hold
Your stocks, coins and cash are still yours.
Nothing for you to do.""",
    # Rule correction: mandatory alarm money/action lines (§2.2).
    'daily_summary:9': """🚨 <b>Total $132,412 · no change since yesterday</b>
Hold $80,089 · US market was closed
Crypto $19,912 · no change · no trades
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)
Needs you (day 2): share counts don't match · /health
Your stocks, coins and cash are still yours.
Details and next steps: /health""",
    # Rule correction: mandatory warning lines and hard 8-line cap displace Since and one extra; overflow becomes 3.
    'daily_summary:10': """⚠️ <b>Total $132,412 · up $412 (+0.3%) since yesterday</b>
Hold $80,089 · +$301
Crypto $19,912 · +$111 · no trades
Hunting off · $32,411 in cash
Crypto is paused by you since Mon 7 Dec · /resume_crypto
+3 more: /health
Your stocks, coins and cash are still yours.
Nothing for you to do.""",
    'daily_summary:11': """✅ <b>Total $132,496 · up $496 (+0.4%) since yesterday</b>
Hold $80,089 · +$301
Crypto $19,912 · +$111 · no trades
Hunting $32,495 · +$84 · 2 ideas open
Since 25 Nov: +$2,850 (+2.2%)""",
    'daily_summary:12': """✅ <b>Total $132,412 · up $640 (+0.5%) since Tue 22 Dec</b>
Hold $80,089 · +$520
Crypto $19,912 · +$120 · no trades
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)""",
    'needs_you_reminder:1': """🚨 <b>1 thing needs you since last night</b>
Hold paused itself at 12:10 am: down 15.2% from its high.
To restart buying: /resume_hold · or leave it paused.""",
    'needs_you_reminder:2': """🚨 <b>2 things need you since last night</b>
Hold paused itself at 12:10 am: down 15.2% from its high.
To restart buying: /resume_hold · or leave it paused.
Crypto hasn't run for 2 nights: coin prices won't load.
To fix: paste this message into Claude.""",
    'monthly_report:1': """✅ <b>November: up $1,074 (+0.8%) · total $130,720</b>
Hold +$1,334 (+1.7%) · 0.5% ahead of the halal market
Crypto -$260 (-1.3%) · 1.6% ahead of the top-20 coins
Hunting off · $32,411 in cash
Counted from the launch on Wed 25 Nov.
Yesterday: +$96 (+0.1%)
Today about 6 pm: monthly rebalance""",
    'monthly_report:2': """✅ <b>December: up $1,692 (+1.3%) · total $132,412</b>
Hold +$968 (+1.2%) · 0.3% ahead of the halal market
Crypto +$724 (+3.8%) · 2.1% ahead of the top-20 coins
Hunting off · $32,411 in cash
Yesterday: +$412 (+0.3%)
Monthly rebalance: Mon 4 Jan about 6 pm (US market is closed today)""",
    'monthly_report:3': """✅ <b>January: down $2,310 (-1.7%) · total $130,102</b>
Hold -$1,890 (-2.4%) · 0.4% ahead of the halal market
Crypto -$420 (-2.1%) · 1.2% behind the top-20 coins
Hunting off · $32,411 in cash
Yesterday: -$140 (-0.1%)
Today about 6 pm: monthly rebalance""",
    # Rule correction: mandatory warning money/action lines (§2.2).
    'monthly_report:4': """⚠️ <b>February: down $4,480 (-3.4%) · total $125,622</b>
Hold -$360 (-0.5%) · 0.2% behind the halal market
Crypto -$4,120 (-21.1%) · paused by its safety rule · /resume_crypto
Hunting off · $32,411 in cash
Yesterday: +$15
Today about 6 pm: monthly rebalance
Your stocks, coins and cash are still yours.
Nothing for you to do.""",
    'monthly_report:5': """✅ <b>March: up $2,105 (+1.7%) · total $127,727</b>
Hold +$1,410 (+1.8%) · 0.6% ahead of the halal market
Crypto +$385 (+2.5%) · 0.9% ahead of the top-20 coins
Hunting +$310 (+1.0%) · 3 ideas closed, 2 with a profit
Yesterday: +$220 (+0.2%)
Today about 5 pm: monthly rebalance""",
    'weekly_summary:1': """This week: +$1,120 (+0.9%)""",
    'weekly_summary:2': """This week: -$640 (-0.5%)""",
    'weekly_summary:3': """This week (since launch): +$310 (+0.2%)""",
    'rebalance_heads_up:1': """Tomorrow about 6 pm: monthly rebalance""",
    'rebalance_heads_up:2': """Today about 6 pm: monthly rebalance""",
    'rebalance_heads_up:3': """Tomorrow about 5 pm: monthly rebalance""",
    'rebalance_heads_up:4': """Monthly rebalance moves to Mon 4 Jan (US holiday on Fri 1 Jan)""",
    'rebalance_heads_up:5': """Tomorrow about 6 pm: rebalance sells only, Hold is paused · /resume_hold""",
    'rebalance_heads_up:6': """Tomorrow's monthly rebalance will wait: all buying is paused · /resume""",
    'paused_reminder:1': """Hold is paused by its safety rule (day 5) · /resume_hold""",
    'paused_reminder:2': """Crypto is paused by you since Mon 7 Dec · /resume_crypto""",
    'paused_reminder:3': """All buying is paused by you since Sun 3 Jan · /resume""",
    'paused_reminder:4': """Hold is paused after a trade didn't match my records (day 2) · /health""",
    'close_not_recorded:1': """Yesterday's Hold close wasn't saved · tonight's close covers both days""",
    'close_not_recorded:2': """🚨 <b>Hold's closing value wasn't saved for 2 days</b>
Stock prices didn't load after the US close, so the safety rule can't check Hold.
Your stocks are untouched.
To fix: paste this message into Claude.""",
    'stock_split:1': """NVDA split 10-for-1: you now have 160 shares, not 16 · same value""",
    'stock_split:2': """XYZ merged shares 1-for-5: you now have 3 shares, not 15 · same value""",
    'crypto_coin_data_missing:1': """No price data for DOT for 2 nights · sold tonight if still missing""",
    # Rule correction: next year must be shown (§2.6).
    'hold_rebalance_report:1': """✅ <b>Monthly rebalance: 5 stocks sold, 5 bought</b>
Sold AAPL, CVX, GE, MU, XOM for $14,636 · -$212 vs what they cost
Why: they dropped out of the top 40 picks.
Bought ABNB, BSX, EW, QCOM, TJX for $14,928
Hold is now worth $79,040 · $3,786 in cash
Next rebalance: Mon 4 Jan 2027, about 6 pm · details: /trades""",
    'hold_rebalance_report:2': """✅ <b>Bought 25 halal stocks for $73,709</b>
Hold is now worth $77,830 · $4,078 left in cash
Cash is left because only whole shares were bought.
Next rebalance: Tue 1 Dec, about 6 pm
All 25: /trades""",
    # Rule correction: next year must be shown (§2.6).
    'hold_rebalance_report:3': """✅ <b>Monthly rebalance: no changes needed</b>
All 25 stocks stay · Hold is worth $80,089
Next rebalance: Mon 4 Jan 2027, about 6 pm""",
    'hold_rebalance_report:4': """✅ <b>Monthly rebalance: 3 stocks resized</b>
Topped up JNJ and TXN (they had shrunk) · trimmed NVDA (it had grown)
Hold is now worth $80,050 · $1,210 in cash
Next rebalance: Mon 1 Feb, about 6 pm · details: /trades""",
    'hold_rebalance_report:5': """✅ <b>Monthly rebalance: 7 stocks sold, 7 bought</b>
Sold AAPL, CVX, GE and 4 more for $20,480 · -$120 vs what they cost
Why: they dropped out of the top 40 picks.
Bought ABNB, BSX, EW and 4 more for $20,610
Hold is now worth $79,870 · $2,140 in cash
Next rebalance: Mon 1 Mar, about 6 pm · details: /trades""",
    # Rule correction: next year must be shown (§2.6).
    'hold_rebalance_report:6': """✅ <b>Monthly rebalance: 5 stocks sold, 5 bought</b>
Sold AAPL, CVX, GE, MU, XOM for $14,636 · -$212 vs what they cost
Why: they dropped out of the top 40 picks.
Bought ABNB, BSX, EW, QCOM, TJX for $14,928
Done at 7:15 pm after a delay: the halal list loaded.
Hold is now worth $79,040 · $3,786 in cash
Next rebalance: Mon 4 Jan 2027, about 6 pm · details: /trades""",
    'hold_rebalance_report:7': """✅ <b>Monthly rebalance: 9 stocks sold, 9 bought</b>
Sold AAPL, CVX, GE and 6 more for $26,300 · +$1,480 vs what they cost
Why: they dropped out of the top 40 picks.
Bought ABNB, BSX, EW and 6 more for $26,410
Trading cost: $95 (the gap between buying and selling prices)
Hold is now worth $80,340 · $2,020 in cash
Next rebalance: Mon 1 Feb, about 6 pm · details: /trades""",
    'hold_rebalance_failed:1': """⚠️ <b>Rebalance delayed: halal list won't download</b>
Nothing was bought or sold · your stocks and cash are untouched.
Today's halal check waits too.
I retry every 15 min until the US market closes at midnight.
Nothing for you to do. I'll message when it's done.""",
    'hold_rebalance_failed:2': """⚠️ <b>Rebalance delayed: no price for ORCL yet</b>
Nothing was bought or sold · your stocks and cash are untouched.
I retry every 15 min until the US market closes at midnight.
Nothing for you to do. I'll message when it's done.""",
    'hold_rebalance_failed:3': """⚠️ <b>Rebalance half done: 18 of 25 stocks bought</b>
A KLAC order only partly went through, so I stopped to be safe.
$21,300 is still in cash. Nothing is lost.
I finish the rest at about 6:30 pm. Nothing for you to do.""",
    # Rule correction: warning must finish with the no-action line (§2.3).
    'hold_rebalance_failed:4': """⚠️ <b>Rebalance is waiting: other orders are open at Alpaca</b>
There is an open MSFT order that I didn't place, so I won't trade around it.
Nothing was bought or sold · your money is untouched.
If you placed it: cancel it or let it go through. I continue within 15 min.
Nothing for you to do.""",
    'hold_rebalance_failed:5': """🚨 <b>Rebalance blocked for 2 hours: an order I didn't place</b>
Alpaca still has an open MSFT order that isn't mine.
Nothing was bought or sold · your money is untouched.
To fix: cancel it in the Alpaca app, or paste this message into Claude.""",
    'hold_rebalance_failed:6': """🚨 <b>Hold blocked for 2 days: halal list won't download</b>
No halal check and no rebalance since Tue 1 Dec. Your stocks are untouched.
To fix: paste this message into Claude.""",
    'hold_rebalance_failed:7': """Rebalance not done yet: halal list won't download · next try about 6 pm""",
    'hold_offlist_check_failed:1': """🚨 <b>Stock trading stopped: share counts don't match</b>
Alpaca shows 11 MU shares · my records say 12.
Your stocks stay as they are.
The halal check and the rebalance wait until this is fixed.
To fix: paste this message into Claude.""",
    'hold_offlist_check_failed:2': """⚠️ <b>Halal check delayed: halal list won't download</b>
Nothing was sold · your stocks and cash are untouched.
I retry every 15 min until the US market closes at 9 pm.
Nothing for you to do.""",
    'hold_offlist_check_failed:3': """🚨 <b>Stock trading stopped: share counts don't match</b>
Alpaca shows 11 MU shares · my records say 12. 2 more stocks differ.
Your stocks stay as they are.
The halal check and the rebalance wait until this is fixed.
To fix: paste this message into Claude.""",
    'hold_offlist_check_failed:4': """🚨 <b>Stock trading stopped: share counts don't match</b>
Alpaca shows 11 MU shares · my records say 12.
Your stocks stay as they are.
Hold and Hunting wait until this is fixed.
To fix: paste this message into Claude.""",
    'hold_offlist_check_failed:5': """⚠️ <b>Halal check delayed: Alpaca isn't answering</b>
Nothing was sold · your stocks and cash are untouched.
I retry every 15 min until the US market closes at 9 pm.
Nothing for you to do.""",
    'hold_offlist_check_failed:6': """Halal check didn't run yesterday: halal list won't download""",
    'hold_offlist_check_failed:7': """Needs you (day 2): share counts don't match · /health""",
    'hold_rebalance_paused_noop:1': """⏸️ <b>No stock buying this month: Hold is paused</b>
Paused by its safety rule since Wed 10 Feb (it fell 15% from its high).
Your 25 stocks stay · nothing needed selling.
To restart buying: /resume_hold""",
    'hold_rebalance_paused_noop:2': """⏸️ <b>No stock buying this month: Hold is paused</b>
Paused by you since Tue 5 Jan.
Your 25 stocks stay · nothing needed selling.
To restart buying: /resume_hold""",
    # Rule correction: entry requires pause reason/date even with sales; retained preceding example’s manual-pause facts.
    'hold_rebalance_paused_noop:3': """⏸️ <b>Hold is paused: 2 stocks sold, none bought</b>
Sold ABNB and TJX for $6,050 · +$64 vs what they cost
Why: they dropped out of the top 40 picks.
Paused by you since Tue 5 Jan.
The cash waits until you restart buying: /resume_hold""",
    'global_pause_skipped_rebalance:1': """⏸️ <b>Monthly rebalance is waiting: all buying is paused</b>
While paused, Hold buys nothing. A stock that leaves the halal list is still sold.
Your other stocks and cash stay in Hold.
To run it: /resume · it starts within 15 min while the US market is open.""",
    'global_pause_skipped_rebalance:2': """All buying is paused by you since Sun 3 Jan · /resume""",
    'hold_offlist_exit:1': """✅ <b>Sold TSLA: it left the halal list</b>
Sold 7 shares for $2,814 · -$2.25 (-0.1%) vs what they cost
The cash stays in Hold until the next rebalance, Tue 1 Dec.
Nothing for you to do.""",
    'hold_offlist_exit:2': """✅ <b>Sold TSLA: it left the halal list</b>
Sold 7 shares for $3,020 · +$204 (+7.3%) vs what they cost
The cash stays in Hold until the next rebalance, Tue 1 Dec.
Nothing for you to do.""",
    'hold_offlist_exit:3': """✅ <b>Sold TSLA and INTC: they left the halal list</b>
Sold for $5,100 together · +$140 (+2.8%) vs what they cost
The cash stays in Hold until the next rebalance, Tue 1 Dec.
Nothing for you to do.""",
    'hold_offlist_exit:4': """⚠️ <b>Sold 5 of 7 TSLA shares: it left the halal list</b>
The other 2 shares are still held · I try again at about 6:15 pm.
Your other stocks are untouched. Nothing for you to do.""",
    # Rule correction: entry requires halal in the first line.
    'hold_offlist_exit:5': """✅ <b>Fixed: last 2 shares of TSLA sold · halal sale</b>
TSLA is fully sold: $2,814 in total · -$2.25 (-0.1%) vs what they cost""",
    'ledger_refused_fill:1': """🚨 <b>Hold paused: a trade didn't match my records</b>
Alpaca bought 16.88 NVDA shares for $3,082, but my records showed less cash in Hold.
The trade is real and the shares are yours. Hold stopped buying to be safe.
To fix: paste this message into Claude.""",
    # Rule correction: sale alarm needs explicit money assurance (§2.2).
    'ledger_refused_fill:2': """🚨 <b>Hold paused: a trade didn't match my records</b>
Alpaca sold 12 MU shares for $2,952, but my records showed fewer shares.
The trade is real and the money is yours. Hold stopped buying to be safe.
To fix: paste this message into Claude.""",
    'ledger_refused_fill:3': """🚨 <b>Hunting paused: a trade didn't match my records</b>
Alpaca bought 4 GEV shares for $1,081, under an order number I had already used.
The trade is real and the shares are yours. Hunting stopped buying to be safe.
To fix: paste this message into Claude.""",
    'halal_list_stale:1': """⚠️ <b>Halal list is 9 days old: the update keeps failing</b>
Halal checks use the last good list for now. Your stocks are untouched.
If no update works by Thu 24 Dec, Hold stops trading until it is fixed.
Nothing for you to do yet.""",
    'halal_list_stale:2': """🚨 <b>Halal list is 23 days old: one week left</b>
If no update works by Thu 24 Dec, Hold stops trading: no halal checks, no rebalance.
Your stocks stay as they are.
To fix: paste this message into Claude.""",
    'halal_list_stale:3': """✅ <b>Fixed: the halal list is up to date again</b>
Updated today at 6:01 pm. Halal checks use the new list.""",
    'sleeve_auto_paused:1': """🚨 <b>Hold paused itself: down 15.2% from its high</b>
Hold is worth $67,940 · its high was $80,089 (limit: 15% down)
Your 25 stocks stay. Halal sales still happen. Only new buying stopped.
To restart buying: /resume_hold · the limit then counts from today.
Or leave it paused: I'll remind you each morning.""",
    'sleeve_auto_paused:2': """🚨 <b>Hold paused itself: 5.6% behind the halal market</b>
Since 25 Nov: Hold +1.2% · the halal market +6.8% (limit: 5% behind)
Your 25 stocks stay. Halal sales still happen. Only new buying stopped.
To restart buying: /resume_hold
Or leave it paused: I'll remind you each morning.""",
    'sleeve_auto_paused:3': """🚨 <b>Crypto paused itself: down 20.7% from its high</b>
Crypto is worth $15,790 · its high was $19,912 (limit: 20% down)
Your 4 coins stay and are still sold when their trend turns down. No new coins.
To restart buying: /resume_crypto · the limit then counts from today.
Or leave it paused: I'll remind you each morning.""",
    'sleeve_auto_paused:4': """🚨 <b>Crypto paused itself: its 6-month check couldn't run</b>
Some top-20 coin prices were missing on the check day, so it stopped buying to be safe.
This is not a loss. Your 4 coins keep their normal sell rule.
To restart buying: /resume_crypto""",
    # Rule correction: Hunting alarm requires its missing money line (§2.2).
    'sleeve_auto_paused:5': """🚨 <b>Hunting paused itself: down 10.4% from its high</b>
Hunting is worth $29,040 · its high was $32,411 (limit: 10% down)
Open ideas still close by their own rules. No new ideas.
Your stocks and cash are untouched.
To restart buying: /resume_hunting · the limit then counts from today.
Or leave it paused: I'll remind you each morning.""",
    'safety_early_warning:1': """⚠️ <b>Hold is 10.2% below its high · pauses at 15%</b>
Hold is worth $71,920 · its high was $80,089
If it falls to $68,076, it stops buying by itself. Your stocks would stay.
Nothing for you to do.""",
    'safety_early_warning:2': """⚠️ <b>Crypto is 13.5% below its high · pauses at 20%</b>
Crypto is worth $17,224 · its high was $19,912
If it falls to $15,930, it stops buying by itself. Your coins would stay.
Nothing for you to do.""",
    'safety_early_warning:3': """⚠️ <b>Hold is 4.1% behind the halal market</b>
Since 25 Nov: Hold +1.4% · the halal market +5.5%
From Wed 26 May 2027, Hold stops buying by itself while it is more than 5% behind.
Your stocks would stay. Nothing for you to do.""",
    'safety_early_warning:4': """Hold is 11.0% below its high (pauses at 15%)""",
    # Rule correction: each sale result is explicitly vs what they cost (§2.5).
    'crypto_daily_run:1': """✅ <b>Crypto sold SOL: +$96 (+5.7%) · bought AVAX</b>
SOL: sold for $1,779 after 12 days (it cost $1,683) · +$96 (+5.7%) vs what they cost
AVAX: bought for $1,933
Why: SOL's trend turned down · AVAX's turned up.
Crypto is worth $19,541 · 4 coins held (max 10)""",
    'crypto_daily_run:2': """✅ <b>Crypto bought AVAX for $1,933</b>
Why: its trend turned up.
Crypto is worth $19,448 · 3 coins held (max 10)""",
    # Rule correction: each sale result is explicitly vs what they cost (§2.5).
    'crypto_daily_run:3': """✅ <b>Crypto sold ETH: -$58 (-3.1%)</b>
ETH: sold for $1,820 after 9 days (it cost $1,878) · -$58 (-3.1%) vs what they cost
Why: its trend turned down, so the bot got out.
Crypto is worth $19,390 · 2 coins held (max 10)""",
    # Rule correction: results name their cost comparison; per-trade amounts/days are unknown and omitted.
    'crypto_daily_run:4': """✅ <b>Crypto sold 2 coins: +$140 · bought 3</b>
SOL: +$96 (+5.7%) vs what they cost
LINK: +$44 (+2.3%) vs what they cost
Bought AVAX, NEAR, SUI for $5,800
Crypto is worth $19,912 · 6 coins held (max 10) · details: /trades""",
    # Rule correction: explicit result/money line; final account value and no-action line share one line.
    'crypto_daily_run:5': """⚠️ <b>Crypto sold DOT: -$22 (-1.2%) · no price data</b>
DOT: -$22 (-1.2%) vs what they cost
DOT's prices were missing 3 nights in a row, so it was sold to be safe.
Your remaining coins and cash are untouched.
Crypto is worth $19,410 · 3 coins held (max 10) · Nothing for you to do.""",
    'crypto_daily_run:6': """✅ <b>Crypto bought AVAX for $1,933</b>
Why: its trend turned up.
Ran late, at 4:05 am: coin prices were slow to load.
Crypto is worth $19,448 · 3 coins held (max 10)""",
    # Rule correction: the known sold-trade facts/result remain; the current account value is unknown.
    'crypto_daily_run:7': """⚠️ <b>Crypto sold SOL: +$96 (+5.7%) · then stopped</b>
SOL: sold for $1,779 after 12 days (it cost $1,683) · +$96 (+5.7%) vs what they cost
Coin prices stopped loading before the purchases. Nothing else was traded.
Your cash and coins are safe. It checks again tomorrow night about 3 am.
Nothing for you to do.""",
    'crypto_daily_run:8': """Crypto $19,912 · +$111 · no trades""",
    'crypto_daily_run:9': """Crypto $19,912 · +$111 · paused, skipped 2 purchases
Crypto is paused by you since Mon 7 Dec · /resume_crypto""",
    'crypto_daily_run_failed:1': """Crypto $19,801 · didn't run last night
Crypto check failed: coin prices won't load · next try tonight about 3 am""",
    'crypto_daily_run_failed:2': """🚨 <b>Crypto hasn't run for 2 nights: coin prices won't load</b>
Nothing is bought, and sales aren't being checked either.
Your 2 coins are still held.
To fix: paste this message into Claude.""",
    'crypto_daily_run_failed:3': """Crypto $19,912 · +$111 · no trades""",
    'crypto_monthly_coin_list:1': """✅ <b>December coin list: TON and WIF in, ENA and UNI out</b>
Crypto only buys from these 20 most-traded coins.
You hold UNI: it stays and is sold as usual when its trend turns down.
Full list: /crypto""",
    'crypto_monthly_coin_list:2': """✅ <b>Crypto coin list set: 20 coins for November</b>
Biggest: BTC, ETH, SOL, XRP, DOGE
Crypto only buys from these, when a coin's trend turns up.
Full list: /crypto""",
    'crypto_monthly_coin_list:3': """✅ <b>January coin list: 4 coins in, 4 out</b>
In: TON, WIF, TAO, PENGU · out: PEPE, HBAR, UNI, LTC
Crypto only buys from these 20 most-traded coins.
Full list: /crypto""",
    # Rule correction: use the binding coin-list guard wording for the embedded note.
    'crypto_monthly_coin_list:4': """✅ <b>December coin list: TON in, UNI out</b>
Crypto only buys from these 20 most-traded coins.
ENA was left out of December's coin list: its price data was broken.
Full list: /crypto""",
    'crypto_universe_guard_warning:1': """ENA was left out of December's coin list: its price data was broken""",
    'launch_announcement:1': """✅ <b>The bot is live with $129,646</b>
Hold $77,787 · Crypto $19,448 · Hunting $32,411 (off, stays in cash)
First I sold the old bot's 3 leftover stocks.
Hold buys its 25 halal stocks in the next minutes. One message when it's done.
Crypto makes its first check within 10 minutes, then every night about 3 am.""",
    'launch_announcement:2': """⚠️ <b>The bot hasn't started trading yet</b>
The set-up at Alpaca isn't finished: the old bot's stocks are still being sold.
Nothing was bought · your money is untouched.
I retry every minute while the US market is open. Nothing for you to do.""",
    'launch_announcement:3': """🚨 <b>The bot still hasn't started after 2 hours</b>
The set-up at Alpaca isn't finished: Alpaca isn't answering.
Nothing was bought · your money is untouched.
To fix: paste this message into Claude.""",
    'bot_restarted:1': """✅ <b>Bot restarted · was off for 12 min, missed nothing</b>""",
    # Rule correction: warning needs explicit money assurance (§2.2).
    'bot_restarted:2': """⚠️ <b>Bot is back after 3 h 10 min off · Crypto ran late</b>
The Crypto check ran at 4:20 am, not at about 3 am. Nothing else was due.
Your stocks, coins and cash are still yours.
Nothing for you to do.""",
    # Rule correction: warning needs explicit money assurance (§2.2).
    'bot_restarted:3': """⚠️ <b>Bot is back after 9 h off · missed yesterday's halal check</b>
Nothing was traded while it was off. The check runs again today about 6 pm.
Your money is untouched.
Nothing for you to do.""",
    # Rule correction: warning money/no-action lines override the example’s conditional action (§2.2).
    'bot_restarted:4': """⚠️ <b>Bot is back after stopping unexpectedly · off 47 min</b>
Nothing was due, so nothing was missed.
Your money is untouched.
Nothing for you to do.""",
    'bot_restarted:5': """⏸️ <b>Bot stopped at 11:02 pm</b>
No trades or checks until it starts again. Your money stays as it is.""",
    'bot_restarted:6': """⏸️ <b>Bot restarted · your pause is still on</b>
All buying stays paused, as you set it on Tue 1 Dec at 2:10 pm.
To undo: /resume""",
    'bot_restarted:7': """🚨 <b>Bot keeps restarting: 3 times in an hour</b>
Trades and checks may not be running. Your money is untouched.
To fix: paste this message into Claude.""",
    'bot_restarted:8': """✅ <b>Bot started</b>""",
    'bot_restarted:9': """🚨 <b>Buying is paused</b>
I could not read whether you had paused it.
To restart buying: /resume""",
    # Rule correction: computer-only fixes use the single FIX_LINE (§2.2).
    'bot_stuck:1': """🚨 <b>Bot is stuck: nothing has run for 45 min</b>
Your money is untouched, but no trades or safety checks are running.
To fix: paste this message into Claude.""",
    # Rule correction: computer-only fixes use the single FIX_LINE (§2.2).
    'bot_stuck:2': """🚨 <b>The Crypto part of the bot is stuck since 3 am</b>
Your coins are still held, but sales aren't being checked.
To fix: paste this message into Claude.""",
    'bot_stuck:3': """✅ <b>Fixed: the bot is running again after 1 h 5 min</b>""",
    'health_check_alert:1': """⚠️ <b>Can't reach Alpaca for 15 min</b>
No stock trades can happen until it's back · your money is safe at Alpaca.
Crypto is not affected.
Nothing for you to do. I'll tell you when it's back.""",
    'health_check_alert:2': """✅ <b>Alpaca is back after 40 min</b>
Today's halal check ran late, at 10:10 pm. Nothing else was missed.""",
    'health_check_alert:3': """🚨 <b>Can't reach Alpaca for 2 hours</b>
No halal check and no stock trades today so far. Your money is safe at Alpaca.
To fix: paste this message into Claude.""",
    'health_check_alert:4': """✅ <b>Back online after 25 min without internet</b>
No jobs were due, so nothing was missed.""",
    # Rule correction: warning needs explicit money assurance (§2.2).
    'health_check_alert:5': """⚠️ <b>Back online after 1 h 40 min without internet</b>
The Crypto check ran late, at 4:45 am. Nothing else was due.
Your stocks, coins and cash are still yours.
Nothing for you to do.""",
    # Rule correction: computer-only fixes use the single FIX_LINE (§2.2).
    'health_check_alert:6': """🚨 <b>The bot can't save its records</b>
It can't trade until this is fixed · your money is untouched.
To fix: paste this message into Claude.""",
    # Rule correction: warning money/no-action lines replace the example’s owner-action request (§2.2).
    'health_check_alert:7': """⚠️ <b>The bot's computer is almost full: 4.2 GB left</b>
The bot still runs.
Below 1 GB it can no longer save its records.
Your money is untouched.
Nothing for you to do.""",
    # Rule correction: computer-only fixes use the single FIX_LINE (§2.2).
    'health_check_alert:8': """🚨 <b>The bot's computer is full: 0.8 GB left</b>
The bot may stop saving its records at any moment. Your money is untouched.
To fix: paste this message into Claude.""",
    'global_pause_resume_push:2': """⏸️ <b>All buying paused from the dashboard</b>
Crypto still sells a coin when its trend turns down. No new coins.
Hold buys nothing while paused. A stock that leaves the halal list is still sold.
To undo: /resume""",
    'global_pause_resume_push:3': """✅ <b>Buying is back on (from the dashboard)</b>
Hold: halal check today about 6 pm
Crypto: next check tonight about 3 am""",
    'global_pause_resume_push:4': """⏸️ <b>All buying paused from the dashboard</b>
Crypto still sells a coin when its trend turns down. No new coins.
Hold buys nothing while paused. A stock that leaves the halal list is still sold.
Hunting still closes its ideas. No new ideas.
To undo: /resume""",
    # Rule correction: alarm needs explicit money assurance (§2.2).
    'pause_cleared_by_restart:1': """🚨 <b>A restart cancelled your pause: buying is on again</b>
You had paused all buying on Tue 1 Dec at 2:10 pm.
Nothing was bought or sold yet.
Your money is untouched.
To pause again: /pause""",
    'problem_fixed:1': """✅ <b>Fixed: share counts match again</b>
It was blocked for 1 day 4 hours.
Today's halal check ran at 7:15 pm and found nothing to sell.""",
    'problem_fixed:2': """✅ <b>Fixed: today's halal check is done</b>
It ran at 7:15 pm, 1 h 15 min late, and found nothing to sell.""",
    'problem_fixed:3': """✅ <b>Fixed: Crypto ran again last night</b>
It had not run for 2 nights. No coins needed selling.""",
    'problem_fixed:4': """Done at 7:15 pm after a delay: the halal list loaded.""",
    # Sections 6.6–6.7: literal catalogue examples and rule-mandated silence.
    'hunt_cycle_report:1': """✅ <b>Hunting bought a new idea for $3,242</b>
AI data-centre power demand lifts grid equipment makers
Bought GEV, ETN, VRT
Sells if: two big tech firms cut their 2027 spending
Or by Fri 29 Jan 2027 at the latest · details: /idea_7""",
    # Rule correction: §2.5: words for first-line changes; sales identify cost basis.
    'hunt_cycle_report:2': """✅ <b>Hunting closed an idea: down $133 (-4.1%)</b>
Weight-loss drug price cuts hit margins
Why: the sign that it was wrong showed up.
Result: -$133 (-4.1%) vs what they cost
$3,108 is back in Hunting's cash · details: /idea_3""",
    'hunt_cycle_report:3': """✅ <b>Hunting bought a new idea for $2,162</b>
AI data-centre power demand lifts grid equipment makers
Bought GEV, ETN (the VRT order didn't go through and was dropped)
Sells if: two big tech firms cut their 2027 spending
Or by Fri 29 Jan 2027 at the latest · details: /idea_7""",
    'hunt_cycle_report:4': """✅ <b>Hunting sold VRT: expected gain reached</b>
Why: expected gain reached, not renewed.
Sold 9 shares for $1,092 · +$12 (+1.1%) vs what they cost
Idea #7 stays open with GEV and ETN · details: /idea_7""",
    # Rule correction: §2.7: title includes ellipsis within 60 characters.
    'hunt_cycle_report:5': """✅ <b>Hunting bought a new idea for $1,620</b>
Shipping costs fall as Red Sea routes reopen, lifting impor…
Bought AMZN, COST
Sells if: container rates rise again for 2 weeks in a row
Or by Fri 26 Feb 2027 at the latest · details: /idea_12""",
    'hunt_cycle_report:6': """⚠️ <b>Hunting can't open ideas: stock list won't download</b>
No new ideas were bought. Open ideas still follow their sell rules.
Your stocks and cash are still managed by Hunting.
I retry every 15 min while the US market is open.
Nothing for you to do.""",
    # Rule correction: §2.5: amounts under $10 retain cents.
    'hunt_cycle_report:7': """Hunting's AI used up yesterday's $5.00 budget · new ideas again today""",
    'hunt_cycle_report:8': """Hunting's AI didn't answer yesterday · open ideas were still watched""",
    'hunt_cycle_report:9': """Idea #7 ends on Fri 29 Jan · +2.6% so far · /idea_7""",
    'hunt_cap_warning:1': """Held back today: 2 new ideas (the limit is 2 per run)""",
    'hunt_cap_warning:2': """Held back today: 2 new ideas (limit 2 per run) · 1 sale (limit 4 a day)""",
    # Rule correction: §2.2: explicit money reassurance and no-action ending for a warning.
    'hunt_cap_warning:3': """⚠️ <b>Hunting's AI asked for too much 3 days in a row</b>
The extra requests were held back by the limits. Nothing risky was traded.
Your stocks and cash are untouched.
Nothing for you to do.""",
    # Rule correction: §2.2: explicit money reassurance for a warning.
    'hunt_recovery_aborted:1': """⚠️ <b>Hunting is stuck on an unfinished GEV order</b>
Hunting won't trade until it's sorted · Hold and Crypto are not affected.
Your stocks and cash are untouched.
I retry every minute and will message when it's fixed.
Nothing for you to do.""",
    'hunt_recovery_aborted:2': """🚨 <b>Hunting still stuck after 2 hours: a GEV order</b>
I can't tell whether the order went through at Alpaca. Your money is untouched.
To fix: paste this message into Claude.""",
    # Rule correction: §2.7 names GEV only once, in the title.
    'hunt_recovery_aborted:3': """✅ <b>Fixed: Hunting's GEV order is sorted</b>
4 shares were bought and are now in the records. Hunting trades again.""",
    'hunt_weekly_report:1': """✅ <b>Hunting this week: 1 idea closed at -4.1%, 1 new</b>
Open ideas: +2.6% so far ($3,242 in GEV, ETN, VRT)
So far 1 of 3 closed ideas beat the S&amp;P 500.
AI cost this week: $11.87 (15 runs)
Biggest moves it missed: MRNA -14.2%, FSLR +7.0% · more: /hunting""",
    'hunt_weekly_report:2': """✅ <b>Hunting this week: nothing bought, nothing closed</b>
Open ideas: +1.1% so far ($6,480 in 6 stocks)
AI cost this week: $9.40 (15 runs)""",
    'hunt_weekly_report:3': """✅ <b>Hunting this week: 2 new ideas</b>
Open ideas: +0.4% so far ($6,480 in 6 stocks)
No idea has been closed yet.
AI cost this week: $10.12 (15 runs)""",
    'cmd_status:1': """✅ <b>Total $132,412 · up $412 (+0.3%) today</b>
Hold $80,089 · +$301 today
Crypto $19,912 · +$111 today
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)
Hold is 0.6% ahead of the halal market
Crypto is 4.2% ahead of the top-20 coins
More: /stocks /crypto /trades""",
    'cmd_status:2': """✅ <b>Total $132,424 · up $12 today</b>
Hold $80,089 · US market opens at 5:30 pm
Crypto $19,924 · +$12 today
Hunting off · $32,411 in cash
Since 25 Nov: +$2,778 (+2.1%)
Hold is 0.6% ahead of the halal market
Crypto is 4.3% ahead of the top-20 coins
More: /stocks /crypto /trades""",
    'cmd_status:3': """✅ <b>Total $132,390 · down $22 today</b>
Hold $80,089 · US market is closed today
Crypto $19,890 · -$22 today
Hunting off · $32,411 in cash
Since 25 Nov: +$2,744 (+2.1%)
Hold is 0.6% ahead of the halal market
Crypto is 4.1% ahead of the top-20 coins
More: /stocks /crypto /trades""",
    'cmd_status:4': """✅ <b>Total $129,671 · up $25 since launch</b>
Hold $77,830 · 25 stocks bought today
Crypto $19,430 · no coins yet
Hunting off · $32,411 in cash
Comparisons with the market start after the first full day.
More: /stocks /crypto /trades""",
    'cmd_status:5': """⚠️ <b>Total $132,412 · as of last night's close</b>
Stock prices aren't loading right now, so Hold shows last night's value.
Hold $80,089 · Crypto $19,912 · Hunting off, $32,411 in cash
Try again in a few minutes.""",
    'cmd_status:6': """🚨 <b>Total $120,263 · down $1,320 (-1.1%) today</b>
Hold $67,940 · -$1,320 today
Crypto $19,912 · no change today
Hunting off · $32,411 in cash
Since 25 Nov: -$9,383 (-7.2%)
Hold paused itself: down 15.2% from its high · /resume_hold
More: /stocks /crypto /trades""",
    # Rule correction: §6.7: table columns use the mandated widths 6 + 8 + 8. §2.6: show the year across New Year.
    'cmd_positions:1': """✅ <b>Hold $80,089 · up $2,302 (+3.0%) since 25 Nov</b>
25 stocks worth $76,303 · $3,786 in cash
Best SNDK +18.3% · worst ABNB -5.6%
Each stock: worth now · change since it was bought
<pre>SNDK    $3,691  +18.3%
LRCX    $3,662  +10.8%
AMAT    $3,420   +7.2%
KLAC    $2,756   +6.3%
TSLA    $3,097   +5.7%
AMD     $3,252   +5.4%
ANET    $3,272   +4.2%
GOOGL   $3,072   +3.8%
NVDA    $3,112   +3.4%
AVGO    $2,979   +2.9%
STX     $2,921   +2.5%
WDC     $3,184   +1.9%
QCOM    $2,997   +1.6%
MSFT    $2,988   +1.1%
BSX     $2,995   +0.9%
ISRG    $2,968   +0.3%
ADI     $2,987   -0.1%
TXN     $3,047   -0.9%
EW      $3,014   -1.1%
CAT     $2,909   -1.3%
JNJ     $3,061   -1.9%
TJX     $2,930   -2.4%
LLY     $2,256   -2.7%
PANW    $2,939   -3.9%
ABNB    $2,794   -5.6%</pre>
Next rebalance: Mon 4 Jan 2027, about 6 pm""",
    # Rule correction: §6.7: table columns use the mandated widths 6 + 8 + 8. §2.6: show the year across New Year.
    'cmd_positions:2': """✅ <b>Hold $80,089 · up $2,302 (+3.0%) since 25 Nov</b>
25 stocks worth $76,303 · $3,786 in cash
Best SNDK +18.3% · worst ABNB -5.6%
Each stock: worth now · change since it was bought
<pre>SNDK    $3,691  +18.3%
LRCX    $3,662  +10.8%
AMAT    $3,420   +7.2%
KLAC    $2,756   +6.3%
TSLA    $3,097   +5.7%
AMD     $3,252   +5.4%
ANET    $3,272   +4.2%
GOOGL   $3,072   +3.8%
NVDA    $3,112   +3.4%
AVGO    $2,979   +2.9%
STX     $2,921   +2.5%
WDC     $3,184   +1.9%
QCOM    $2,997   +1.6%
MSFT    $2,988   +1.1%
BSX     $2,995   +0.9%
ISRG    $2,968   +0.3%
ADI     $2,987   -0.1%
TXN     $3,047   -0.9%
EW      $3,014   -1.1%
CAT     $2,909   -1.3%
JNJ     $3,061   -1.9%
TJX     $2,930   -2.4%
LLY     $2,256   -2.7%
PANW    $2,939   -3.9%
ABNB    $2,794   -5.6%</pre>
Hunting · 3 stocks worth $3,327
<pre>VRT     $1,125   +4.2%
ETN     $1,103   +2.0%
GEV     $1,099   +1.7%</pre>
Next rebalance: Mon 4 Jan 2027, about 6 pm""",
    'cmd_positions:3': """⏸️ <b>No stocks yet</b>
Hold buys its 25 halal stocks on the first US trading day, about 6 pm.""",
    # Rule correction: §2.8 and §6.7: retain the saved table; the catalogue excerpt says it is shown. §2.6: show the year across New Year.
    'cmd_positions:4': """⚠️ <b>Hold $80,089 · as of last night's close</b>
Stock prices aren't loading right now. The table shows last night's values.
<pre>SNDK    $3,691  +18.3%
LRCX    $3,662  +10.8%
AMAT    $3,420   +7.2%
KLAC    $2,756   +6.3%
TSLA    $3,097   +5.7%
AMD     $3,252   +5.4%
ANET    $3,272   +4.2%
GOOGL   $3,072   +3.8%
NVDA    $3,112   +3.4%
AVGO    $2,979   +2.9%
STX     $2,921   +2.5%
WDC     $3,184   +1.9%
QCOM    $2,997   +1.6%
MSFT    $2,988   +1.1%
BSX     $2,995   +0.9%
ISRG    $2,968   +0.3%
ADI     $2,987   -0.1%
TXN     $3,047   -0.9%
EW      $3,014   -1.1%
CAT     $2,909   -1.3%
JNJ     $3,061   -1.9%
TJX     $2,930   -2.4%
LLY     $2,256   -2.7%
PANW    $2,939   -3.9%
ABNB    $2,794   -5.6%</pre>
Next rebalance: Mon 4 Jan 2027, about 6 pm""",
    # Rule correction: §6.7: table columns use the mandated widths 6 + 8 + 8.
    'cmd_crypto:1': """✅ <b>Crypto $19,912 · up $464 (+2.4%) since 25 Nov</b>
2 coins held (max 10) · $15,903 in cash
<pre>AVAX    $2,004   +3.7%
SOL     $2,005   +1.6%</pre>
Since 25 Nov: 4.2% ahead of the top-20 coins · Bitcoin -3.1%
6 of this month's 20 coins are trending up
Next check: tonight about 3 am
<blockquote expandable>This month's 20 coins
BTC · down for 12 days
ETH · down for 4 days
SOL · up for 9 days · held
XRP · down for 21 days
DOGE · down for 3 days
BNB · up for 6 days
SUI · down for 8 days
ADA · down for 15 days
LINK · up for 15 days
AVAX · up for 2 days · held
TRX · up for 30 days
LTC · down for 5 days
PEPE · down for 11 days
HBAR · down for 7 days
DOT · down for 19 days
BCH · up for 4 days
NEAR · down for 2 days
AAVE · down for 9 days
UNI · down for 13 days
ENA · down for 6 days</blockquote>""",
    'cmd_crypto:2': """✅ <b>Crypto $19,448 · no change since 25 Nov</b>
No coins held (max 10) · $19,448 in cash
It buys a coin on the night its trend turns up.
7 of this month's 20 coins are trending up
Next check: tonight about 3 am""",
    # Rule correction: §6.7: the added line is tested inside its full command reply.
    'cmd_crypto:3': """✅ <b>Crypto $19,912 · up $464 (+2.4%) since 25 Nov</b>
2 coins held (max 10) · $15,903 in cash
<pre>AVAX    $2,004   +3.7%
SOL     $2,005   +1.6%</pre>
Since 25 Nov: 4.2% ahead of the top-20 coins · Bitcoin -3.1%
6 of this month's 20 coins are trending up
Not bought last night: AVAX (already 10 coins held)
Next check: tonight about 3 am
<blockquote expandable>This month's 20 coins
BTC · down for 12 days
ETH · down for 4 days
SOL · up for 9 days · held
XRP · down for 21 days
DOGE · down for 3 days
BNB · up for 6 days
SUI · down for 8 days
ADA · down for 15 days
LINK · up for 15 days
AVAX · up for 2 days · held
TRX · up for 30 days
LTC · down for 5 days
PEPE · down for 11 days
HBAR · down for 7 days
DOT · down for 19 days
BCH · up for 4 days
NEAR · down for 2 days
AAVE · down for 9 days
UNI · down for 13 days
ENA · down for 6 days</blockquote>""",
    # Rule correction: §6.7: table columns use the mandated widths 6 + 8 + 8.
    'cmd_crypto:4': """⏸️ <b>Crypto $15,790 · paused by its safety rule</b>
4 coins held (max 10) · $7,930 in cash
<pre>BNB     $2,105   +1.2%
TRX     $1,990   -0.4%
LINK    $1,905   -3.8%
SOL     $1,860   -6.1%</pre>
Coins are still sold when their trend turns down. No new coins.
To restart buying: /resume_crypto""",
    # Rule correction: §6.7: table columns use the mandated widths 6 + 8 + 8.
    'cmd_crypto:5': """⚠️ <b>Crypto $19,801 · last night's check didn't run</b>
2 coins held (max 10) · $15,903 in cash
<pre>AVAX    $1,949   +0.8%
SOL     $1,949   -1.2%</pre>
Coin prices wouldn't load. Next try tonight about 3 am""",
    # Rule correction: §2.7/6.7: side + symbol is one label column; its separator preserves the 28-character example.
    'cmd_trades:1': """<b>Recent trades</b>
Thu 10 Dec · Crypto
<pre>Sold   SOL     $1,779  +5.7%
Bought AVAX    $1,933</pre>
Tue 1 Dec · monthly rebalance
<pre>Sold   XOM     $3,221  -0.3%
Sold   MU      $2,952  +1.9%
Sold   AAPL    $2,893  -5.1%
Sold   CVX     $2,826  -2.2%
Sold   GE      $2,744  -1.4%
Bought EW      $3,048
Bought TJX     $3,002
Bought BSX     $2,968
Bought ABNB    $2,960
Bought QCOM    $2,950</pre>
For sales: what it brought · result against what it cost.""",
    # Rule correction: §2.6: show the year across New Year.
    'cmd_trades:2': """<b>Recent trades</b>
No trades in the last 30 days.
Hold trades next on Mon 4 Jan 2027 · Crypto checks every night about 3 am.""",
    # Rule correction: §2.6: show the year across New Year.
    'cmd_health:1': """✅ <b>Bot is running · everything on time</b>
Last sign of life: 2 min ago
Crypto check: ran at 3:06 am · next tonight about 3 am
Halal check: done today at 6:01 pm
Monthly rebalance: done Tue 1 Dec · next Mon 4 Jan 2027
Connections: Alpaca OK · internet OK · records OK
Buying: on""",
    'cmd_health:2': """🚨 <b>Bot is running · 1 thing needs you</b>
Since Fri 27 Nov, 6:01 pm: share counts don't match (MU)
Hold can't trade until it's fixed. To fix: paste this message into Claude.
Last sign of life: 1 min ago
Crypto check: ran at 3:06 am · next tonight about 3 am
Halal check: blocked
Monthly rebalance: next Tue 1 Dec
Connections: Alpaca OK · internet OK · records OK
Buying: on""",
    'cmd_health:3': """⚠️ <b>Bot is running · 2 heads-ups</b>
Memory use is high (2.3 GB). A restart clears it.
The computer has 4.2 GB of disk left. Please free some space.
Last sign of life: 3 min ago
Crypto check: ran at 3:06 am · next tonight about 3 am
Halal check: not today (all buying is paused)
Monthly rebalance: waiting for /resume
Connections: Alpaca OK · internet OK · records OK
Buying: paused by you since Sun 3 Jan, 10:10 pm · /resume""",
    # Rule correction: §2.6: show the year across New Year.
    'cmd_health:4': """⚠️ <b>Bot is running · Crypto didn't run last night</b>
Coin prices wouldn't load on all 6 tries. Next try tonight about 3 am. Nothing for you to do.
Last sign of life: 2 min ago
Crypto check: last ran Tue 8 Dec at 3:06 am
Halal check: done today at 6:01 pm
Monthly rebalance: done Tue 1 Dec · next Mon 4 Jan 2027
Connections: Alpaca OK · internet OK · records OK
Buying: on""",
    'cmd_pause_resume_reply:1': """⏸️ <b>All buying is paused</b>
Crypto still sells a coin when its trend turns down. No new coins.
Hold buys nothing. A stock that leaves the halal list is still sold.
Protective sales continue while buying is paused.
To undo: /resume""",
    'cmd_pause_resume_reply:2': """✅ <b>Buying is back on</b>
Hold: halal check today about 6 pm
Crypto: next check tonight about 3 am""",
    'cmd_pause_resume_reply:3': """⏸️ <b>Buying was already paused</b>
Since today at 2:10 pm. Nothing changed.
To undo: /resume""",
    'cmd_pause_resume_reply:4': """✅ <b>Buying is back on</b>
Hold: this month's rebalance starts within 15 min
Crypto: next check tonight about 3 am""",
    'cmd_pause_resume_reply:5': """✅ <b>Buying was already on</b>
Nothing changed.""",
    'cmd_pause_resume_reply:6': """⏸️ <b>All buying is paused</b>
Crypto still sells a coin when its trend turns down. No new coins.
Hold buys nothing. A stock that leaves the halal list is still sold.
Hunting still closes its ideas. No new ideas.
Protective sales continue while buying is paused.
To undo: /resume""",
    'cmd_pause_sleeve:1': """⏸️ <b>Crypto is paused: no new coins</b>
Your 2 coins stay. Each is still sold when its trend turns down.
This pause stays on after a restart.
To undo: /resume_crypto""",
    'cmd_pause_sleeve:2': """⏸️ <b>Hold is paused: no new buying</b>
Your 25 stocks stay. A stock that leaves the halal list or the top 40 is still sold.
The monthly buying is skipped. This pause stays on after a restart.
To undo: /resume_hold""",
    'cmd_pause_sleeve:3': """⏸️ <b>Crypto was already paused</b>
By you, since Mon 7 Dec. Nothing changed.
To undo: /resume_crypto""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'cmd_pause_sleeve:4': """<b>Which one?</b> /pause_hold · /pause_crypto · everything: /pause""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'cmd_pause_sleeve:5': """<b>Hunting is switched off</b>, so there is nothing to pause.""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'cmd_pause_sleeve:6': """<b>The strategies haven't started yet</b>, so there is nothing to pause.""",
    'cmd_resume_sleeve:1': """✅ <b>Crypto is buying again</b>
Its safety limit now counts from today's value, $19,448: it pauses again 20% below its next high.
Next check: tonight about 3 am""",
    'cmd_resume_sleeve:2': """✅ <b>Hold is buying again</b>
Its safety limit now counts from today's value, $67,940: it pauses again 15% below its next high.
Next buying: at the monthly rebalance, Mon 1 Mar about 6 pm""",
    'cmd_resume_sleeve:3': """✅ <b>Crypto wasn't paused</b>
Nothing changed.""",
    'cmd_resume_sleeve:4': """⚠️ <b>Couldn't restart Crypto: no price for AVAX right now</b>
It stays paused. Try again in a few minutes.""",
    # Rule correction: §3.1/3.2: include launch and quiet-hour sound exceptions.
    'cmd_help:1': """<b>What you can ask me</b>
/money · your total, today, since launch
/stocks · the stocks you own, best to worst
/crypto · your coins and this month's coin list
/trades · recent buys and sells
/health · is the bot running, did today's jobs run
/pause · stop all buying · /resume · start it again
/inbox · things that need you · /done_7 · finish request 7. Urgent requests ring at night.

✅ fine · ⚠️ heads-up, nothing to do · 🚨 needs you · ⏸️ paused or off
Only 🚨, halal sales and the launch make a sound, outside 11 pm to 8 am.
One silent summary every day at 8 am.
All times are Riyadh time. "Today" means since the 8 am summary.""",
    # Rule correction: §6.7: the added command is tested in the complete help reply; sound follows §3.
    'cmd_help:2': """<b>What you can ask me</b>
/money · your total, today, since launch
/stocks · the stocks you own, best to worst
/crypto · your coins and this month's coin list
/trades · recent buys and sells
/health · is the bot running, did today's jobs run
/pause · stop all buying · /resume · start it again
/hunting · the AI's ideas, open and waiting
/inbox · things that need you · /done_7 · finish request 7. Urgent requests ring at night.

✅ fine · ⚠️ heads-up, nothing to do · 🚨 needs you · ⏸️ paused or off
Only 🚨, halal sales and the launch make a sound, outside 11 pm to 8 am.
One silent summary every day at 8 am.
All times are Riyadh time. "Today" means since the 8 am summary.""",
    # Rule correction: §2.1: remove greeting; §2.3: explain the four marks; §3: complete sound policy.
    'start_welcome:1': """<b>I trade a practice account for you.</b>
Hold: 25 halal stocks. Once a month I rebalance them: I sell the ones that fell out of my top picks and buy the new ones.
Crypto: up to 10 of the 20 most-traded coins, checked every night about 3 am.
Hunting: ideas an AI finds in the news. Switched off for now.
Hold and Hunting trade in your Alpaca paper account. Crypto is practice money I keep track of myself.
✅ fine · ⚠️ heads-up, nothing to do · 🚨 needs you · ⏸️ paused or off
Only 🚨, halal sales and the launch make a sound, outside 11 pm to 8 am.
One silent summary every day at 8 am.
Start with /money · everything else: /help""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'unknown_command:1': """<b>I don't know</b> /balance. Try /money or /help.""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'unknown_command:2': """<b>I don't know</b> /stock. Did you mean /stocks?""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'cmd_signals:1': """<b>That command is retired.</b> Which coins are trending up or down is in /crypto.""",
    'cmd_theses:1': """⏸️ <b>Hunting is switched off for now</b>
Its $32,411 stays in cash and is not invested.
Switching it on is a settings change: ask Claude.""",
    # Rule correction: §2.5: words for first-line changes; dollars precede percent.  §2.5: amounts under $10 retain cents.
    'cmd_theses:2': """✅ <b>Hunting $32,496 · 2 ideas · up $85 on the open ones</b>
#7 AI power demand lifts grid makers · +$85 (+2.6%) · day 3 · /idea_7
#9 Rate-cut rally in small biotech · waiting for its trigger · /idea_9
AI today: 3 runs, 1 failed · $1.74 of $5.00 used
Not bought today: BABA (not on the stock list)""",
    # Rule correction: §2.5: amounts under $10 retain cents.
    'cmd_theses:3': """✅ <b>Hunting $32,411 · no open ideas</b>
AI today: 1 run · $0.81 of $5.00 used · next run about 9 pm""",
    # Rule correction: §2.5: words for first-line changes; dollars precede percent.
    'cmd_theses:4': """✅ <b>Hunting $32,496 · 2 ideas · up $85 on the open ones</b>
#7 AI power demand lifts grid makers · +$85 (+2.6%) · day 3 · /idea_7
#9 Rate-cut rally in small biotech · waiting for its trigger · /idea_9
AI today: no runs (US market is closed)
<blockquote expandable>Biggest moves this week
SNDK +18.3% · Hold owns it
MRNA -14.2% · the AI never looked at it
VRT +11.0% · Hunting owns it
ENPH -9.8% · an idea existed, too small to buy
TSLA +8.6% · Hold owns it
FSLR +7.0% · looked at, not chosen
COIN -6.6% · an idea is waiting for its trigger</blockquote>""",
    'cmd_thesis:1': """✅ <b>Idea #7: up $85 (+2.6%) after 3 days</b>
AI data-centre power demand lifts grid equipment makers
Why: big tech keeps raising data-centre spending; power grids report record waiting lists.
Holds GEV, ETN, VRT · $3,242 put in
Sells if: two big tech firms cut their 2027 spending
Ends by Fri 29 Jan 2027 (56 days left)
<blockquote expandable>History
Tue 1 Dec, 6:20 pm · bought 4 GEV for $1,081
Tue 1 Dec, 6:20 pm · bought 3 ETN for $1,081
Tue 1 Dec, 6:21 pm · bought 9 VRT for $1,080</blockquote>""",
    'cmd_thesis:2': """✅ <b>Idea #9: waiting, nothing bought yet</b>
Rate-cut rally in small-cap biotech
Waits for: a 0.5% US rate cut
Then buys: VRTX, REGN
Gives up on Fri 15 Jan 2027 if that hasn't happened""",
    # Rule correction: §2.5: words for first-line changes; sales identify cost basis.
    'cmd_thesis:3': """✅ <b>Idea #3: closed, down $133 (-4.1%) after 12 days</b>
Weight-loss drug price cuts hit margins
Why it was closed: the sign that it was wrong showed up.
Held LLY, AMGN · $3,241 put in · $3,108 came back
Result: -$133 (-4.1%) vs what they cost""",
    # Rule correction: §2.2/2.9: one-line pointers have a bold title with commands outside tags.
    'cmd_thesis:4': """<b>I can't find idea #12.</b> Your ideas: /hunting""",
    'cmd_thesis:5': """⏸️ <b>Hunting is switched off for now</b>
Its $32,411 stays in cash and is not invested.
Switching it on is a settings change: ask Claude.""",
    'cmd_unauthorized_and_errors:1': """⚠️ <b>Couldn't get that right now</b>
Alpaca didn't answer. Try again in a minute.
If it keeps happening: /health""",
    'cmd_unauthorized_and_errors:2': """⚠️ <b>Couldn't get that right now</b>
Something went wrong on my side. Try again in a minute.
If it keeps happening: paste this message into Claude.""",
    # Rule correction: Hidden alias: exactly the canonical reply defined in the catalogue.
    'cmd_today:1': """✅ <b>Total $132,412 · up $412 (+0.3%) today</b>
Hold $80,089 · +$301 today
Crypto $19,912 · +$111 today
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)
Hold is 0.6% ahead of the halal market
Crypto is 4.2% ahead of the top-20 coins
More: /stocks /crypto /trades""",
    # Rule correction: Hidden alias: exactly the canonical reply defined in the catalogue.
    'cmd_performance:1': """✅ <b>Total $132,412 · up $412 (+0.3%) today</b>
Hold $80,089 · +$301 today
Crypto $19,912 · +$111 today
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)
Hold is 0.6% ahead of the halal market
Crypto is 4.2% ahead of the top-20 coins
More: /stocks /crypto /trades""",
    # Rule correction: Hidden alias: exactly the canonical reply defined in the catalogue.
    'cmd_sleeves:1': """✅ <b>Total $132,412 · up $412 (+0.3%) today</b>
Hold $80,089 · +$301 today
Crypto $19,912 · +$111 today
Hunting off · $32,411 in cash
Since 25 Nov: +$2,766 (+2.1%)
Hold is 0.6% ahead of the halal market
Crypto is 4.2% ahead of the top-20 coins
More: /stocks /crypto /trades""",
    # Rule correction: Hidden alias: exactly the canonical reply defined in the catalogue.
    'cmd_judge:1': """✅ <b>Hunting $32,496 · 2 ideas · up $85 on the open ones</b>
#7 AI power demand lifts grid makers · +$85 (+2.6%) · day 3 · /idea_7
#9 Rate-cut rally in small biotech · waiting for its trigger · /idea_9
AI today: 3 runs, 1 failed · $1.74 of $5.00 used
Not bought today: BABA (not on the stock list)""",
    'hunt_cycle_report:10': """""",
    'hunt_cycle_report:11': """""",
    'hunt_recovery_aborted:4': """""",
    'hunt_weekly_report:4': """""",
    'unknown_command:3': """""",
    'cmd_unauthorized_and_errors:3': """""",
    # Rule correction: the 90-character AI limit excludes the "Sells if" label.
    'hunt_cycle_report:12': """✅ <b>Hunting bought a new idea for $3,242</b>
AI data-centre power demand lifts grid equipment makers
Bought GEV, ETN, VRT
Sells if: x&lt;&gt;&amp; this sentence is deliberately long enough to pass the ninety character boundary and…
Or by Fri 29 Jan 2027 at the latest · details: /idea_7""",
    'cmd_pause_sleeve:7': """⏸️ <b>Crypto is paused: no new coins</b>
Your 1 coin stays. Each is still sold when its trend turns down.
This pause stays on after a restart.
To undo: /resume_crypto""",
    # Hidden old-form names accept any capitalisation, including no name.
    'cmd_resume_sleeve:5': """<b>Which one?</b> /resume_hold · /resume_crypto · everything: /resume""",
    'cmd_resume_sleeve:6': """✅ <b>Crypto is buying again</b>
Its safety limit now counts from today's value, $19,448: it pauses again 20% below its next high.
Next check: tonight about 3 am""",
    # The pause's actual persistence and halal-sale policy must be stated truthfully.
    'cmd_pause_resume_reply:7': """⏸️ <b>All buying is paused</b>
Crypto still sells a coin when its trend turns down. No new coins.
Hold buys nothing. A stock that leaves the halal list is still sold.
Protective sales continue while buying is paused.
A bot restart cancels this pause.
To undo: /resume""",
    'hunt_cycle_report:13': """""",
    'hunt_cap_warning:4': """""",
}


def day(value):
    return datetime.fromisoformat(value).date()


def _rendered_examples():
    out = {}
    facts_by_id = {}
    now = at("2026-12-24T08:00")
    launch = day("2026-11-25")
    change = m.Change
    snap = m.StrategySnapshot
    extra = m.SummaryExtra
    daily = m.DailySummaryFacts(
        now=now, total=132412, day_change=change(412, 0.3),
        hold=snap(value=80089, change=change(301)),
        crypto=snap(value=19912, change=change(111)),
        hunting=snap(value=32411, cash=32411, enabled=False),
        launch_date=launch, since_change=change(2766, 2.1),
    )

    def put(name, index, facts):
        message = getattr(m, name)(facts)
        out[f"{name}:{index}"] = message
        facts_by_id[f"{name}:{index}"] = facts
        return message

    def daily_case(index, **values):
        return put("daily_summary", index, replace(daily, **values))

    daily_case(1)
    daily_case(2, total=131930, day_change=change(-482, -0.4),
               hold=snap(value=79560, change=change(-529)),
               crypto=snap(value=19959, change=change(47)),
               since_change=change(2284, 1.8), crypto_sold=("SOL",), crypto_bought=("AVAX",))
    daily_case(3, now=at("2026-12-27T08:00"), total=132390, day_change=change(-22, -0.0166),
               us_market_closed=True, crypto=snap(value=19890, change=change(-22)),
               since_change=change(2744, 2.1))
    week = put("weekly_summary", 1, m.WeeklySummaryFacts(now=now, change=change(1120, 0.9)))
    daily_case(4, now=at("2026-12-26T08:00"), week=week)
    daily_case(5, now=at("2026-11-26T08:00"), total=129727, day_change=change(81),
               hold=snap(value=77843, change=change(56)),
               crypto=snap(value=19473, change=change(25)), first_summary=True,
               hold_bought_yesterday=25, crypto_no_coins=True)
    crypto_failed = put("crypto_daily_run_failed", 1, m.CryptoDailyRunFailedFacts(
        nights=1, cause_code="prices", value=19801))
    # The first line is the strategy row; the second is its daily-summary note.
    failed_note = replace(crypto_failed, html=crypto_failed.html.splitlines()[-1])
    daily_case(6, total=132301, day_change=change(301, 0.2), crypto_failed=True,
               crypto=snap(value=19801), since_change=change(2655, 2.0),
               extras=(extra(failed_note, 3),))
    heads_up = put("rebalance_heads_up", 1, m.RebalanceHeadsUpFacts(
        now=at("2026-11-30T08:00"), rebalance_date=day("2026-12-01")))
    daily_case(7, now=at("2026-11-30T08:00"), total=130624, day_change=change(30),
               hold=snap(value=79025), us_market_closed=True,
               crypto=snap(value=19188, change=change(30)), since_change=change(978, 0.8),
               extras=(extra(heads_up, 4),))
    safety_pause = put("paused_reminder", 1, m.PausedReminderFacts(
        now=now, strategy="Hold", since=day("2026-12-20"), reason="drawdown", days=5))
    daily_case(8, total=120359, day_change=change(96, 0.1),
               hold=snap(value=68036, change=change(96), paused="safety"),
               crypto=snap(value=19912, change=change(0)), since_change=change(-9287, -7.2),
               extras=(extra(safety_pause, 2),))
    mismatch_note = put("hold_offlist_check_failed", 7, m.HoldOfflistCheckFailedFacts(
        now=now, cause_code="mismatch", mode="open_summary", days=2))
    daily_case(9, day_change=change(0), us_market_closed=True,
               crypto=snap(value=19912, change=change(0)), extras=(extra(mismatch_note, 1),))
    manual_pause = put("paused_reminder", 2, m.PausedReminderFacts(
        now=now, strategy="Crypto", since=day("2026-12-07")))
    today_rebalance = put("rebalance_heads_up", 2, m.RebalanceHeadsUpFacts(
        now=at("2026-12-01T08:00"), rebalance_date=day("2026-12-01")))
    missing_coin = put("crypto_coin_data_missing", 1, m.CryptoCoinDataMissingFacts(coin="DOT"))
    warning_line = put("safety_early_warning", 4, m.SafetyEarlyWarningFacts(
        now=now, strategy="Hold", rule="drawdown", drop_pct=11, limit=15, summary=True))
    # The hidden early warning explains the warning mark; a manual pause does not.
    daily_case(10, extras=(extra(manual_pause, 2), extra(today_rebalance, 4),
                           extra(missing_coin, 5), extra(warning_line, 5)))
    daily_case(11, total=132496, day_change=change(496, 0.4),
               hunting=snap(value=32495, change=change(84), ideas_open=2),
               since_change=change(2850, 2.2))
    daily_case(12, day_change=change(640, 0.5), previous_summary=day("2026-12-22"),
               hold=snap(value=80089, change=change(520)), crypto=snap(value=19912, change=change(120)))

    reminder_item = m.ReminderItem(kind="safety", at=at("2026-12-24T00:10"), drop_pct=15.2)
    put("needs_you_reminder", 1, m.NeedsYouReminderFacts(now=now, items=(reminder_item,)))
    put("needs_you_reminder", 2, m.NeedsYouReminderFacts(now=now, items=(
        reminder_item, m.ReminderItem(kind="crypto", cause_code="prices"))))

    monthly = m.MonthlyReportFacts(
        now=at("2026-12-01T08:00"), month=day("2026-11-01"), total=130720,
        change=change(1074, 0.8), hold=m.MonthlyStrategy(change=change(1334, 1.7), gap=0.5),
        crypto=m.MonthlyStrategy(change=change(-260, -1.3), gap=1.6),
        hunting=m.MonthlyStrategy(enabled=False, cash=32411), yesterday=change(96, 0.1),
        launch_date=launch, rebalance_date=day("2026-12-01"))
    put("monthly_report", 1, monthly)
    put("monthly_report", 2, replace(monthly, now=at("2027-01-01T08:00"), month=day("2026-12-01"),
        total=132412, change=change(1692, 1.3), hold=m.MonthlyStrategy(change=change(968, 1.2), gap=0.3),
        crypto=m.MonthlyStrategy(change=change(724, 3.8), gap=2.1), yesterday=change(412, 0.3),
        launch_date=None, rebalance_date=day("2027-01-04"), market_closed_today=True))
    put("monthly_report", 3, replace(monthly, now=at("2027-02-01T08:00"), month=day("2027-01-01"),
        total=130102, change=change(-2310, -1.7), hold=m.MonthlyStrategy(change=change(-1890, -2.4), gap=0.4),
        crypto=m.MonthlyStrategy(change=change(-420, -2.1), gap=-1.2), yesterday=change(-140, -0.1),
        launch_date=None, rebalance_date=day("2027-02-01")))
    put("monthly_report", 4, replace(monthly, now=at("2027-03-01T08:00"), month=day("2027-02-01"),
        total=125622, change=change(-4480, -3.4), hold=m.MonthlyStrategy(change=change(-360, -0.5), gap=-0.2),
        crypto=m.MonthlyStrategy(change=change(-4120, -21.1), paused="safety"), yesterday=change(15, 0.01),
        launch_date=None, rebalance_date=day("2027-03-01")))
    put("monthly_report", 5, replace(monthly, now=at("2027-04-01T08:00"), month=day("2027-03-01"),
        total=127727, change=change(2105, 1.7), hold=m.MonthlyStrategy(change=change(1410, 1.8), gap=0.6),
        crypto=m.MonthlyStrategy(change=change(385, 2.5), gap=0.9),
        hunting=m.MonthlyStrategy(change=change(310, 1), ideas_closed=3, profitable_ideas=2),
        yesterday=change(220, 0.2), launch_date=None, rebalance_date=day("2027-04-01")))
    put("weekly_summary", 2, m.WeeklySummaryFacts(now=now, change=change(-640, -0.5)))
    put("weekly_summary", 3, m.WeeklySummaryFacts(now=now, change=change(310, 0.2), since_launch=True))
    put("rebalance_heads_up", 3, m.RebalanceHeadsUpFacts(
        now=at("2027-03-31T08:00"), rebalance_date=day("2027-04-01")))
    put("rebalance_heads_up", 4, m.RebalanceHeadsUpFacts(
        now=at("2027-01-01T08:00"), rebalance_date=day("2027-01-04"), holiday_date=day("2027-01-01")))
    for index, field in ((5, "hold_paused"), (6, "globally_paused")):
        put("rebalance_heads_up", index, m.RebalanceHeadsUpFacts(
            now=at("2026-11-30T08:00"), rebalance_date=day("2026-12-01"), **{field: True}))
    global_pause_note = put("paused_reminder", 3, m.PausedReminderFacts(
        now=at("2027-01-04T08:00"), strategy=None, since=day("2027-01-03")))
    put("paused_reminder", 4, m.PausedReminderFacts(
        now=now, strategy="Hold", since=day("2026-12-23"), reason="refused", days=2))
    put("close_not_recorded", 1, m.CloseNotRecordedFacts())
    put("close_not_recorded", 2, m.CloseNotRecordedFacts(days=2, cause_code="prices"))
    put("stock_split", 1, m.StockSplitFacts(symbol="NVDA", old_shares=16, new_shares=160, ratio_new=10, ratio_old=1))
    put("stock_split", 2, m.StockSplitFacts(symbol="XYZ", old_shares=15, new_shares=3, ratio_new=1, ratio_old=5))

    def sales(names):
        return tuple(m.Sale(symbol=name, proceeds=None, result=None) for name in names)

    def purchases(names):
        return tuple(m.Purchase(symbol=name, amount=None) for name in names)

    rebalance = m.HoldRebalanceReportFacts(
        now=at("2026-12-01T18:00"), month=day("2026-12-01"), next_date=day("2027-01-04"),
        hold_value=79040, cash=3786, sold=sales(("AAPL", "CVX", "GE", "MU", "XOM")),
        bought=purchases(("ABNB", "BSX", "EW", "QCOM", "TJX")),
        sold_total=14636, sold_result=change(-212), bought_total=14928)
    put("hold_rebalance_report", 1, rebalance)
    put("hold_rebalance_report", 2, replace(rebalance,
        now=at("2026-11-25T18:00"), month=day("2026-11-01"), next_date=day("2026-12-01"),
        hold_value=77830, cash=4078, sold=(), sold_total=None, sold_result=None,
        bought=(), bought_count=25, bought_total=73709, first_purchase=True))
    put("hold_rebalance_report", 3, replace(rebalance,
        sold=(), bought=(), sold_total=None, sold_result=None, bought_total=None,
        hold_value=80089, stock_count=25))
    put("hold_rebalance_report", 4, replace(rebalance,
        now=at("2027-01-04T18:00"), month=day("2027-01-01"), next_date=day("2027-02-01"),
        sold=(), bought=(), sold_total=None, sold_result=None, bought_total=None,
        top_up=("JNJ", "TXN"), trimmed=("NVDA",), hold_value=80050, cash=1210))
    put("hold_rebalance_report", 5, replace(rebalance,
        now=at("2027-02-01T18:00"), month=day("2027-02-01"), next_date=day("2027-03-01"),
        sold=sales(("AAPL", "CVX", "GE", "MU", "XOM", "JNJ", "TXN")),
        bought=purchases(("ABNB", "BSX", "EW", "QCOM", "TJX", "NVDA", "AMAT")),
        sold_total=20480, sold_result=change(-120), bought_total=20610, hold_value=79870, cash=2140))
    put("hold_rebalance_report", 6, replace(rebalance, delayed_at=at("2026-12-01T19:15")))
    put("hold_rebalance_report", 7, replace(rebalance,
        now=at("2027-01-04T18:00"), month=day("2027-01-01"), next_date=day("2027-02-01"),
        sold=sales(("AAPL", "CVX", "GE", "MU", "XOM", "JNJ", "TXN", "MSFT", "ORCL")),
        bought=purchases(("ABNB", "BSX", "EW", "QCOM", "TJX", "NVDA", "AMAT", "KLAC", "LRCX")),
        sold_total=26300, sold_result=change(1480), bought_total=26410,
        hold_value=80340, cash=2020, trading_cost=95))
    failed = m.HoldRebalanceFailedFacts(now=at("2026-12-01T18:30"), cause_code="halal_list", halal_check_waits=True)
    put("hold_rebalance_failed", 1, failed)
    put("hold_rebalance_failed", 2, replace(failed, cause_code="price", symbol="ORCL", halal_check_waits=False))
    put("hold_rebalance_failed", 3, replace(failed, cause_code="partial", symbol="KLAC", done_count=18,
        planned_count=25, cash=21300, retry_at=at("2026-12-01T18:30")))
    put("hold_rebalance_failed", 4, replace(failed, cause_code="other_orders", symbol="MSFT"))
    put("hold_rebalance_failed", 5, replace(failed, cause_code="other_orders", symbol="MSFT", stage="alarm"))
    put("hold_rebalance_failed", 6, replace(failed, now=at("2026-12-03T00:00"), stage="alarm", since=day("2026-12-01")))
    put("hold_rebalance_failed", 7, replace(failed, now=at("2026-12-02T08:00"), stage="summary"))
    mismatch = m.ShareMismatch(symbol="MU", recorded=12, alpaca=11)
    offlist = m.HoldOfflistCheckFailedFacts(now=now, cause_code="mismatch", mismatches=(mismatch,))
    put("hold_offlist_check_failed", 1, offlist)
    put("hold_offlist_check_failed", 2, replace(offlist, cause_code="halal_list", mismatches=()))
    put("hold_offlist_check_failed", 3, replace(offlist, mismatches=(mismatch,
        m.ShareMismatch(symbol="AAPL", recorded=2, alpaca=1), m.ShareMismatch(symbol="GE", recorded=2, alpaca=1))))
    put("hold_offlist_check_failed", 4, replace(offlist, hunting_blocked=True))
    put("hold_offlist_check_failed", 5, replace(offlist, cause_code="alpaca", mismatches=()))
    put("hold_offlist_check_failed", 6, replace(offlist, cause_code="halal_list", mismatches=(), mode="missed_summary"))

    paused_rebalance = m.HoldRebalancePausedNoopFacts(
        now=at("2027-03-01T18:00"), month=day("2027-03-01"), since=day("2027-02-10"),
        stock_count=25, reason="drawdown", limit=15)
    put("hold_rebalance_paused_noop", 1, paused_rebalance)
    put("hold_rebalance_paused_noop", 2, replace(paused_rebalance, reason="manual", since=day("2027-01-05")))
    # The sale example gives no pause date/reason: reuse the preceding manual pause.
    put("hold_rebalance_paused_noop", 3, replace(paused_rebalance, reason="manual", since=day("2027-01-05"),
        sold=sales(("ABNB", "TJX")), sold_total=6050, sold_result=change(64)))
    put("global_pause_skipped_rebalance", 1, m.GlobalPauseSkippedRebalanceFacts(month=day("2027-01-01"), stock_count=25))
    out["global_pause_skipped_rebalance:2"] = global_pause_note
    halal_sale = m.HoldOfflistExitFacts(now=at("2026-11-27T18:00"), next_date=day("2026-12-01"),
        sales=(m.Sale(symbol="TSLA", proceeds=2814, result=change(-2.25, -0.1), shares=7),))
    put("hold_offlist_exit", 1, halal_sale)
    put("hold_offlist_exit", 2, replace(halal_sale,
        sales=(m.Sale(symbol="TSLA", proceeds=3020, result=change(204, 7.3), shares=7),)))
    put("hold_offlist_exit", 3, replace(halal_sale, sales=sales(("TSLA", "INTC")),
        proceeds=5100, result=change(140, 2.8)))
    put("hold_offlist_exit", 4, replace(halal_sale, partial=True, remaining_shares=2,
        sales=(m.Sale(symbol="TSLA", proceeds=None, result=None, shares=5, original_shares=7),),
        retry_at=at("2026-11-27T18:15")))
    put("hold_offlist_exit", 5, replace(halal_sale, completed_remainder=True, remaining_shares=2))
    for index, strategy, side, name, quantity, amount, reason in (
        (1, "Hold", "buy", "NVDA", 16.88, 3082, "cash"),
        (2, "Hold", "sell", "MU", 12, 2952, "shares"),
        (3, "Hunting", "buy", "GEV", 4, 1081, "reused"),
    ):
        put("ledger_refused_fill", index, m.LedgerRefusedFillFacts(
            strategy=strategy, side=side, symbol=name, shares=quantity, amount=amount, reason=reason))
    stale = m.HalalListStaleFacts(now=at("2026-12-03T18:00"), age_days=9, limit_date=day("2026-12-24"))
    put("halal_list_stale", 1, stale)
    put("halal_list_stale", 2, replace(stale, now=at("2026-12-17T18:00"), age_days=23))
    put("halal_list_stale", 3, replace(stale, updated_at=at("2026-12-03T18:01")))

    safety = m.SleeveAutoPausedFacts(strategy="Hold", rule="drawdown", now=now,
        value=67940, high=80089, limit=15, drop_pct=15.2, holdings=25)
    put("sleeve_auto_paused", 1, safety)
    put("sleeve_auto_paused", 2, replace(safety, rule="underperformance", gap=5.6,
        own_pct=1.2, market_pct=6.8, start_date=launch, limit=5))
    put("sleeve_auto_paused", 3, replace(safety, strategy="Crypto", value=15790, high=19912,
        limit=20, drop_pct=20.7, holdings=4))
    put("sleeve_auto_paused", 4, replace(safety, strategy="Crypto", rule="comparison_missing", holdings=4))
    put("sleeve_auto_paused", 5, replace(safety, strategy="Hunting", value=29040, high=32411,
        limit=10, drop_pct=10.4, holdings=None))
    warning = m.SafetyEarlyWarningFacts(strategy="Hold", rule="drawdown", now=now,
        value=71920, high=80089, limit=15, drop_pct=10.2)
    put("safety_early_warning", 1, warning)
    put("safety_early_warning", 2, replace(warning, strategy="Crypto", value=17224, high=19912,
        limit=20, drop_pct=13.5))
    put("safety_early_warning", 3, replace(warning, rule="underperformance", gap=4.1,
        own_pct=1.4, market_pct=5.5, limit=5, start_date=launch, check_start=day("2027-05-26")))

    sol = m.Sale(symbol="SOL/USDT", proceeds=1779, cost=1683, days=12, result=change(96, 5.7))
    avax = m.Purchase(symbol="AVAX/USDT", amount=1933)
    crypto = m.CryptoDailyRunFacts(now=at("2026-12-24T03:10"), value=19541, coins_held=4,
        sales=(sol,), purchases=(avax,))
    put("crypto_daily_run", 1, crypto)
    put("crypto_daily_run", 2, replace(crypto, sales=(), value=19448, coins_held=3))
    put("crypto_daily_run", 3, replace(crypto, sales=(m.Sale(symbol="ETH", proceeds=1820,
        cost=1878, days=9, result=change(-58, -3.1)),), purchases=(), value=19390, coins_held=2))
    # Only the aggregate purchase total and sale results are supplied by this example.
    put("crypto_daily_run", 4, replace(crypto, sales=(
        m.Sale(symbol="SOL", proceeds=None, result=change(96, 5.7)),
        m.Sale(symbol="LINK", proceeds=None, result=change(44, 2.3))),
        purchases=purchases(("AVAX", "NEAR", "SUI")), purchase_total=5800, value=19912, coins_held=6))
    put("crypto_daily_run", 5, replace(crypto, sales=(m.Sale(symbol="DOT", proceeds=None,
        result=change(-22, -1.2), missing_nights=3),), purchases=(), value=19410, coins_held=3))
    put("crypto_daily_run", 6, replace(crypto, sales=(), value=19448, coins_held=3,
        late_at=at("2026-12-24T04:05")))
    # The stopped example does not supply a current value/count; omit unknowns.
    put("crypto_daily_run", 7, replace(crypto, purchases=(), stopped=True, value=None, coins_held=None))

    def fragment(message, start, end=None):
        return replace(message, html="\n".join(message.html.splitlines()[start:end]), key=None, kind="fragment")

    out["crypto_daily_run:8"] = fragment(out["daily_summary:1"], 2, 3)
    paused_daily = m.daily_summary(replace(daily, crypto_skipped=2, extras=(extra(manual_pause, 2),)))
    out["crypto_daily_run:9"] = replace(paused_daily, html="\n".join(
        line for line in paused_daily.html.splitlines() if line.startswith("Crypto ")), key=None, kind="fragment")
    put("crypto_daily_run_failed", 2, m.CryptoDailyRunFailedFacts(nights=2, cause_code="prices", coins_held=2))
    out["crypto_daily_run_failed:3"] = out["crypto_daily_run:8"]
    common_coins = ("BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT", "TRX", "SUI", "NEAR", "XLM", "BCH", "ATOM", "APT", "PEPE", "HBAR")
    coin_list = m.CryptoMonthlyCoinListFacts(month=day("2026-12-01"),
        members=common_coins + ("TON", "WIF"), previous_members=common_coins + ("ENA", "UNI"), held=("UNI",))
    put("crypto_monthly_coin_list", 1, coin_list)
    put("crypto_monthly_coin_list", 2, replace(coin_list, month=day("2026-11-01"), previous_members=None, held=()))
    put("crypto_monthly_coin_list", 3, replace(coin_list, month=day("2027-01-01"),
        members=common_coins[:16] + ("TON", "WIF", "TAO", "PENGU"),
        previous_members=common_coins[:16] + ("PEPE", "HBAR", "UNI", "LTC"), held=()))
    put("crypto_monthly_coin_list", 4, replace(coin_list,
        members=common_coins + ("LTC", "TON"), previous_members=common_coins + ("LTC", "UNI"), held=(), excluded=("ENA",)))
    put("crypto_universe_guard_warning", 1, m.CryptoUniverseGuardWarningFacts(coin="ENA", month=day("2026-12-01")))

    launch_facts = m.LaunchAnnouncementFacts(total=129646, hold_money=77787, crypto_money=19448,
        hunting_money=32411, old_stocks=3)
    put("launch_announcement", 1, launch_facts)
    put("launch_announcement", 2, replace(launch_facts, stage="warning", cause_code="old_stocks"))
    put("launch_announcement", 3, replace(launch_facts, stage="alarm", cause_code="alpaca"))
    restart = m.BotRestartedFacts(now=at("2026-12-02T05:00"), downtime=timedelta(minutes=12))
    put("bot_restarted", 1, restart)
    put("bot_restarted", 2, replace(restart, kind="late", downtime=timedelta(hours=3, minutes=10), ran_at=at("2026-12-02T04:20")))
    put("bot_restarted", 3, replace(restart, kind="missed", downtime=timedelta(hours=9), job="halal",
        next_job_at=at("2026-12-02T18:00")))
    put("bot_restarted", 4, replace(restart, kind="unexpected", downtime=timedelta(minutes=47), no_jobs_due=True))
    put("bot_restarted", 5, replace(restart, kind="stop", now=at("2026-12-02T23:02")))
    put("bot_restarted", 6, replace(restart, kind="paused", pause_at=at("2026-12-01T14:10")))
    put("bot_restarted", 7, replace(restart, kind="loop"))
    put("bot_restarted", 8, replace(restart, kind="first", downtime=None))
    put("bot_restarted", 9, replace(restart, kind="pause_unknown"))
    put("bot_stuck", 1, m.BotStuckFacts())
    put("bot_stuck", 2, m.BotStuckFacts(crypto_since=at("2026-12-24T03:00")))
    put("bot_stuck", 3, m.BotStuckFacts(minutes=65, recovered=True))
    health = m.HealthCheckAlertFacts(check="broker")
    put("health_check_alert", 1, health)
    put("health_check_alert", 2, replace(health, recovered=True, minutes=40,
        late_job="halal", ran_at=at("2026-12-24T22:10")))
    put("health_check_alert", 3, replace(health, minutes=120))
    put("health_check_alert", 4, replace(health, check="internet", recovered=True, minutes=25, no_jobs_due=True))
    put("health_check_alert", 5, replace(health, check="internet", recovered=True, minutes=100,
        late_job="crypto", ran_at=at("2026-12-24T04:45")))
    put("health_check_alert", 6, replace(health, check="database"))
    put("health_check_alert", 7, replace(health, check="disk_space", free_gb=4.2))
    put("health_check_alert", 8, replace(health, check="disk_space", free_gb=0.8))
    dashboard = m.GlobalPauseResumePushFacts(now=at("2026-12-01T12:00"), paused=True)
    put("global_pause_resume_push", 2, dashboard)
    put("global_pause_resume_push", 3, replace(dashboard, paused=False,
        next_halal=at("2026-12-01T18:00"), next_crypto=at("2026-12-02T03:05")))
    put("global_pause_resume_push", 4, replace(dashboard, hunting_enabled=True))
    put("pause_cleared_by_restart", 1, m.PauseClearedByRestartFacts(
        now=at("2026-12-02T08:00"), pause_at=at("2026-12-01T14:10")))
    fixed = m.ProblemFixedFacts(problem_key="problem:stocks:mismatch", kind="mismatch",
        duration=timedelta(days=1, hours=4), ran_at=at("2026-12-24T19:15"))
    put("problem_fixed", 1, fixed)
    put("problem_fixed", 2, replace(fixed, problem_key="problem:hold:halal_list", kind="halal",
        duration=None, late_by=timedelta(hours=1, minutes=15)))
    put("problem_fixed", 3, replace(fixed, problem_key="problem:crypto:run", kind="crypto", duration=None, ran_at=None))
    late_receipt = out["hold_rebalance_report:6"]
    out["problem_fixed:4"] = replace(late_receipt,
        html=next(line for line in late_receipt.html.splitlines() if line.startswith("Done at")), key=None, kind="fragment")
    # Hunting receipts, summary-only notes, and disabled Hunting are all pure facts.
    title = "AI data-centre power demand lifts grid equipment makers"
    hunt = m.HuntCycleReportFacts(
        now=at("2026-12-01T18:20"), enabled=True, idea_id=7, title=title,
        amount=3242, symbols=("GEV", "ETN", "VRT"),
        wrong_if="Two big tech firms cut their 2027 spending", end_date=day("2027-01-29"))
    put("hunt_cycle_report", 1, hunt)
    put("hunt_cycle_report", 2, replace(hunt, event="closed", idea_id=3,
        title="Weight-loss drug price cuts hit margins", result=change(-133, -4.1),
        proceeds=3108, close_reason="proven_wrong"))
    put("hunt_cycle_report", 3, replace(hunt, amount=2162, symbols=("GEV", "ETN"), dropped_symbols=("VRT",)))
    put("hunt_cycle_report", 4, replace(hunt, event="target_sale", symbols=("GEV", "ETN"),
        sale=m.Sale(symbol="VRT", shares=9, proceeds=1092, result=change(12, 1.1))))
    put("hunt_cycle_report", 5, replace(hunt, idea_id=12, amount=1620, symbols=("AMZN", "COST"),
        title="Shipping costs fall as Red Sea routes reopen, lifting importers and retailers",
        wrong_if="Container rates rise again for 2 weeks in a row", end_date=day("2027-02-26")))
    put("hunt_cycle_report", 6, replace(hunt, event="blocked", cause_code="stock_list"))
    put("hunt_cycle_report", 7, replace(hunt, event="budget", budget=5))
    put("hunt_cycle_report", 8, replace(hunt, event="ai_failed"))
    put("hunt_cycle_report", 9, replace(hunt, event="ending", now=at("2027-01-26T08:00"),
        result=change(None, 2.6)))
    put("hunt_cycle_report", 10, replace(hunt, event="waiting_expired"))
    put("hunt_cycle_report", 11, replace(hunt, enabled=False))
    put("hunt_cycle_report", 12, replace(hunt, wrong_if=
        "X<>& this sentence is deliberately long enough to pass the ninety character boundary and keep going."))
    put("hunt_cycle_report", 13, replace(hunt, event="note"))
    cap = m.HuntCapWarningFacts(enabled=True, limits=(m.HuntLimit(number=2, limit=2),))
    put("hunt_cap_warning", 1, cap)
    put("hunt_cap_warning", 2, replace(cap,
        limits=cap.limits + (m.HuntLimit(number=1, kind="sales", limit=4, period="day"),)))
    put("hunt_cap_warning", 3, replace(cap, consecutive_days=3))
    put("hunt_cap_warning", 4, replace(cap, enabled=False))
    recovery = m.HuntRecoveryAbortedFacts(symbol="GEV", enabled=True)
    put("hunt_recovery_aborted", 1, recovery)
    put("hunt_recovery_aborted", 2, replace(recovery, stage="alarm"))
    put("hunt_recovery_aborted", 3, replace(recovery, stage="fixed", shares=4))
    put("hunt_recovery_aborted", 4, replace(recovery, enabled=False))
    moves = (
        m.HuntingMove(symbol="SNDK", pct=18.3, reason="hold"),
        m.HuntingMove(symbol="MRNA", pct=-14.2),
        m.HuntingMove(symbol="VRT", pct=11, reason="hunting"),
        m.HuntingMove(symbol="ENPH", pct=-9.8, reason="too_small"),
        m.HuntingMove(symbol="TSLA", pct=8.6, reason="hold"),
        m.HuntingMove(symbol="FSLR", pct=7, reason="not_chosen"),
        m.HuntingMove(symbol="COIN", pct=-6.6, reason="waiting"),
    )
    weekly = m.HuntWeeklyReportFacts(enabled=True, week_end=day("2026-12-05"), opened=1,
        closed_results=(-4.1,), open_pct=2.6, open_amount=3242, open_symbols=("GEV", "ETN", "VRT"),
        closed_total=3, beat_count=1, ai_cost=11.87, ai_runs=15,
        moves=(moves[0], moves[1], moves[2], moves[5]))
    put("hunt_weekly_report", 1, weekly)
    six_symbols = ("GEV", "ETN", "VRT", "AMZN", "COST", "LLY")
    put("hunt_weekly_report", 2, replace(weekly, opened=0, closed_results=(), open_pct=1.1,
        open_amount=6480, open_symbols=six_symbols, closed_total=None, beat_count=None, ai_cost=9.40, moves=()))
    put("hunt_weekly_report", 3, replace(weekly, opened=2, closed_results=(), open_pct=0.4,
        open_amount=6480, open_symbols=six_symbols, closed_total=0, beat_count=None, ai_cost=10.12, moves=()))
    put("hunt_weekly_report", 4, replace(weekly, enabled=False))

    status = m.CmdStatusFacts(now=now, total=132412, today=change(412, 0.3),
        hold=snap(value=80089, change=change(301)), crypto=snap(value=19912, change=change(111)),
        hunting=snap(value=32411, cash=32411, enabled=False), launch_date=launch,
        since=change(2766, 2.1), hold_gap=0.6, crypto_gap=4.2)
    put("cmd_status", 1, status)
    put("cmd_status", 2, replace(status, now=at("2026-12-24T12:00"), total=132424,
        today=change(12), market="before_open", market_open=at("2026-12-24T17:30"),
        crypto=snap(value=19924, change=change(12)), since=change(2778, 2.1), crypto_gap=4.3))
    put("cmd_status", 3, replace(status, now=at("2026-12-27T12:00"), total=132390,
        today=change(-22), market="closed", crypto=snap(value=19890, change=change(-22)),
        since=change(2744, 2.1), crypto_gap=4.1))
    put("cmd_status", 4, replace(status, now=at("2026-11-25T20:00"), total=129671,
        today=change(25), hold=snap(value=77830), crypto=snap(value=19430),
        first_day=True, bought_today=25, no_coins=True, hold_gap=None, crypto_gap=None))
    put("cmd_status", 5, replace(status, prices_stale=True))
    put("cmd_status", 6, replace(status, total=120263, today=change(-1320, -1.1),
        hold=snap(value=67940, change=change(-1320)), crypto=snap(value=19912, change=change(0)),
        since=change(-9383, -7.2), hold_gap=None, crypto_gap=None,
        attention=(m.CommandAttention(kind="safety", drop_pct=15.2),)))
    for alias in ("cmd_today", "cmd_performance", "cmd_sleeves"):
        put(alias, 1, status)

    holdings = tuple(m.HoldingRow(symbol=symbol, value=value, pct=pct) for symbol, value, pct in (
        ("SNDK", 3691, 18.3), ("LRCX", 3662, 10.8), ("AMAT", 3420, 7.2),
        ("KLAC", 2756, 6.3), ("TSLA", 3097, 5.7), ("AMD", 3252, 5.4),
        ("ANET", 3272, 4.2), ("GOOGL", 3072, 3.8), ("NVDA", 3112, 3.4),
        ("AVGO", 2979, 2.9), ("STX", 2921, 2.5), ("WDC", 3184, 1.9),
        ("QCOM", 2997, 1.6), ("MSFT", 2988, 1.1), ("BSX", 2995, 0.9),
        ("ISRG", 2968, 0.3), ("ADI", 2987, -0.1), ("TXN", 3047, -0.9),
        ("EW", 3014, -1.1), ("CAT", 2909, -1.3), ("JNJ", 3061, -1.9),
        ("TJX", 2930, -2.4), ("LLY", 2256, -2.7), ("PANW", 2939, -3.9), ("ABNB", 2794, -5.6),
    ))
    positions = m.CmdPositionsFacts(now=now, value=80089, since=change(2302, 3),
        launch_date=launch, holdings=tuple(reversed(holdings)), stock_count=25, stocks_value=76303,
        cash=3786, next_rebalance=day("2027-01-04"))
    put("cmd_positions", 1, positions)
    put("cmd_positions", 2, replace(positions, hunting_enabled=True, hunting_value=3327,
        hunting_holdings=(m.HoldingRow(symbol="GEV", value=1099, pct=1.7),
            m.HoldingRow(symbol="ETN", value=1103, pct=2), m.HoldingRow(symbol="VRT", value=1125, pct=4.2))))
    put("cmd_positions", 3, m.CmdPositionsFacts(now=now, first_purchase=at("2026-12-24T18:00")))
    put("cmd_positions", 4, replace(positions, prices_stale=True))
    coin_holdings = (m.HoldingRow(symbol="SOL/USDT", value=2005, pct=1.6),
                     m.HoldingRow(symbol="AVAX/USDT", value=2004, pct=3.7))
    trends = tuple(m.CoinTrend(symbol=symbol + "/USDT", trend=trend, days=days,
                              held=symbol in {"SOL", "AVAX"}) for symbol, trend, days in (
        ("BTC", "down", 12), ("ETH", "down", 4), ("SOL", "up", 9), ("XRP", "down", 21),
        ("DOGE", "down", 3), ("BNB", "up", 6), ("SUI", "down", 8), ("ADA", "down", 15),
        ("LINK", "up", 15), ("AVAX", "up", 2), ("TRX", "up", 30), ("LTC", "down", 5),
        ("PEPE", "down", 11), ("HBAR", "down", 7), ("DOT", "down", 19), ("BCH", "up", 4),
        ("NEAR", "down", 2), ("AAVE", "down", 9), ("UNI", "down", 13), ("ENA", "down", 6),
    ))
    crypto_reply = m.CmdCryptoFacts(now=now, value=19912, since=change(464, 2.4),
        launch_date=launch, holdings=coin_holdings, cash=15903, gap=4.2, bitcoin_pct=-3.1,
        trends=trends, up_count=6)
    put("cmd_crypto", 1, crypto_reply)
    put("cmd_crypto", 2, replace(crypto_reply, value=19448, since=change(0), holdings=(),
        cash=19448, gap=None, bitcoin_pct=None, trends=(), up_count=7))
    put("cmd_crypto", 3, replace(crypto_reply,
        not_bought=(m.CoinNotBought(symbol="AVAX/USDT", cause_code="no_free_slot"),)))
    put("cmd_crypto", 4, replace(crypto_reply, value=15790, paused="safety", cash=7930,
        holdings=tuple(m.HoldingRow(symbol=s, value=v, pct=p) for s, v, p in (
            ("BNB", 2105, 1.2), ("TRX", 1990, -0.4), ("LINK", 1905, -3.8), ("SOL", 1860, -6.1)))))
    put("cmd_crypto", 5, replace(crypto_reply, value=19801, failed=True,
        holdings=(m.HoldingRow(symbol="AVAX", value=1949, pct=0.8),
                  m.HoldingRow(symbol="SOL", value=1949, pct=-1.2))))

    trades = tuple(m.TradeRow(at=at(date + "T18:00"), group=group, side=side,
                             symbol=symbol, amount=amount, pct=pct)
        for date, group, side, symbol, amount, pct in (
            ("2026-12-10", "Crypto", "Sold", "SOL", 1779, 5.7),
            ("2026-12-10", "Crypto", "Bought", "AVAX", 1933, None),
            ("2026-12-01", "rebalance", "Sold", "AAPL", 2893, -5.1),
            ("2026-12-01", "rebalance", "Sold", "CVX", 2826, -2.2),
            ("2026-12-01", "rebalance", "Sold", "GE", 2744, -1.4),
            ("2026-12-01", "rebalance", "Sold", "MU", 2952, 1.9),
            ("2026-12-01", "rebalance", "Sold", "XOM", 3221, -0.3),
            ("2026-12-01", "rebalance", "Bought", "ABNB", 2960, None),
            ("2026-12-01", "rebalance", "Bought", "BSX", 2968, None),
            ("2026-12-01", "rebalance", "Bought", "EW", 3048, None),
            ("2026-12-01", "rebalance", "Bought", "QCOM", 2950, None),
            ("2026-12-01", "rebalance", "Bought", "TJX", 3002, None),
        ))
    put("cmd_trades", 1, m.CmdTradesFacts(now=now, trades=trades))
    put("cmd_trades", 2, m.CmdTradesFacts(now=now, next_rebalance=day("2027-01-04")))
    health_now = at("2026-12-10T20:00")
    health = m.CmdHealthFacts(now=health_now, last_life=health_now - timedelta(minutes=2),
        crypto=m.HealthJob(state="done", at=at("2026-12-10T03:06"), next_at=at("2026-12-11T03:00")),
        halal=m.HealthJob(state="done", at=at("2026-12-10T18:01")),
        rebalance=m.HealthJob(state="done", at=at("2026-12-01T18:01"), next_at=at("2027-01-04T18:00")),
        alpaca_ok=True, internet_ok=True, records_ok=True)
    put("cmd_health", 1, health)
    problem_now = at("2026-11-29T20:00")
    put("cmd_health", 2, replace(health, now=problem_now, last_life=problem_now-timedelta(minutes=1),
        problems=(m.HealthProblem(kind="stock", severity="alarm", since=at("2026-11-27T18:01"),
                                  cause_code="mismatch", symbol="MU"),),
        crypto=m.HealthJob(state="done", at=at("2026-11-29T03:06"), next_at=at("2026-11-30T03:00")),
        halal=m.HealthJob(state="blocked"), rebalance=m.HealthJob(state="next", next_at=at("2026-12-01T18:00"))))
    paused_now = at("2027-01-06T20:00")
    put("cmd_health", 3, replace(health, now=paused_now, last_life=paused_now-timedelta(minutes=3),
        problems=(m.HealthProblem(kind="memory", amount_gb=2.3), m.HealthProblem(kind="disk", amount_gb=4.2)),
        crypto=m.HealthJob(state="done", at=at("2027-01-06T03:06"), next_at=at("2027-01-07T03:00")),
        halal=m.HealthJob(state="paused"), rebalance=m.HealthJob(state="waiting"),
        paused=True, paused_since=at("2027-01-03T22:10")))
    put("cmd_health", 4, replace(health,
        problems=(m.HealthProblem(kind="crypto", cause_code="prices", tries=6),),
        crypto=m.HealthJob(state="missed", at=at("2026-12-08T03:06"))))

    pause = m.CmdPauseResumeReplyFacts(now=at("2026-12-24T14:30"), action="pause", pause_persistent=True)
    put("cmd_pause_resume_reply", 1, pause)
    put("cmd_pause_resume_reply", 2, replace(pause, action="resume", hold_next=at("2026-12-24T18:00")))
    put("cmd_pause_resume_reply", 3, replace(pause, changed=False, since=at("2026-12-24T14:10")))
    put("cmd_pause_resume_reply", 4, replace(pause, action="resume", hold_job="rebalance", hold_due=True))
    put("cmd_pause_resume_reply", 5, replace(pause, action="resume", changed=False))
    put("cmd_pause_resume_reply", 6, replace(pause, hunting_enabled=True))
    put("cmd_pause_resume_reply", 7, replace(pause, pause_persistent=False, halal_sales_continue=True))
    sleeve_pause = m.CmdPauseSleeveFacts(now=now, strategy="Crypto", holdings=2)
    put("cmd_pause_sleeve", 1, sleeve_pause)
    put("cmd_pause_sleeve", 2, replace(sleeve_pause, strategy="Hold", holdings=25))
    put("cmd_pause_sleeve", 3, replace(sleeve_pause, already_paused=True, since=day("2026-12-07")))
    put("cmd_pause_sleeve", 4, replace(sleeve_pause, strategy=None))
    put("cmd_pause_sleeve", 5, replace(sleeve_pause, strategy="Hunting"))
    put("cmd_pause_sleeve", 6, replace(sleeve_pause, started=False))
    put("cmd_pause_sleeve", 7, replace(sleeve_pause, strategy="cRyPtO", holdings=1))
    resume = m.CmdResumeSleeveFacts(now=now, strategy="Crypto", value=19448, limit_pct=20)
    put("cmd_resume_sleeve", 1, resume)
    put("cmd_resume_sleeve", 2, replace(resume, now=at("2027-02-24T20:00"), strategy="Hold",
        value=67940, limit_pct=15, next_at=at("2027-03-01T18:00")))
    put("cmd_resume_sleeve", 3, replace(resume, was_paused=False))
    put("cmd_resume_sleeve", 4, replace(resume, missing_symbol="AVAX"))
    put("cmd_resume_sleeve", 5, replace(resume, strategy=None))
    put("cmd_resume_sleeve", 6, replace(resume, strategy="cRyPtO"))
    put("cmd_help", 1, m.CmdHelpFacts())
    put("cmd_help", 2, m.CmdHelpFacts(hunting_enabled=True))
    put("start_welcome", 1, m.StartWelcomeFacts())
    put("unknown_command", 1, m.UnknownCommandFacts(command="/balance"))
    put("unknown_command", 2, m.UnknownCommandFacts(command="/stock"))
    put("unknown_command", 3, m.UnknownCommandFacts(command="/balance", authorized=False))
    out["cmd_signals:1"] = m.cmd_signals()
    facts_by_id["cmd_signals:1"] = None
    hunting_reply = m.CmdThesesFacts(enabled=True, value=32496, cash=32411,
        ideas=(m.HuntingIdea(idea_id=7, title="AI power demand lifts grid makers", result=change(85, 2.6), days=3),
               m.HuntingIdea(idea_id=9, title="Rate-cut rally in small biotech", waiting=True)),
        open_result=change(85), runs=3, failed_runs=1, spent=1.74, budget=5,
        rejections=(m.HuntingRejection(symbol="BABA", cause_code="not_listed"),))
    put("cmd_theses", 1, replace(hunting_reply, enabled=False))
    put("cmd_theses", 2, hunting_reply)
    put("cmd_theses", 3, replace(hunting_reply, value=32411, ideas=(), open_result=None,
        runs=1, failed_runs=0, spent=0.81, next_run=at("2026-12-24T21:00"), rejections=()))
    put("cmd_theses", 4, replace(hunting_reply, market_closed=True, moves=moves, rejections=()))
    put("cmd_judge", 1, hunting_reply)
    idea = m.CmdThesisFacts(now=at("2026-12-04T20:00"), enabled=True, idea_id=7,
        title=title, story="Big tech keeps raising data-centre spending; power grids report record waiting lists.",
        wrong_if="Two big tech firms cut their 2027 spending", symbols=("GEV", "ETN", "VRT"),
        amount=3242, result=change(85, 2.6), days=3, end_date=day("2027-01-29"), days_left=56,
        history=(m.IdeaHistoryEvent(at=at("2026-12-01T18:20"), kind="bought", symbol="GEV", shares=4, amount=1081),
                 m.IdeaHistoryEvent(at=at("2026-12-01T18:20"), kind="bought", symbol="ETN", shares=3, amount=1081),
                 m.IdeaHistoryEvent(at=at("2026-12-01T18:21"), kind="bought", symbol="VRT", shares=9, amount=1080)))
    put("cmd_thesis", 1, idea)
    put("cmd_thesis", 2, replace(idea, idea_id=9, state="waiting", title="Rate-cut rally in small-cap biotech",
        trigger="A 0.5% US rate cut", symbols=("VRTX", "REGN"), end_date=day("2027-01-15")))
    put("cmd_thesis", 3, replace(idea, idea_id=3, state="closed", days=12, result=change(-133, -4.1),
        title="Weight-loss drug price cuts hit margins", close_reason="proven_wrong", symbols=("LLY", "AMGN"),
        amount=3241, proceeds=3108, history=()))
    put("cmd_thesis", 4, replace(idea, idea_id=12, found=False))
    put("cmd_thesis", 5, replace(idea, enabled=False, cash=32411))
    put("cmd_unauthorized_and_errors", 1, m.CmdUnauthorizedAndErrorsFacts(cause_code="alpaca"))
    put("cmd_unauthorized_and_errors", 2, m.CmdUnauthorizedAndErrorsFacts(cause_code="raw_internal_error"))
    put("cmd_unauthorized_and_errors", 3, m.CmdUnauthorizedAndErrorsFacts(authorized=False))
    assert out.keys() == EXPECTED.keys()
    return out, daily, facts_by_id


FORMATTER_CASES = [
    ("money", (1.74,), {}, "$1.74"),
    ("money", (9.99,), {}, "$9.99"),
    ("money", (10,), {}, "$10"),
    ("money", (71907,), {}, "$71,907"),
    ("money", (0,), {}, ""),
    ("money", (0.001,), {}, ""),
    ("money", (12.34,), {"ai_cost": True}, "$12.34"),
    ("change", (412, 0.3), {}, "+$412 (+0.3%)"),
    ("change", (-45,), {}, "-$45"),
    ("change", (2.24,), {}, "+$2.24"),
    ("change", (0, 0), {}, "no change"),
    ("change", (-0.001, -0.001), {}, "no change"),
    ("change", (15, 0.01), {}, "+$15"),
    ("change_words", (412, 0.3), {}, "up $412 (+0.3%)"),
    ("change_words", (-186,), {}, "down $186"),
    ("change_words", (0,), {}, "no change"),
    ("percent", (15.2,), {}, "15.2%"),
    ("percent", (0.3,), {"signed": True}, "+0.3%"),
    ("percent", (-1.3,), {"signed": True}, "-1.3%"),
    ("percent_bracket", (0.049,), {}, ""),
    ("percent_bracket", (-0.049,), {}, ""),
    ("percent_bracket", (None,), {}, ""),
    ("percent_bracket", (0.05,), {}, " (+0.1%)"),
    ("comparison", (0.5, "the halal market"), {}, "0.5% ahead of the halal market"),
    ("comparison", (-1.2, "the top-20 coins"), {}, "1.2% behind the top-20 coins"),
    ("comparison", (0.049, "the halal market"), {}, "level with the halal market"),
    ("comparison", (-0.049, "the halal market"), {}, "level with the halal market"),
    ("comparison", (0.5, "A < B & C > D"), {}, "0.5% ahead of A &lt; B &amp; C &gt; D"),
    ("shares", (7,), {}, "7 shares"),
    ("shares", (1,), {}, "1 share"),
    ("shares", (16.88,), {}, "16.88 shares"),
    ("count", (1, "stock"), {}, "1 stock"),
    ("count", (25, "stock"), {}, "25 stocks"),
    ("count", (2, "coin"), {}, "2 coins"),
    ("format_date", (day("2026-12-01"),), {"now": at("2026-11-26T08:00")}, "Tue 1 Dec"),
    ("format_date", (day("2027-01-29"),), {"now": at("2026-11-26T08:00")}, "Fri 29 Jan 2027"),
    ("format_date", (datetime(2026, 12, 1, 22, tzinfo=UTC),),
     {"now": at("2026-11-26T08:00")}, "Wed 2 Dec"),
    ("relative_date", (day("2026-11-26"),), {"now": at("2026-11-26T08:00")}, "today"),
    ("relative_date", (day("2026-11-26"),), {"now": at("2026-11-26T08:00"), "night": True}, "tonight"),
    ("relative_date", (day("2026-11-27"),), {"now": at("2026-11-26T08:00")}, "tomorrow"),
    ("relative_date", (day("2026-11-25"),), {"now": at("2026-11-26T08:00")}, "yesterday"),
    ("relative_date", (day("2026-12-01"),), {"now": at("2026-11-26T08:00")}, "Tue 1 Dec"),
    ("format_time", (at("2026-12-01T00:00"),), {}, "midnight"),
    ("format_time", (at("2026-12-01T12:00"),), {}, "noon"),
    ("format_time", (at("2026-12-01T18:00"),), {}, "6 pm"),
    ("format_time", (at("2026-12-01T18:15"),), {}, "6:15 pm"),
    ("format_time", (at("2026-12-01T03:06"),), {}, "3:06 am"),
    ("format_time", (at("2026-12-01T18:00"),), {"scheduled": True}, "about 6 pm"),
    ("ny_time", (day("2026-12-01"), 9, 30), {"scheduled": False}, "5:30 pm"),
    ("ny_time", (day("2026-07-01"), 9, 30), {"scheduled": False}, "4:30 pm"),
    ("ny_time", (day("2026-12-01"),), {}, "about 6 pm"),
    ("ny_time", (day("2026-07-01"),), {}, "about 5 pm"),
    ("ny_time", (day("2026-12-01"), 10, 15), {"scheduled": False}, "6:15 pm"),
    ("ny_time", (day("2026-07-01"), 10, 15), {"scheduled": False}, "5:15 pm"),
    ("ny_time", (day("2026-12-01"), 13), {"scheduled": False}, "9 pm"),
    ("ny_time", (day("2026-07-01"), 13), {"scheduled": False}, "8 pm"),
    ("ny_time", (day("2026-12-01"), 15, 15), {"scheduled": False}, "11:15 pm"),
    ("ny_time", (day("2026-07-01"), 15, 15), {"scheduled": False}, "10:15 pm"),
    ("ny_time", (day("2026-12-01"), 16), {"scheduled": False}, "midnight"),
    ("ny_time", (day("2026-07-01"), 16), {"scheduled": False}, "11 pm"),
    ("ny_time", (day("2026-12-01"), 16, 10), {"scheduled": False}, "12:10 am"),
    ("ny_time", (day("2026-07-01"), 16, 10), {"scheduled": False}, "11:10 pm"),
    ("ny_schedule", (day("2026-12-01"), 16), {}, at("2026-12-02T00:00")),
    ("crypto_schedule", (day("2026-12-01"),), {}, at("2026-12-01T03:05")),
    ("duration", (timedelta(minutes=12),), {}, "12 min"),
    ("duration", (timedelta(hours=3, minutes=10),), {}, "3 h 10 min"),
    ("duration", (timedelta(days=1, hours=4),), {}, "1 day 4 hours"),
    ("duration", (timedelta(days=12),), {}, "12 days"),
    ("duration", (timedelta(days=2, hours=4),), {"compact_days": True}, "2 days 4 h"),
    ("join_list", (("A", "B", "C", "D", "E"),), {}, "A, B, C, D, E"),
    ("join_list", (("A", "B", "C", "D", "E", "F", "G"),), {}, "A, B, C and 4 more"),
    ("join_list", (("A", "B", "A"),), {"conjunction": True}, "A and B"),
    ("join_list", (("SOL/USDT", "BTC/USDT"),), {"coin": True}, "SOL, BTC"),
    ("join_list", (("A<", "B>", "C&"),), {}, "A&lt;, B&gt;, C&amp;"),
    ("cut", ("abcdef", 4), {}, "abc…"),
    ("cut", ("abcd", 4), {}, "abcd"),
    ("escape", ("A < B & C > D",), {}, "A &lt; B &amp; C &gt; D"),
]


@pytest.mark.parametrize("name,args,kwargs,expected", FORMATTER_CASES)
def test_formatters(name, args, kwargs, expected):
    assert getattr(m, name)(*args, **kwargs) == expected


@pytest.mark.parametrize(("seconds", "expected"), [
    (0, "under a minute"),
    (59, "under a minute"),
    (60, "1 min"),
])
def test_restart_short_downtime_keeps_complete_first_line(seconds, expected):
    message = m.bot_restarted(m.BotRestartedFacts(
        now=at("2026-11-27T18:00"), downtime=timedelta(seconds=seconds),
    ))
    assert message.html == f"✅ <b>Bot restarted · was off for {expected}, missed nothing</b>"
    first_line = unescape(re.sub(r"<[^>]+>", "", message.html.splitlines()[0]))
    assert len(first_line) <= 60


@pytest.mark.parametrize(("producer", "facts_type"), [
    (m.hold_rebalance_failed, m.HoldRebalanceFailedFacts),
    (m.hold_offlist_check_failed, m.HoldOfflistCheckFailedFacts),
])
def test_hold_failure_names_early_market_close(producer, facts_type):
    message = producer(facts_type(now=at("2026-11-27T18:00"), cause_code="halal_list"))
    assert "US market closes at 9 pm." in message.html


@pytest.mark.parametrize("name,args,kwargs", [
    ("format_time", (datetime(2026, 12, 1, 18),), {}),
    ("format_date", (datetime(2026, 12, 1),), {"now": at("2026-12-01T08:00")}),
    ("format_date", (day("2026-12-01"),), {"now": datetime(2026, 12, 1)}),
    ("relative_date", (datetime(2026, 12, 1),), {"now": at("2026-12-01T08:00")}),
])
def test_date_formatters_reject_naive_datetimes(name, args, kwargs):
    with pytest.raises(ValueError, match="time zone"):
        getattr(m, name)(*args, **kwargs)


CAUSE_CASES = [
    ("hold", "MU: ledger 12, broker 11", "mismatch"),
    ("hold", "Unexpected broker position: X", "foreign_holding"),
    ("hold", "Ledger refused real fill NVDA: insufficient cash", "refused"),
    ("hold", "Halal list unavailable; no orders", "halal_list"),
    ("hold", "Missing or invalid price for X", "price"),
    ("hold", "'ORCL'", "price"),
    ("hold", "'BRK.B'", "price"),
    # Quotation marks alone do not make arbitrary error text a stock symbol.
    ("hold", "'unexpected failure []'", "unknown"),
    ("hold", "Alpaca daily bars unavailable", "prices"),
    ("hold", "Alpaca latest trades unavailable", "prices"),
    ("hold", "broker call timed out", "alpaca"),
    ("hold", "broker call failed", "alpaca"),
    ("hold", "Other open account orders prevent safe hold execution", "other_orders"),
    ("hold", "Unfilled buy remainder; KLAC", "partial"),
    ("hold", "Unfilled sell remainder; KLAC", "partial"),
    ("hold", "Unfilled exit remainder; KLAC", "partial"),
    ("hold", "unfilled", "partial"),
    ("hold", "Order rejected: purchase", "rejected"),
    ("hold", "Order disappeared", "order_unclear"),
    ("hold", "Cancellation unconfirmed", "order_unclear"),
    ("hold", "Broker order identity mismatch", "order_unclear"),
    ("hold", "Invalid cumulative quantity", "order_unclear"),
    ("hold", "Previous hold orders cancelled and fills recovered; retry next cycle", "tidied"),
    ("hold", "Market is closed", "closed"),
    ("hold", "Market closed before order placement", "closed"),
    ("hold", "Order placement paused", "off"),
    ("hold", "Hold sleeve is disabled", "off"),
    ("hold", "Sleeve ledger is not initialised", "off"),
    ("hold", "Hold sleeve is paused; no sells planned", "paused"),
    ("crypto", "Crypto market-value list unavailable: no response", "ranking"),
    ("crypto", "Spot universe unavailable", "coin_list"),
    ("crypto", "Crypto universe unavailable; no trades", "coin_list"),
    ("crypto", "24-hour universe ticker failed", "coin_list"),
    ("crypto", "Monthly universe incomplete: SOL", "month_list"),
    ("crypto", "Crypto prices unavailable; no trades", "prices"),
    ("crypto", "Latest prices unavailable", "prices"),
    ("crypto", "Crypto klines unavailable; no trades", "history"),
    ("crypto", "network connection timed out", "network"),
    ("crypto", "Crypto engine stopped", "off"),
    ("crypto", "Crypto daily run cancelled", "off"),
    ("crypto", "Crypto swing sleeve disabled", "off"),
    ("crypto", "Sleeve ledger is not initialised", "off"),
    ("crypto_skip", "paused", "paused"),
    ("crypto_skip", "no free slot", "no_free_slot"),
    ("crypto_skip", "Insufficient cash", "cash"),
    ("crypto_skip", "Missing price data", "data"),
    ("crypto_skip", "Insufficient signal history for SOL", "history"),
    ("hunting", "Account reconciliation mismatch: MU", "mismatch"),
    ("hunting", "Hunt ownership mismatch: MU", "ownership"),
    ("hunting", "Stock list unavailable; no new ideas", "stock_list"),
    ("hunting", "Held-symbol prices unavailable for MU", "prices"),
    ("hunting", "Missing exit prices: MU", "prices"),
    ("hunting", "Unfilled thesis exit; MU", "partial"),
    ("hunting", "Terminal partial close retains thesis shares", "partial"),
    ("hunting", "Order disappeared: 1", "order_unclear"),
    ("hunting", "Cancellation unconfirmed", "order_unclear"),
    ("hunting", "Broker order identity mismatch", "order_unclear"),
    ("hunting", "Invalid cumulative quantity", "order_unclear"),
    ("hunting", "spend_cap", "spend_cap"),
    ("hunting", "api_error", "api_error"),
    ("hunting", "bad_output", "ai_error"),
    ("hunting", "no_credentials", "ai_error"),
    ("hunting", "refusal", "ai_error"),
    ("hunting", "proven_wrong", "proven_wrong"),
    ("hunting", "deadline", "deadline"),
    ("hunting", "time_limit", "time_limit"),
    ("hunting", "close_other", "close_other"),
    ("hunting", "expected_gain_reached", "expected_gain_reached"),
    ("hunting", "not on the stock list", "not_listed"),
    ("hunting", "deadline exceeds maximum holding window", "deadline_late"),
    ("hunting", "deadline must be after today", "deadline_passed"),
    ("hunting", "could not be sized", "too_small"),
    ("hunting", "entry remainder could not be sized", "too_small"),
    ("hunting", "duplicate live thesis", "duplicate"),
    ("hunting", "cap: 2 per run", "cap_run"),
    ("hunting", "cap: 4 per day", "cap_day"),
    ("health", "broker", "broker"),
    ("health", "internet", "internet"),
    ("health", "database", "database"),
    ("health", "disk_space", "disk_space"),
    ("health", "memory", "memory"),
]


@pytest.mark.parametrize("domain,raw,code", CAUSE_CASES)
def test_every_known_legacy_cause_maps_to_its_code(domain, raw, code):
    assert m.legacy_cause_code(raw, domain=domain) == code


@pytest.mark.parametrize("domain,raw", [
    *[(domain, "UnexpectedTypeError secret_field <payload> None [] {}")
      for domain in ("hold", "crypto", "crypto_skip", "hunting", "health")],
    ("hold", "'unexpected failure []'"),
])
def test_unknown_cause_never_exposes_program_text(domain, raw):
    assert m.legacy_cause_code(raw, domain=domain) == "unknown"
    assert m.legacy_cause_phrase(raw, domain=domain) == "an unexpected error"


@pytest.mark.parametrize("domain,code,kwargs,expected", [
    ("hold", "foreign_holding", {"symbol_name": "X"}, "Alpaca holds something that isn't mine (X)"),
    ("hold", "price", {"symbol_name": "ORCL"}, "no price for ORCL yet"),
    ("hold", "price", {"symbol_name": "A<>&"}, "no price for A&lt;&gt;&amp; yet"),
    ("hold", "tidied", {}, ""),
    ("hold", "closed", {}, ""),
    ("hold", "off", {}, ""),
    ("crypto", "month_list", {}, "this month's coin list isn't complete yet"),
    ("crypto", "network", {}, "the coin data service isn't answering"),
    ("crypto_skip", "history", {}, "less than a year of prices"),
    ("hunting", "ai_error", {}, "the AI's answer was unusable"),
    ("hunting", "rejection", {}, "the AI's proposal was incomplete"),
    ("hunting", "cap_run", {"limit": 2}, "the limit of 2 per run"),
    ("hunting", "cap_day", {"limit": 4}, "the limit of 4 per day"),
    ("health", "disk_space", {"free_gb": 4.2}, "almost full: 4.2 GB left"),
])
def test_cause_phrases(domain, code, kwargs, expected):
    assert m.cause_phrase(code, domain=domain, **kwargs) == expected


@pytest.fixture(scope="module")
def rendered_examples():
    return _rendered_examples()


def _key_for_example(example_id, facts, message):
    if message.kind in {"fragment", "reply"}:
        return None
    name = example_id.split(":", 1)[0]
    if name in {"daily_summary", "needs_you_reminder"}:
        prefix = "daily" if name == "daily_summary" else "remind"
        return f"{prefix}:{facts.now.astimezone(RIYADH).date().isoformat()}"
    if name == "monthly_report":
        return f"month:{facts.month:%Y-%m}"
    if name in {"hold_rebalance_report", "hold_rebalance_paused_noop"}:
        return f"hold:rebalance:{facts.month:%Y-%m}"
    if name == "global_pause_skipped_rebalance":
        return f"hold:rebalance_waiting:{facts.month:%Y-%m}"
    if name == "close_not_recorded":
        return f"close:{facts.strategy.lower()}"
    if name == "hold_rebalance_failed":
        return f"problem:hold:{facts.cause_code}"
    if name == "hold_offlist_check_failed":
        return "problem:stocks:mismatch" if facts.cause_code == "mismatch" else f"problem:hold:{facts.cause_code}"
    if name == "ledger_refused_fill":
        return f"problem:{facts.strategy.lower()}:refused"
    if name == "sleeve_auto_paused":
        return f"problem:{facts.strategy.lower()}:safety_pause"
    if name == "safety_early_warning":
        return f"warn:{facts.strategy.lower()}:{facts.rule}"
    if name == "halal_list_stale":
        return "fixed:problem:halal:stale" if facts.updated_at else "problem:halal:stale"
    if name == "crypto_daily_run":
        return f"crypto:trades:{facts.now.astimezone(UTC).date().isoformat()}"
    if name == "crypto_daily_run_failed":
        return "problem:crypto:run"
    if name == "crypto_monthly_coin_list":
        return f"crypto:coinlist:{facts.month:%Y-%m}"
    if name == "launch_announcement":
        return "launch"
    if name == "bot_restarted":
        return f"bot:start:{facts.now.astimezone(UTC).isoformat()}"
    if name == "bot_stuck":
        return "fixed:problem:bot:stuck" if facts.recovered else "problem:bot:stuck"
    if name == "health_check_alert":
        return ("fixed:" if facts.recovered else "") + f"problem:health:{facts.check}"
    if name == "global_pause_resume_push":
        return f"pause:dashboard:{facts.now.astimezone(UTC).isoformat()}"
    if name == "pause_cleared_by_restart":
        return "problem:pause:lost"
    if name == "problem_fixed":
        return f"fixed:{facts.problem_key}"
    if name == "hold_offlist_exit":
        symbols = "+".join(sorted(sale.symbol for sale in facts.sales))
        ny_date = facts.now.astimezone(ZoneInfo("America/New_York")).date()
        return f"hold:halal_sale:{symbols}:{ny_date.isoformat()}"
    if name == "hunt_cycle_report":
        if facts.event == "blocked":
            return f"problem:hunt:{facts.cause_code}"
        if facts.event == "target_sale":
            ny_date = facts.now.astimezone(ZoneInfo("America/New_York")).date()
            return f"hunt:idea:{facts.idea_id}:target_sale:{facts.sale.symbol}:{ny_date.isoformat()}"
        return f"hunt:idea:{facts.idea_id}:{facts.event}"
    if name == "hunt_cap_warning":
        return "warn:hunt:limits"
    if name == "hunt_recovery_aborted":
        return ("fixed:" if facts.stage == "fixed" else "") + "problem:hunt:order"
    if name == "hunt_weekly_report":
        return f"hunt:week:{facts.week_end.isoformat()}"
    raise AssertionError(f"Missing send-once key assertion for {example_id}")


@pytest.mark.parametrize("example_id", tuple(EXPECTED))
def test_catalogue_literal_examples(example_id, rendered_examples):
    rendered, _, facts = rendered_examples
    message = rendered[example_id]
    assert message.html == EXPECTED[example_id]
    name = example_id.split(":", 1)[0]
    if name.startswith("cmd_") or name in {"start_welcome", "unknown_command"}:
        assert message.kind == ("reply" if message.html else "fragment")
    if message.kind == "fragment":
        assert message.silent is True
        assert message.key is None
    elif message.kind == "reply":
        assert message.silent is False
        assert message.key is None
    else:
        silent = not message.html.startswith("🚨")
        if name in {"daily_summary", "monthly_report"}:
            silent = True
        if example_id in {"launch_announcement:1", "hold_offlist_exit:1", "hold_offlist_exit:2", "hold_offlist_exit:3"}:
            silent = False
        assert message.silent is silent
        assert message.key == _key_for_example(example_id, facts[example_id], message)
    # These catalogue examples describe text in another message, while this
    # event itself must remain silent; exercise both sides of that contract.
    if example_id in {"crypto_daily_run:8", "crypto_daily_run:9"}:
        assert m.crypto_daily_run(m.CryptoDailyRunFacts(
            now=at("2026-12-24T03:10"), value=19912, coins_held=4)).html == ""
    if example_id == "crypto_daily_run_failed:3":
        assert m.crypto_daily_run_failed(m.CryptoDailyRunFailedFacts(
            nights=1, recovered=True, value=19912)).html == ""
    if example_id == "problem_fixed:4":
        assert m.problem_fixed(m.ProblemFixedFacts(
            problem_key="problem:hold:halal_list", kind="halal", receipt_follows=True)).html == ""


class _MarkupGuard(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []

    def handle_starttag(self, tag, attrs):
        assert tag in {"b", "pre", "blockquote"}
        assert not self.stack, "Telegram tags must not be nested"
        assert attrs == ([("expandable", None)] if tag == "blockquote" else [])
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack == [tag], "Tags must be balanced"
        self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        raise AssertionError("Self-closing tags are not allowed")

    def handle_comment(self, data):
        raise AssertionError("HTML comments are not allowed")

    def handle_data(self, data):
        assert not (self.stack and re.search(r"/\w+", data)), "Commands must be outside tags"


EXTRA_STRUCTURE_IDS = (
    "escape:stock_split", "escape:offlist", "escape:refused", "escape:crypto",
    "escape:guard", "escape:rebalance", "limits:daily", "limits:monthly", "missing:values", "missing:sale",
    "escape:hunt", "escape:stocks", "escape:coin_list", "escape:idea", "escape:unknown",
    "limits:ai_push", "limits:ai_detail", "limits:ai_list", "limits:table", "limits:trades",
    "missing:holdings", "missing:crypto", "singular:idea_history",
)


def _structure_cases(rendered, daily):
    hostile = "X<>&"
    now = at("2026-12-24T08:00")
    cases = dict(rendered)
    cases["escape:stock_split"] = m.stock_split(m.StockSplitFacts(
        symbol=hostile, old_shares=1, new_shares=10, ratio_new=10, ratio_old=1))
    cases["escape:offlist"] = m.hold_offlist_check_failed(m.HoldOfflistCheckFailedFacts(
        now=now, cause_code="price", symbol=hostile))
    cases["escape:refused"] = m.ledger_refused_fill(m.LedgerRefusedFillFacts(
        strategy="Hold", side="buy", symbol=hostile, shares=1, amount=10))
    cases["escape:crypto"] = m.crypto_daily_run(m.CryptoDailyRunFacts(
        now=now, value=100, coins_held=1, purchases=(m.Purchase(symbol=hostile + "/USDT", amount=10),)))
    cases["escape:guard"] = m.crypto_universe_guard_warning(m.CryptoUniverseGuardWarningFacts(
        coin=hostile, month=day("2026-12-01")))
    cases["escape:rebalance"] = m.hold_rebalance_report(m.HoldRebalanceReportFacts(
        now=now, month=day("2026-12-01"), next_date=day("2027-01-04"), hold_value=100,
        cash=10, top_up=(hostile,), halal_sold=("TSLA",), sold=(
            m.Sale(symbol="AAPL", proceeds=100, result=m.Change(5)),
            m.Sale(symbol="TSLA", proceeds=200, result=m.Change(10)),
        )))
    extras = (
        m.SummaryExtra(rendered["hold_offlist_check_failed:7"], 1),
        m.SummaryExtra(rendered["paused_reminder:1"], 2),
        m.SummaryExtra(rendered["rebalance_heads_up:2"], 4),
        m.SummaryExtra(rendered["crypto_coin_data_missing:1"], 5),
    )
    cases["limits:daily"] = m.daily_summary(replace(daily, now=at("2026-12-26T08:00"),
        week=rendered["weekly_summary:1"], extras=extras))
    cases["limits:monthly"] = m.monthly_report(m.MonthlyReportFacts(
        now=at("2027-05-01T08:00"), month=day("2027-04-01"), total=100,
        change=m.Change(1, 1), hold=m.MonthlyStrategy(change=m.Change(1, 1)),
        crypto=m.MonthlyStrategy(change=m.Change(0)), hunting=m.MonthlyStrategy(enabled=False, cash=10),
        launch_date=day("2027-04-25"), yesterday=m.Change(1, 1),
        rebalance_date=day("2027-05-03"), market_closed_today=True,
        week=rendered["weekly_summary:1"], extras=extras))
    cases["missing:values"] = m.daily_summary(replace(daily, total=None, day_change=None,
        hold=m.StrategySnapshot(value=None, change=m.Change(5)),
        crypto=m.StrategySnapshot(value=None), hunting=m.StrategySnapshot(value=None, enabled=False, cash=0),
        since_change=m.Change(None), launch_date=None))
    cases["missing:sale"] = m.hold_rebalance_report(m.HoldRebalanceReportFacts(
        now=now, month=day("2026-12-01"), next_date=None, hold_value=None, cash=0,
        sold=(m.Sale(symbol="AAPL", proceeds=0, result=m.Change(None)),)))
    hunt = m.HuntCycleReportFacts(now=now, enabled=True, idea_id=7,
        title=hostile, amount=100, symbols=(hostile,), wrong_if=hostile,
        end_date=day("2027-01-29"))
    cases["escape:hunt"] = m.hunt_cycle_report(hunt)
    cases["escape:stocks"] = m.cmd_positions(m.CmdPositionsFacts(now=now, value=100,
        holdings=(m.HoldingRow(symbol=hostile, value=100, pct=1),)))
    cases["escape:coin_list"] = m.cmd_crypto(m.CmdCryptoFacts(now=now, value=100,
        trends=(m.CoinTrend(symbol=hostile + "/USDT", trend="up"),)))
    idea = m.CmdThesisFacts(now=now, enabled=True, idea_id=7, title=hostile,
        story=hostile, wrong_if=hostile, symbols=(hostile,), amount=100,
        result=m.Change(1, 1), days=1, end_date=day("2027-01-29"), days_left=1)
    cases["escape:idea"] = m.cmd_thesis(idea)
    cases["escape:unknown"] = m.unknown_command(m.UnknownCommandFacts(command="/" + hostile))
    cases["limits:ai_push"] = m.hunt_cycle_report(replace(hunt,
        title="T" * 70, wrong_if="W" * 100))
    cases["limits:ai_detail"] = m.cmd_thesis(replace(idea,
        title="T" * 70, story="S" * 210, wrong_if="W" * 130))
    cases["limits:ai_list"] = m.cmd_theses(m.CmdThesesFacts(enabled=True, value=100,
        ideas=(m.HuntingIdea(idea_id=7, title="T" * 50, waiting=True),)))
    cases["limits:table"] = m.cmd_positions(m.CmdPositionsFacts(now=now, value=1000000000,
        holdings=(m.HoldingRow(symbol="VERYLONGSYMBOL", value=123456789, pct=123.4),)))
    cases["limits:trades"] = m.cmd_trades(m.CmdTradesFacts(now=now,
        trades=tuple(m.TradeRow(at=now-timedelta(minutes=i), group="Crypto", side="Bought",
            symbol=f"COIN{i}/USDT", amount=100) for i in range(41)) + (
            m.TradeRow(at=now-timedelta(days=31), group="Crypto", side="Bought", symbol="OLD", amount=100),)))
    cases["missing:holdings"] = m.cmd_positions(m.CmdPositionsFacts(now=now, value=None,
        holdings=(m.HoldingRow(symbol="NVDA", value=None, pct=None),), cash=0))
    cases["missing:crypto"] = m.cmd_crypto(m.CmdCryptoFacts(now=now, value=None,
        holdings=(m.HoldingRow(symbol="SOL/USDT", value=None, pct=None),),
        trends=(m.CoinTrend(symbol="DOT/USDT", trend="no_data"),
                m.CoinTrend(symbol="BTC/USDT", trend="down"),
                m.CoinTrend(symbol="ETH/USDT", trend="up", days=1))))
    cases["singular:idea_history"] = m.cmd_thesis(replace(idea, history=(
        m.IdeaHistoryEvent(at=now, kind="bought", symbol="NVDA", shares=1, amount=100),)))
    return cases


@pytest.mark.parametrize("example_id", tuple(EXPECTED) + EXTRA_STRUCTURE_IDS)
def test_every_rendered_message_has_safe_structure(example_id, rendered_examples):
    rendered, daily, _ = rendered_examples
    message = _structure_cases(rendered, daily)[example_id]
    original_html = message.html
    if example_id.startswith("escape:"):
        assert "X&lt;&gt;&amp;" in original_html
        assert "X<>&" not in original_html
    if message.kind == "fragment" and example_id.startswith("hunt_cap_warning:"):
        # Held-back notes belong to /hunting, not to the daily summary.
        facts = rendered_examples[2][example_id]
        message = m.cmd_theses(m.CmdThesesFacts(enabled=True, value=32411, limits=facts.limits))
    elif message.kind == "fragment":
        # A catalogue fragment is not a push. Exercise it through the actual
        # summary composer instead of attaching a fake mark in the test.
        message = m.daily_summary(replace(daily, extras=(m.SummaryExtra(message, 1),)))
    markup = _MarkupGuard()
    markup.feed(message.html)
    markup.close()
    assert not markup.stack
    assert len(message.html) < 4096
    lines = message.html.splitlines()
    is_help = example_id.split(":", 1)[0] in {"cmd_help", "start_welcome"}
    assert lines and (is_help or all(line.strip() for line in lines))
    marks = ("✅", "⚠️", "🚨", "⏸️")
    pure_list = message.kind == "reply" and lines[0].startswith("<b>")
    assert pure_list or any(lines[0].startswith(mark + " <b>") for mark in marks)
    if not is_help:
        assert sum(message.html.count(mark) for mark in marks) == (0 if pure_list else 1)
    visible_title = unescape(re.search(r"<b>(.*?)</b>", lines[0])[1])
    assert len(visible_title) <= 60
    if message.kind == "reply":
        before_details = re.split(r"<pre>|<blockquote expandable>", message.html)[0]
        assert len(before_details.splitlines()) <= 14  # "About 12", including help's legend.
        tables = re.findall(r"<pre>(.*?)</pre>", message.html, re.DOTALL)
        blocks = re.findall(r"<blockquote expandable>(.*?)</blockquote>", message.html, re.DOTALL)
        # The catalogue explicitly permits Hunting's second stocks table,
        # grouped trade tables, and Crypto's table plus a secondary coin list.
        if not example_id.startswith(("cmd_positions:", "cmd_trades:", "limits:trades")):
            assert len(tables) <= 1
        assert len(blocks) <= 1
        if not example_id.startswith(("cmd_crypto:", "escape:coin_list", "missing:crypto")):
            assert not (tables and blocks)
        for table in tables:
            for row in unescape(table).splitlines():
                assert len(row) <= 30
                # Side and symbol together form trades' first logical column.
                label = re.sub(r"^(Sold|Bought)\s+", "", row)
                assert len(re.findall(r"\$[\d,.]+|[+-]?\d+\.\d+%", label)) <= 2
    else:
        assert len(lines) <= 8
    assert all("<b>" not in line for line in lines[1:])
    text = unescape(re.sub(r"<[^>]+>", "", message.html))
    assert not re.search(r"\b(sleeve|ledger|universe|flip|drawdown|benchmark|thesis|judge|broker|unavailable)\b", text, re.IGNORECASE)
    assert not re.search(r"\b(UTC|ET|None|N/A)\b|\[\]|\{\}", text)
    assert not re.search(r"\b[A-Z][A-Z0-9]*/[A-Z][A-Z0-9]*\b", text)
    assert not re.search(r"(?<!/)\b[a-z]+_[a-z]+\b", text)
    assert not re.search(r"\$0(?:\.00)?(?![\d.])|\b0\.00\b", text)
    assert "vs what they cost" not in text or "missing:" not in example_id
    if example_id == "escape:rebalance":
        assert len(re.findall(r"\bAAPL\b", text)) == 1
        assert len(re.findall(r"\bTSLA\b", text)) == 1
        assert "for $300" in text
    if example_id == "missing:values":
        assert "Hold · +$5.00" in text
    if example_id == "limits:daily":
        assert "Needs you (day 2)" in text
        assert "more: /health" in text
    if example_id == "limits:ai_push":
        assert "T" * 59 + "…" in text
        assert "Sells if: w" + "W" * 88 + "…" in text
    if example_id == "limits:ai_detail":
        assert "T" * 70 in text  # The detail reply retains the full title.
        assert "Why: s" + "S" * 198 + "…" in text
        assert "Sells if: w" + "W" * 118 + "…" in text
    if example_id == "limits:ai_list":
        assert "T" * 39 + "…" in text
        assert "waiting for its trigger · /idea_7" in text
    if example_id == "limits:table":
        assert "VERYLO" in text
        assert "VERYLONGSYMBOL" not in re.search(r"<pre>(.*?)</pre>", message.html, re.DOTALL)[1]
    if example_id == "limits:trades":
        rows = [row for table in tables for row in table.splitlines()]
        assert len(rows) == 40
        assert "Older trades are on the dashboard." in text
        assert "OLD" not in text
    if example_id == "missing:crypto":
        assert "DOT · no data" in text
        assert "BTC · down" in text
        assert "ETH · up for 1 day" in text
    if example_id == "singular:idea_history":
        assert "after 1 day" in text
        assert "(1 day left)" in text
        assert "bought 1 NVDA for $100" in text


WEEKLY_NORMAL_TEXT = """✅ <b>This week: up $4,896 (+3.8%) · total $134,541</b>
Hold +$3,000 (+3.9%) · 0.9% ahead of the halal list
Hunting +$1,000 (+3.1%) · 1.1% ahead of the S&amp;P 500
Crypto +$896 (+4.6%) · 1.4% behind holding Bitcoin
Hold trades: 2 buys (MSFT, NVDA); 1 sell (TSLA)
Hunting trades: 3 buys (GEV, ETN, VRT); no sells
Crypto trades: 1 buy (BTC); 1 sell (SOL)
Hunting ideas: 1 opened · 1 closed (-4.1%) · 2 open now
Open ideas: +2.6% so far ($3,242 in GEV, ETN, VRT)
So far 1 of 3 closed ideas beat the S&amp;P 500.
Analyst: 15 runs · $11.87
Biggest rises it did not own: ANF +34.0%, GAP +26.0%
1 thing needs you: /inbox
Next week: US market closed Fri 25 Dec; US market closes early Thu 24 Dec"""

WEEKLY_LAUNCH_TEXT = """✅ <b>This week since launch on 25 Nov: up $310 (+0.2%) · total $129,956</b>
Hold +$210 (+0.3%) · no comparison yet
Hunting no change · no comparison yet
Crypto +$100 (+0.5%) · no comparison yet
Hold trades: 3 buys (MSFT, NVDA, AAPL); no sells
Hunting trades: no trades
Crypto trades: 1 buy (BTC); no sells
Hunting ideas: 0 opened · 0 closed · 0 open now
No idea has been closed yet.
Analyst: 1 run · $0.75
Next week: Hold monthly rebalance Tue 1 Dec"""


def weekly_report_facts(*, launch=False):
    """Saved-close facts, shared by literal renderer cases and the final example."""
    report = m.HuntWeeklyReportFacts(
        week_end=day("2026-12-18"), enabled=True, opened=1, closed_results=(-4.1,),
        open_pct=2.6, open_amount=3242, open_symbols=("GEV", "ETN", "VRT"),
        closed_total=3, beat_count=1, ai_cost=11.87, ai_runs=15,
        moves=(m.HuntingMove(symbol="ANF", pct=34), m.HuntingMove(symbol="GAP", pct=26),
               m.HuntingMove(symbol="MRNA", pct=-40), m.HuntingMove(symbol="OWNED", pct=50, reason="hold")))
    facts = m.WeeklyReportFacts(
        now=at("2026-12-19T08:00"), week_end=day("2026-12-18"), total=134541,
        change=m.Change(4896, 3.8),
        hold=m.WeeklyStrategy(change=m.Change(3000, 3.9), gap=0.9,
                              bought=("MSFT", "NVDA"), sold=("TSLA",)),
        hunting=m.WeeklyStrategy(change=m.Change(1000, 3.1), gap=1.1,
                                 bought=("GEV", "ETN", "VRT")),
        crypto=m.WeeklyStrategy(change=m.Change(896, 4.6), gap=-1.4,
                                bought=("BTC/USDT",), sold=("SOL/USDT",)),
        hunting_report=report, ideas_open=2, requests_open=1,
        holidays=(day("2026-12-25"),), early_closes=(day("2026-12-24"),))
    if launch:
        facts = replace(facts, now=at("2026-11-28T08:00"), week_end=day("2026-11-27"),
                        launch_date=day("2026-11-25"), total=129956, change=m.Change(310, 0.2),
                        hold=m.WeeklyStrategy(change=m.Change(210, 0.3), bought=("MSFT", "NVDA", "AAPL")),
                        hunting=m.WeeklyStrategy(change=m.Change(0, 0)),
                        crypto=m.WeeklyStrategy(change=m.Change(100, 0.5), bought=("BTC/USDT",)),
                        hunting_report=m.HuntWeeklyReportFacts(week_end=day("2026-11-27"), enabled=True,
                            closed_total=0, ai_cost=0.75, ai_runs=1, moves=report.moves),
                        ideas_open=0, requests_open=0, next_rebalance=day("2026-12-01"),
                        holidays=(), early_closes=())
    return facts


def test_weekly_report_normal_all_strategies():
    message = m.weekly_report(weekly_report_facts())
    assert message.html == WEEKLY_NORMAL_TEXT
    assert message.key == "week:2026-12-18"
    assert message.silent
    markup = _MarkupGuard()
    markup.feed(message.html)
    markup.close()
    assert not markup.stack


def test_weekly_report_first_week_since_launch():
    message = m.weekly_report(weekly_report_facts(launch=True))
    assert message.html == WEEKLY_LAUNCH_TEXT
    assert message.key == "week:2026-11-27"
    assert "Biggest rises" not in message.html  # One analyst run is not a fair comparison.


def test_weekly_report_paused_strategy_keeps_performance_and_reason():
    facts = weekly_report_facts()
    for pause, explanation in (("manual", "paused by you"), ("safety", "paused by its safety rule"),
                               ("refused", "paused after a trade didn't match my records")):
        message = m.weekly_report(replace(facts, hold=replace(facts.hold, paused=pause)))
        assert "Hold +$3,000 (+3.9%) · 0.9% ahead of the halal list · " + explanation in message.html
        assert message.silent


def test_weekly_report_missing_comparison_or_saved_figures_is_explicit():
    facts = weekly_report_facts()
    message = m.weekly_report(replace(facts, hold=replace(facts.hold, gap=None)))
    assert "Hold +$3,000 (+3.9%) · no comparison yet" in message.html
    message = m.weekly_report(replace(facts, change=None, total=None,
                                    hold=replace(facts.hold, change=None, gap=None)))
    assert "This week: figures not saved for the full week · total not saved" in message.html
    assert "Hold figures not saved for the full week · no comparison yet" in message.html
    assert "Hunting +$1,000 (+3.1%)" in message.html


def test_weekly_report_disabled_hunting_omits_every_hunting_fact():
    facts = weekly_report_facts()
    message = m.weekly_report(replace(facts, hunting=replace(facts.hunting, enabled=False)))
    assert "Hunting" not in message.html
    assert "Analyst" not in message.html
    assert "Open ideas" not in message.html
    assert "Biggest rises" not in message.html
    assert "Hold +$3,000" in message.html and "Crypto +$896" in message.html


def test_weekly_report_hunting_not_ready_does_not_hide_other_sections():
    message = m.weekly_report(replace(weekly_report_facts(), hunting_report=None))
    assert "Hunting report: not ready yet" in message.html
    assert "Hunting +$1,000 (+3.1%)" in message.html
    assert "Crypto trades: 1 buy (BTC); 1 sell (SOL)" in message.html
    assert "1 thing needs you: /inbox" in message.html
    assert "Analyst" not in message.html


def test_weekly_report_caps_long_symbol_lists_without_cutting_numbers():
    facts = weekly_report_facts()
    names = tuple(f"X<>&{number:012}" for number in range(25))
    changes = {"bought": names + (names[0],), "sold": names}
    message = m.weekly_report(replace(facts,
        hold=replace(facts.hold, **changes), hunting=replace(facts.hunting, **changes),
        crypto=replace(facts.crypto, **changes),
        hunting_report=replace(facts.hunting_report, closed_count=80, closed_results=(12.34,) * 80)))
    assert len(message.html) <= 1200
    assert "This week: up $4,896 (+3.8%) · total $134,541" in message.html
    for name in ("Hold", "Hunting", "Crypto"):
        line = next(line for line in message.html.splitlines() if line.startswith(name + " trades:"))
        assert "26 buys" in line and "25 sells" in line
        assert line.count("X&lt;&gt;&amp;") <= 6
    assert "Analyst: 15 runs · $11.87" in message.html
    assert "1 thing needs you: /inbox" in message.html
    assert "…" not in message.html
    assert "Biggest rises" not in message.html
    markup = _MarkupGuard()
    markup.feed(message.html)
    markup.close()
    assert not markup.stack


@pytest.mark.parametrize("mood,direction,expected", [
    ("nervous", "down", "Market mood: nervous · AI expects a fall over 5 trading days"),
    ("calm", None, "Market mood: calm"),
    ("unknown", "untrusted text", None),
])
def test_daily_summary_market_line(rendered_examples, mood, direction, expected):
    _, _, examples = rendered_examples
    saturday = examples["daily_summary:4"]
    facts = replace(saturday, hunting=replace(saturday.hunting, enabled=True))
    lines = m.daily_summary(facts).html.splitlines()
    if expected:
        assert lines[-2].startswith("Since ") and lines[-1] == facts.week.html
        lines.insert(-1, expected)
    message = m.daily_summary(replace(facts, market_mood=mood, market_direction=direction))
    assert message.html.splitlines() == lines


def test_daily_summary_one_owner_request_uses_singular(rendered_examples):
    _, facts, _ = rendered_examples
    message = m.daily_summary(replace(facts, extras=(m.SummaryExtra(m.requests_summary(1)),)))
    assert "1 thing needs you: /inbox" in message.html
    assert "1 things" not in message.html
    assert m.requests_summary(2).html == "2 things need you: /inbox"
