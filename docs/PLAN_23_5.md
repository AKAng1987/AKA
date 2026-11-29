# 23/5 US equity trading: plan for CGI and the desk (written 30 Nov 2026)

## Status (checked 30 Nov)
- SEC approved Nasdaq's 23/5 rule on 10 Apr 2026 (Release 34-105199). It has also conditionally approved 24X, Cboe EDGX, MEMX and NYSE Arca.
- Target start: **Sun 6 Dec 2026, 9 pm ET**, which is **Mon 7 Dec, 10:00 Manila**. The start still depends on the SIPs being ready.
- Still open: the overnight LULD bands and the final cutover mechanics.
- Session: 9 pm Sunday to 8 pm Friday ET, with an 8-9 pm pause each day.
  - The regular 9:30-16:00 session and its closing cross remain the official close.
  - Trades from 9 pm to midnight carry the next day's trade date.
- In Manila time (winter, ET+13):

| Session | Manila time |
|---|---|
| Overnight session | 10:00-17:00 |
| Pre-market | 17:00-22:30 |
| Regular session | 22:30-05:00 |

## Decision already taken (28 Oct)
CGI's daily close stays the **4 pm ET regular-session close**. That keeps every study and the backtest history continuous.

## What does not need to change (checked in code)
- **Yahoo updater** (`cmon-backend-service/src/external_api/yahoo_finance.py` `_complete`): it never stores a bar dated after today in New York time.
  - The 03:00 UTC run (22:00 ET) therefore cannot store the next day's overnight bar.
  - The 00:10 UTC run is at 19:10 ET, before the 8 pm trade-date boundary.
- **Referee dating** (`cgi_refresh._trade_date`, +8 h on the bar stamp): it gives the right date whether TradingView stamps an equity bar at 09:30 or at 21:00 the evening before.
- **Futures, FX and Treasuries:** these already trade nearly 24 hours. CME is unchanged, so his gold and other commodity futures trading is unaffected.
- **PH book (CTS) and the PSE:** unaffected.
- **His 11 pm Manila hard stop:** this is 10:00 ET, which is unchanged.

## The real risk: a vendor's "daily bar" changes what it covers
Nobody has said how Yahoo or TradingView will build an equity daily bar after 6 Dec. If either vendor folds 16:00-20:00 or the overnight trades into its daily close, high, low or volume, every equity close shifts quietly. Today only the referee would notice, and only for its 10 equity symbols (tolerance 0.15%).

### Build 1: a close guard (zero tokens; about 5-10k tokens to build)
- `scripts/check_close_is_4pm.py` (Mac, stdlib plus yfinance in the api venv).
  - For about 12 names (SPY, QQQ, IWM, DIA, AAPL, MSFT, NVDA, XLK, XLF, SMH, GLD, TLT), it compares the stored daily close with Yahoo's 1-minute bar ending 16:00 ET for the last 5 sessions.
  - It also checks that the stored date is the regular-session date.
  - A gap over 0.10% on 3 or more names is a health amber line named "close guard". The repair job classes it **claude** and never auto-fixes it.
- Run it once this week as the baseline (the closes should match). Then add it to the repair slots from 7 Dec.

### Build 2: move the first-week check (a task edit, needs his yes)
`check-24-5-first-week` fires **Mon 7 Dec 09:00 Manila**, which is before the launch (10:00) and before any 23/5 session has closed. Move it to **Tue 8 Dec 09:30 Manila**. By then:
- Monday's 4 pm ET close (Tue 05:00 Manila) has been stored by the 08:10 Manila Yahoo run;
- the routine's referee has run.

Its prompt gains three things: run the close guard, compare the TradingView and Yahoo closes, and give the health verdict.

### Build 3 (only if a vendor does change the bar)
If Yahoo's daily close stops being the 4 pm close, rebuild equity closes from the 16:00 ET minute bar. This is the same method the FX pairs use with 17:00 ET (`fx_daily.py`). It would be a code change with its own plan, and is not built ahead of time.

## The desk: what 23/5 changes for his execution (descriptive, his call)
1. **US names become tradable during his Manila day** (10:00-17:00, the overnight session). Liquidity there is thin and spreads are wide. His R and slippage stats from the regular session do not carry over to it.
2. **Stops:** whether a resting stop can trigger overnight depends on the broker order setting (IBKR: "outside RTH" and the OVERNIGHT venue). A stop that works overnight can fill at a thin price, which is gap risk in a new place. He should check how his existing GTC stops are set before 6 Dec.
3. **Trade date:** a fill after 9 pm ET Monday is dated Tuesday. Pulse's "plan written before the fill" test compares dates, so it should compare the plan timestamp with the fill timestamp instead. This is a small Pulse change, to do after we see the first overnight fills in IBKR's data.
4. **Gaps:** news that broke overnight will be partly traded before the open. This is worth noting in reviews of opening fills and stop-outs. It is descriptive, not a rule.

## Order
1. Before 6 Dec: Build 1 (baseline run) and Build 2 (task move).
2. Tue 8 Dec: first-week check.
3. Build 3 only if the guard trips.
4. Pulse timestamp test (item 3 above) once overnight fills exist.

## Sources
- Nasdaq 23/5 hub: https://www.nasdaq.com/23-5-trading
- SEC approval order: https://www.sec.gov/files/rules/sro/nasdaq/2026/34-105199.pdf
- WilmerHale, 29 Sep 2026: https://www.wilmerhale.com/en/insights/client-alerts/20260929-23x5-trading-comes-to-us-exchanges-what-firms-should-know-before-launch
- Massive (data vendor) on open items: https://massive.com/blog/us-equities-move-to-23-5-trading
