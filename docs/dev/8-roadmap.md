# 8. Roadmap

## klean, compared with the LEAN CLI

| LEAN CLI | klean |
|---|---|
| `init`, `create-project`, `delete-project`, `config`, `backtest`, `optimize`, `report`, `logs`, `gui`, `research` | ✅ (`optimize`: grid only; `research`: Python notebooks only) |
| `build` | `status lean` / `update lean` (no images) |
| `backtest --detach` | ✅ |
| `library add/remove` | partly: `klean status models` / `update models` keeps per-project copies current; a shared library later |
| `backtest --debug` | planned (C# attach, debugpy) |
| `object-store` | later |
| `live …` | `klean live deploy / run / status / stop` in LEAN's live mode, daily, paper only: klean's paper broker or a KIS 모의투자 account (`--broker kis-paper`). No real-money brokerages (out of scope) |
| `login`, `cloud …`, `data download`, `encrypt` | not applicable (QuantConnect services) |

KRX-specific additions: `live kis-check`, `doctor`, `install data` / `status data`, synthetic demo data
(`install data --demo`), run manifest and code snapshot, failure detection from LEAN's run
status, `compare`; planned `check-models` (run the `CHECK` cases in both languages and compare).
`research`: C# notebooks (.NET Interactive) later, if wanted.

## Data

- Thresholds for `verify` (fail a build on unexpected differences).
- Dividends with only a rate (~13%): amounts from another source (e.g. DART) or historical par.
- Map files: code changes and mergers.
- Universe flags (관리종목, 투자경고, 거래정지, sector): need another source.
- More index members (KOSPI 50, KOSDAQ 150, KRX 300): the same data-site screen, other `indIdx` /
  `indIdx2` codes, not yet checked against the site.
- ETF holdings (PDF) by date: the data site's MDCSTAT05001 screen answered for KODEX 200 on
  2012-01-02, 2018-01-02 and 2026-12-18 (pykrx, logged in); LEAN's `universes/etf/{ticker}/yyyyMMdd.csv`
  format would make `universe.etf(...)` work on KRX.

## Models

- Verify the pre-2023 KOSDAQ/KONEX and January–October 2010 tick tables against KRX's rules.
- Slippage: fixed ticks per share done (`KrxSlippageModel`, off by default); next a
  volume-share / market-impact model, and whether 1 tick should become the default.
- Fill model (±30% limits, auctions, VI); T+2 settlement; `KrxBrokerageModel`.
- Late opens in market hours (first trading day, 수능일).

## Live paper trading

- KIS-PAPER: check against KIS's real 모의투자 server (built from KIS's official sample code and
  tested against `tests/fake_kis.py`; `klean live kis-check` is the first real test). Unfilled
  day orders: optionally re-send them the next day.
- KIWOOM-PAPER: check against Kiwoom's real 모의투자 server. `klean live kiwoom-check` passed there
  on 2026-12-20 (token, account `ka00001`, cash `kt00001`, holdings `kt00018`, prices `ka10081`,
  the order list `kt00007`); orders and cancels (`kt10000`, `kt10003`) and reading a fill are built
  from Kiwoom's REST API documentation and tested against `tests/fake_kiwoom.py`:
  `klean live kiwoom-check --order` on a trading day is their first real test.
- klean's paper broker: splits and dividends on holdings; the ±30% daily price limits.
- Real-money trading stays out of scope.

## US market

One tool for both markets ("Option 3"): US data in its own pipeline, `usa_lean`, beside
`krx_lean`, in LEAN's own US format ([9. US data](9-usa-data.md)).

1. ✅ 0.0.45–0.0.53: Alpaca daily bars and corporate actions from 2016 → daily zips, map, factor and
   coarse universe files; synthetic demo; plain LEAN reads them (end-to-end test).
2. Fundamentals from SEC EDGAR, point in time (from each filing's date).
   ✅ 0.0.54: shares outstanding and market caps in daily universe files (`usa_models.UsaUniverseData`,
   like KRX's). ✅ 0.0.61: revenue, earnings, cash flow, equity, assets. ✅ 0.0.65: a C#
   `fundamental-data-provider`, so LEAN's own `Fundamental` objects answer them and US strategies
   are plain QuantConnect code; hourly benchmark bars. Next, perhaps: SIC industry codes.
3. History before 2016 from your own QuoteMedia files (Nasdaq Data Link), optional, with a
   warning that older failed companies are missing; an overlap check against Alpaca.
4. ✅ 0.0.59: klean knows markets: a market per workspace (`klean init --market usa`), US
   templates and helpers in Python and C# (`usa_models.py`, `UsaModels.cs`), doctor, status,
   daily update and schedule, research notebook and GUI. Later perhaps `ulean` as a name.
5. Alpaca paper trading (LEAN's Alpaca brokerage); IBKR paper later (LEAN's built-in support).
6. Mixed KRX + US portfolios (USD/KRW).

## Scope and platforms

- macOS (Apple Silicon): passes CI end to end; needs a walkthrough by a person before it's
  called supported. Intel Macs untested.
- CI: done for Ubuntu (unit suites, LEAN build, end-to-end on the demo data). Next: a scheduled
  job trying the newest LEAN commit; a release workflow creating tags.
- Live paper trading: in scope since 0.0.17 (LEAN live mode, klean's paper broker) 0.0.21 (KIS-PAPER) and
  0.0.41 (KIWOOM-PAPER), paper only.
- KOSDAQ: in scope since 0.0.9; to do: `verify` on a full real download, and the pre-2023 tick
  table from a primary source. KONEX (code paths exist; needs approval and verification); NXT (no
  source yet); minute data (needs a source with the full session).
