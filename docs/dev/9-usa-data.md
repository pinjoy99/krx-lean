# 9. US data (usa_lean, early)

`usa_lean` builds **US stocks and ETFs** for LEAN, from Alpaca's market data API (a free account),
in **LEAN's own US equity format**: the same files QuantConnect's data uses. A plain LEAN
algorithm reads them with LEAN's own classes, with no krx-lean code:

```python
self.add_equity("AAPL")                                     # renames, splits, dividends, delistings
self.add_universe(lambda coarse: [c.symbol for c in sorted(coarse, key=lambda c: c.dollar_volume)[-100:]])
```

**Status:** daily data since 2016 (phase 1), market caps from SEC EDGAR (phase 2a), and klean
workspaces for the US market (phase 4, 0.0.59: `klean init --market usa`). Coming: more SEC
fields, your own QuoteMedia files for history before 2016, and Alpaca paper trading
([8. Roadmap](8-roadmap.md)).

## Setup

1. **An Alpaca account** (free) at alpaca.markets. In the dashboard switch to **Paper Trading**
   and create API keys there: paper keys also work for market data, and klean only ever uses
   Alpaca's paper and market-data servers.
2. Put the keys in `~/.config/krx-lean.env` (never in chat, an issue or a commit):
   ```bash
   ALPACA_PAPER_KEY_ID=...
   ALPACA_PAPER_SECRET_KEY=...
   ```
3. Check what the account gets before the long download (it places no orders):
   ```bash
   set -a; . ~/.config/krx-lean.env; set +a
   usa-lean check
   ```
   Every line should read `OK`. The checks: a paper account; history from 2016; tickers as they
   traded (`FB` stays `FB` before 2022 instead of being mapped to `META`); delisted tickers (SIVB,
   TWX); a rejected symbol skipped without losing its batch; splits, renames and corporate actions
   since 2016; the asset list.
4. The first download, then the build:
   ```bash
   usa-lean --root ~/usa-data all
   ```
   About 25,000 tickers (listed, delisted and old names of renamed companies) from January 2016,
   one month at a time: roughly 60 requests a month of history at about 170 requests a minute,
   so **about an hour** (an estimate; the first real run will tell). A stopped run resumes at
   the first month not on disk.
5. A **US workspace of its own**, separate from the KRX one. It shares the LEAN build and the
   Python environment (paths from your KRX workspace's `klean.json`), so it costs only the data:
   ```bash
   klean init ~/usa-workspace --market usa --lean ~/Lean --python-venv ~/.klean/py311
   cd ~/usa-workspace
   klean install data --root ~/usa-data      # remembered: `klean update data` uses it
   ```
   A workspace made before 0.0.59 without `--market` is recognized by its US data; `klean doctor`
   shows the market (`klean config set market usa` sets it).
6. **Daily update**: `klean update data` in the US workspace: `usa-lean --root ~/usa-data all`
   (the asset list, new days, SEC every two weeks when `SEC_USER_AGENT` is set, the build), then
   the install; about 2 minutes. `klean schedule install` runs it at 18:30 New York time on
   weekdays (Alpaca has the day's bars by then; a run before the close leaves today out).

Try it without an account: `klean init ~/usa-demo --market usa ...`, then `klean install data
--demo` writes **synthetic** demo data (tickers DEMO1 ... DEMOE, made-up prices, marked
`SYNTHETIC-DEMO-DATA.txt`), builds and installs it.

### klean in a US workspace

```bash
cd ~/usa-workspace
klean create-project UsFirst                                      # buy and hold SPY
klean create-project UsTop --template top-market-cap --language csharp
klean backtest UsTop
klean create-project UsValue --template value                     # the cheapest large companies
klean backtest UsValue --parameter metric book-to-price
```

The templates (`buy-hold`, `top-market-cap`, `value`, `empty`; Python or C#) are **plain QuantConnect
code**, without helper files: the same `main.py` runs in QuantConnect's cloud and here. What makes
that work here:

| In the strategy | Here |
|---|---|
| `add_universe(self.select)`: `f.price`, `f.dollar_volume` | usa_lean's coarse files |
| `f.market_cap`, `f.valuation_ratios...`, `f.financial_statements...`, `f.company_reference.company_id` | SEC filings, through klean's `fundamental-data-provider` (below) |
| `set_benchmark("SPY")` | hourly bars of the usual benchmark ETFs (below) |
| `set_start_date` / `set_end_date` | also changeable per run: `--parameter start_date 2020-01-01` (klean passes them to LEAN) |

The numbers won't be identical in the cloud: QuantConnect's fundamentals come from Morningstar and
its prices from another vendor. Projects made before 0.0.65 use `usa_models.py` / `UsaModels.cs`
(`usa_market_caps`, `usa_benchmark`, `set_period`); they keep working here, not in the cloud
(`klean status models` tells which have one).
Fees are LEAN's default US model (Interactive Brokers' rates). `klean doctor`, `klean status data`,
the research notebook (`klean research`) and the GUI show the US data. Live paper trading (`klean live`) is KRX-only until
Alpaca paper trading (phase 5).

## Market caps from SEC EDGAR

Optional, for "top N by market cap" universes. SEC's bulk files are free and need no account, but
SEC asks automated clients for a name and an e-mail address. Add it to `~/.config/krx-lean.env`
(it is sent only to sec.gov, in the User-Agent header SEC's
[fair access rules](https://www.sec.gov/os/accessing-edgar-data) ask for):

```bash
SEC_USER_AGENT="Your Name you@example.com"
```

Then:

```bash
usa-lean --root ~/usa-data sec        # about 3 GB download, ~20 minutes; keeps a small extract
usa-lean --root ~/usa-data build
cd ~/usa-workspace && klean install data --root ~/usa-data
```

With `SEC_USER_AGENT` set, `all` refreshes it every two weeks. What it does:

- **Shares outstanding** per filing: the cover page's count (`dei:EntityCommonStockSharesOutstanding`,
  one per filing), else the balance sheet's, else a partnership's units, else the
  weighted average, else the public
  float (`dei:EntityPublicFloat`, dollars) turned into shares at the security's close on its date:
  for companies that count shares only per class (Visa, Berkshire), a little low since the float
  leaves out insiders' shares. Kept in
  `raw/sec/shares.csv.gz` with each company's names and tickers in `companies.csv.gz`.
- **Matching** each security to a company (CIK): by its tickers (SEC's current tickers) and by its
  name against the company's name and former names (ignoring spaces: ExxonMobil = Exxon Mobil),
  accepted only if the company published a count during the security's life (so a reused ticker's
  company of today isn't given an older security). A company found by ticker only must have a
  similar name: a distinctive word in common (SEC writes `SCHWAB CHARLES CORP`) or initials (GE,
  General Electric); Barclays Bank lists its ETNs' tickers. When several match,
  the best is used and the others fill the days it has no count for: a company that moved into a
  new holding company (Disney 2019, Broadcom 2018, Exxon 2026) keeps its history.
  `securities.csv` gets a `cik` column (the best match).
- **Names of delisted stocks**: Alpaca's asset list doesn't name a delisted stock any more, and SEC
  drops its ticker, so it can only be found by name. Names come from every asset list `usa-lean`
  has saved (a stock delisted from now on keeps its name) and from `usa-lean add-names FILE`, a CSV
  with `ticker` and `company_name` columns, such as QuoteMedia's ticker list. An older security
  whose ticker another company uses today (PARA.1, the old Paramount) takes only names from that
  file, never today's company's:
  ```bash
  usa-lean --root ~/usa-data add-names ~/usa-data/raw/QUOTEMEDIA_TICKERS.csv
  ```
- **Point in time**: a count is used from the day after its filing date, for at most 400 days, and
  adjusted for splits between its as-of date and the day with the security's own split factors.
- `lean/equity/usa/universe/yyyyMMdd.zip`, one per trading day:
  `sid,ticker,close,volume,dollar_volume,market_cap,shares,cik,revenue,net_income,operating_cash_flow,equity,assets,country`
  for every security in the coarse universe (no warrants, rights, units, preferred shares).
  `market_cap` is 0 where no count is known; the fundamentals are empty where none is known.

### Fundamentals

The same download (`usa-lean sec`, since 0.0.61) also keeps five values from each company's
filings, in US dollars, as known on each day (`raw/sec/fundamentals.csv.gz`):

| Column | What | From (us-gaap, the first one the company reports) |
|---|---|---|
| `revenue` | last twelve months | `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet`, … |
| `net_income` | last twelve months | `NetIncomeLoss`, `NetIncomeLossAvailableToCommonStockholdersBasic`, `ProfitLoss` |
| `operating_cash_flow` | last twelve months | `NetCashProvidedByUsedInOperatingActivities`, … |
| `equity` | latest balance sheet (book value) | `StockholdersEquity`, then including noncontrolling interest |
| `assets` | latest balance sheet | `Assets` |

- **Last twelve months**: the annual value after a 10-K; after a 10-Q, its year to date + the
  last fiscal year − the same year to date a year earlier.
- **Point in time**: from the day after the filing, for at most 400 days; a period keeps the
  value of the filing that first reported it, not later restatements. A company that changes
  concepts (to `RevenueFromContract…` in 2018) has one series.
- **Banks and brokers**: `revenue` is net revenue (after interest expense, as they report it:
  `Revenues` in 10-Ks, `RevenuesNetOfInterestExpense` in 10-Qs; one series either way), and
  `operating_cash_flow` swings with trading assets and loans (JPMorgan's is often −$100 billion
  or more): compare it only within non-financial companies.
- **Not covered**: companies filing IFRS (most foreign 20-F filers), values in other currencies,
  banks that file with bank regulators, and ETFs and funds.

To check a company against its filings:

```bash
usa-lean --root ~/usa-data fundamentals AAPL        # each value, its period, the day it became known
```

### Fundamentals in a strategy

klean's LEAN plugin (`klean/plugin/UsaFundamentalDataProvider.cs`) answers LEAN's own fundamentals
API from these files, in backtests, optimizations and notebooks of a US workspace. A selection sees
the values known on the trading day before, never later ones.

| QuantConnect property | From |
|---|---|
| `f.market_cap`, `f.company_profile.shares_outstanding` | SEC share count x close |
| `f.has_fundamental_data` | the security has a SEC company |
| `f.company_reference.company_id`, `.cik` | the CIK (one for all share classes) |
| `f.company_reference.country_id` | where the company is run from: its business address at SEC, as `USA`, `CHN`, `IRL` |
| `financial_statements.income_statement.total_revenue`, `.net_income` (`.twelve_months` or `.value`) | revenue, net income |
| `financial_statements.cash_flow_statement.operating_cash_flow` | operating cash flow |
| `financial_statements.balance_sheet.stockholders_equity`, `.total_assets` | the latest balance sheet |
| `valuation_ratios.earning_yield`, `.book_value_yield`, `.cf_yield`, `.sales_yield` | the value / market cap |
| `valuation_ratios.pe_ratio`, `.pb_ratio`, `.pcf_ratio`, `.ps_ratio` | the inverse; NaN if not positive |
| `valuation_ratios.book_value_per_share`, `.cfo_per_share`, `.sales_per_share` | the value / shares |

The country is where the company is run from, not where it is incorporated: Alibaba (a Cayman company)
is `CHN`, Carnival (Panama) `USA`; Medtronic, Accenture (Dublin) and Linde (UK) are `IRL`, `IRL` and `GBR`, although
they are in the S&P 500. SEC keeps only today's address, so a company that moved has today's country in every
year. QuantConnect's cloud has Morningstar's country, which can differ for such companies
(`usa_lean/countries.py`).

Everything else (sectors, growth, margins, ROE, ...) is missing here: NaN, 0 or `None`, as in LEAN
when Morningstar has no value.
Funds that hold metal, coins or commodities (GLD, SLV, IBIT) file with SEC like companies, and their
"net income" is the price gain: they are recognized by their SEC name and get no market cap and no
fundamentals, like other ETFs.

The `value` template (`examples/python/usa_value/main.py`, `examples/UsaValueAlgorithm.cs`) is a
complete strategy: every month, the 50 cheapest of the 500 largest companies, equal weight.

| Parameter | Default | |
|---|---|---|
| `metric` | `earnings-yield` | or `book-to-price`, `cash-flow-yield`, `sales-yield`: the value / market cap |
| `holdings` | 50 | companies held |
| `country` | `USA` | only companies run from there; `all`: no filter |
| `largest` | 500 | companies to choose from, by market cap |

Companies with a negative value, or none, are left out. Partnerships (EPD, MPLX)
report partners' capital, not stockholders' equity: they have no `equity` here, so
`book-to-price` can't pick them; the other metrics can. So are ratios no large company really has
(earnings yield above 50%, book to price above 5, cash flow yield above 1, sales yield above 20):
there the share count is probably wrong (a company that counts only one of its share classes).
Smaller errors of that kind can still make a company look cheap, so look at what it holds (LEAN shows
a holding under the ticker it had when bought: ANTM for today's ELV). There is
no sector limit: `earnings-yield` and `book-to-price` often lean to banks and energy.

`examples/python/usa_top_market_cap/main.py` holds the 20 largest companies, rebalanced monthly.

How a count is chosen (`usa_lean/sec.py`, `SharesSeries`): per filing the cover page's, else the balance
sheet's, else the weighted average (a 10-Q has the quarter's and the year to date's: the quarter's),
else the public float in dollars at that day's price (Berkshire, Tyson: shares held by insiders are
missing, so the market cap is low). Filing errors are corrected
by judging all of a company's filings together (`clean`): counts 1,000 or 1,000,000 times too large
or small, another number in the count's place, and counts that already include a split later than
their date. Counts that repeat a date already known and counts that fit nothing are left out.

Foreign companies' filings count ordinary shares, and their US listing is often an ADS for several
of them. `usa_lean/ads.py` reads the ratio from each annual report's cover page on sec.gov (part of
`usa-lean sec` and `all`; kept in `raw/sec/ads.csv.gz` with the wording found), and counts are divided
by it. An ADS whose ratio isn't found has no market cap.

Limitations: a company is matched only if SEC still lists one of its tickers or its name matches
(delisted companies are often found by name only); ETFs and funds have no count; companies with several listed share classes (GOOG, GOOGL) show the company's total market
cap on each (as LEAN's Morningstar data does). Banks that file with bank regulators instead of SEC (First
Republic, Signature) have none. The build log's `market_caps` tells how much of the
trading has one (`dollar_volume_with_cap`).

## Hourly bars for benchmarks

`set_benchmark("SPY")` reads **hourly** bars in LEAN; without them Alpha and Beta come out 0.
`usa-lean hourly` (part of `all`, so of `klean update data`) downloads them since 2016 for 37 common
ETFs: the broad US market, styles, sectors, world, bonds and gold (`SYMBOLS` in
`usa_lean/hourly.py`). For others:

```bash
usa-lean --root ~/usa-data hourly --add ARKK,SMH        # kept in ~/usa-data/hourly-symbols.txt
klean install data --root ~/usa-data                    # in the workspace
```

They are made from Alpaca's 30-minute bars: its hourly bars mix the trades before the 09:30 open into
the 09:00 bar. The format and hours are those of LEAN's own sample: the regular session, 09:00 to
15:00 bars (to 12:00 on early closes), the day's first open and last close equal to the daily bar's.

Other sources, compared:

| Source | Since | Cost and needs | |
|---|---|---|---|
| **Alpaca API** (`usa-lean hourly`) | 2016 | free; the paper keys already set up | used here: all US exchanges, the same vendor as the daily bars |
| LEAN CLI, `lean data download --data-provider-historical Alpaca` | 2016 | a paid QuantConnect tier and Docker | the same Alpaca data, but its hourly bars: pre-market trades in the 09:00 bar |
| LEAN CLI, or TWS API, with Interactive Brokers | not documented for hourly bars | an IBKR account with market data subscriptions, and TWS or IB Gateway running; request pacing limits | worth it only for years before 2016 |
| LEAN's sample `hour/spy.zip` | 1998 to 2021-03 | free | SPY and a few others, no updates |

Hourly files you add to the workspace yourself are kept by `klean update data`, unless usa_lean builds
the same ticker (its benchmark ETFs above); nothing updates them, so download again for newer days.

## One folder for klean and the LEAN CLI

The workspace's `data/` has LEAN's layout, so the LEAN CLI (a paid QuantConnect tier; Docker for its
local commands) can work in the same folder. Two differences from what `lean init` makes: klean leaves
out LEAN's sample data (other markets, minute bars), and adds `equity/usa/universe/`, the SEC market
caps and fundamentals LEAN has no file for.

A new workspace, starting from `lean init`:

```bash
mkdir ~/us && cd ~/us && lean init
klean init . --market usa --lean ~/Lean --python-venv ~/.klean/py311
klean install data --root ~/usa-data
```

An existing one needs only `lean.json` (`lean init` refuses a folder that already has `data/`):

```bash
mkdir ~/lean-init && cd ~/lean-init && lean init
cp lean.json ~/usa-workspace/
```

Then, in the workspace:

```bash
klean create-project UsValue --template value
klean backtest UsValue                         # here, with usa_lean's data
lean cloud backtest UsValue --push             # the same main.py in QuantConnect's cloud
lean data download --data-provider-historical Alpaca --data-type Trade --resolution Hour \
  --security-type Equity --market USA --ticker ARKK,SMH --start 20160104     # asks for the Alpaca sign-in
```

- `"Interactive Brokers"` works in place of `Alpaca`, with your IBKR user name, account and password.
- Backtest locally with `klean backtest`: `lean backtest` doesn't have klean's fundamentals plugin, so
  `f.market_cap` is 0 there.
- `klean install data` and `klean update data` replace `daily`, `map_files`, `factor_files` and
  `fundamental/coarse` with usa_lean's and remove other files there (LEAN's samples, and *daily* bars
  downloaded with the LEAN CLI). `hour`, `minute` and other folders are left alone.
- Projects made before 0.0.65 have no `config.json`, which the LEAN CLI needs, and use
  `usa_models.py`: create a new one.

## Raw files

Under `<root>/raw/alpaca/`, kept exactly as Alpaca sends them, so the build can change without
downloading again:

| Path | Content |
|---|---|
| `assets/{YYYYMM}.json.gz` | every `us_equity` asset, active and inactive (rewritten on each run) |
| `bars/{YYYY}/{YYYYMM}.csv.gz` | daily bars of every ticker that month: `symbol,date,open,high,low,close,volume,trades,vwap` |
| `bars30/{SYMBOL}.csv.gz` | 30-minute bars of the benchmark ETFs, New York time: `date,time,open,high,low,close,volume` |
| `calendar.json.gz` | the trading calendar, for early closes |
| `actions/{YYYY}/{YYYYMM}.json.gz` | corporate actions that month, by type (`forward_splits`, `cash_dividends`, `name_changes`, …) |

Bars are requested with `adjustment=raw` (LEAN adjusts with the factor files), `feed=sip` (all
US exchanges) and `asof=-`: each ticker exactly as it traded, without Alpaca mapping old tickers
to today's names. Which tickers: listed active assets (not OTC), every inactive asset, every
ticker a corporate action names (the acquired company of a merger, a rename's old ticker, a
spin-off's source, ...), and the tickers in `extra-symbols.txt`.

Alpaca's asset list is not a list of every US stock: a delisted stock stays in it only under a
placeholder symbol (a CUSIP such as `003CVR016`), its ticker gone. The corporate actions name most
delisted tickers; for the rest, add a list you have:

```bash
usa-lean --root ~/usa-data add-symbols ~/usa-data/reports/quotemedia-missing.csv   # or any ticker list
usa-lean --root ~/usa-data bars
```

`add-symbols` takes one ticker a line, or a CSV with a `ticker` or `symbol` column (QuoteMedia's
`BRK_B` is read as `BRK.B`; its preferred shares, warrants and units are left out). Whenever the
list grows, `bars` fetches the new tickers for every month already on disk (`bars/symbols.txt`
holds the tickers those months were asked for): one request per 400 tickers over all those
months, then only the months that got bars are rewritten (a new listing has none). Then the
build picks them up.

The build reads every raw month each time (the price factors in LEAN's coarse files change
whenever a dividend or split arrives, so past days are rewritten anyway), but skips work that
can't have changed: `.build-cache/zips.json` holds a hash of each zip's text, so a zip whose text
is the same (a delisted ticker, a past day's market caps) isn't compressed again; the zips that
did change are compressed by several threads. Deleting `.build-cache/` only makes the next build
slower.

## Build rules

`usa-lean build` writes `<root>/lean/equity/usa/`:

| Files | Content |
|---|---|
| `daily/{ticker}.zip` | every bar under that ticker, raw prices × 10,000 (LEAN's deci-cents) |
| `map_files/{permtick}.csv` | `date,ticker,exchange`: the first date, then the last date of each ticker the security used; `20501231` while it trades, else its last trading day (LEAN's delisting) |
| `factor_files/{permtick}.csv` | `date,price factor,split factor,reference price` from splits and cash dividends |
| `fundamental/coarse/{yyyyMMdd}.csv` | LEAN's coarse universe: `SID,ticker,close,volume,dollar volume,False,price factor,split factor` |

plus `<root>/securities.csv` (each security: tickers, dates, active, exchange, kind, name) and
`<root>/factor_events.csv` (every split and dividend used, with the day before it).

- **Tickers into securities.** A ticker's bars become one security, cut where the ticker stopped
  trading for more than 250 trading days, or for more than 20 with the price changing over 2×
  (a reused ticker). A map file is named after its last ticker; an older security that ended
  with the same ticker gets `.1`, `.2`, … (LEAN's convention).
- **Renames** are placed by the bars, not only by Alpaca's date: the switch day is the new
  ticker's first bar up to 60 trading days before Alpaca's date (some are dated weeks late: CBS →
  VIAC), or the date itself when the new ticker was already trading (an acquirer taking over its
  target's ticker: New Media → GCI, Gardner Denver → IR; GCI's earlier bars stay old Gannett's).
  The old ticker's last bar must be within 10 trading days before the switch; if the old ticker
  trades on afterwards, those bars are another company's (CECO → PRDO, then a new CECO). Renames
  whose new ticker never traded here (called preferred shares, OTC names) join nothing.
- A security of fewer than 3 bars that no longer trades is left out (a stray bar of an old ticker
  on a handover day).
- **Still trading** means: the last ticker is an active Alpaca asset and its last bar is within
  the last 10 trading days of the data. Otherwise the last bar is the delisting date.
- **LEAN's security id** (`SID`, e.g. `AAPL R735QTJ8XC9X`) comes from the map file's first ticker
  and first date, computed like LEAN's `SecurityIdentifier.GenerateEquity`. With history from
  2016, a company listed earlier gets 2016-01-04 as its first date, so ids differ from
  QuantConnect's; within this data they are consistent.
- **Factors.** A split's factor is `old rate / new rate` (4-for-1: 0.25), a cash dividend's
  `(close − dividend) / close`, each on the last trading day before the ex date with that day's
  close as the reference price, the factors multiplying back in time (as in
  [2. Data pipeline](2-data-pipeline.md) for KRX). A split is applied on the day the price
  actually moves by about its ratio (within half its size on a log scale), looked for from 3
  trading days before to 5 after Alpaca's ex date; a split whose price never moves (ASTI 5000:1
  in 2022, price unchanged) is skipped. A split of 5× or more is looked for up to 10 days after.
- **Spin-offs.** From Alpaca's `spin_offs` records (recent years): a price factor like a
  dividend's, with the new shares' value at the new ticker's first close within 5 trading days.
  Older spin-offs Alpaca lists as reverse splits with meaningless ratios (Delphi → Aptiv
  2017-12-05 as "1-for-3", the price falling from 104.30 to 56.50); a reverse split the price
  doesn't confirm, on a day the price fell 3% to 70%, is taken as a spin-off with the factor
  close / close before (that day's market move included). `factor_events.csv` says `yes`,
  `moved`, `as spin-off` or `skipped` for each split, and lists spin-offs as `spin-off`.
- **Coarse universe.** Every security trading that day except warrants, rights, units and
  preferred shares (by the asset's name); ETFs are in. `HasFundamentalData` is `False`: there are
  no fundamentals yet, so `Fundamental` fields such as market cap are empty.

## Limitations

- **History starts in January 2016** (Alpaca's free history). Before that, phase 3 adds reading
  your own QuoteMedia files.
- Stock dividends don't adjust prices yet; a spin-off taken from the price drop includes that day's market move.
- No market cap or other fundamentals until phase 2 (SEC EDGAR).
- The rules above are checked on the synthetic demo and in unit tests; the first real download
  is the real test (watch `splits` and `renames_joined` vs `renames_reported` in the build log).
- Holidays and trading hours are LEAN's own (`Equity-usa-[*]`); nothing is added to LEAN's
  config files.

## Terms

The data comes from your Alpaca account and is for your own use: don't redistribute it or commit
it. `lean-install` copies it into a LEAN data folder on your machine only.

## Checking against QuoteMedia files

If you have Nasdaq Data Link's QuoteMedia end-of-day files (`QUOTEMEDIA_PRICES.csv`):

```bash
usa-lean --root ~/usa-data compare-quotemedia ~/usa-data/raw/QUOTEMEDIA_PRICES.csv
```

It compares each security's adjusted return from the first trading day of one month to the next
(raw close × the factor files, as LEAN's default adjusted mode) with QuoteMedia's `adj_close`,
on the ticker the security has at the end of the month (QuoteMedia files a renamed company under
its newer ticker). A month is compared only when both sources' raw closes agree within 1% at both
ends, so a reused ticker meaning another company there is counted apart, not as an error. It also
lists QuoteMedia tickers trading on a checkpoint with no security here. `reports/quotemedia-pairs.csv`
has every month off by more than 2% with both sources' splits and dividends in it, and
`reports/quotemedia-missing.csv` the missing tickers (to download them: `add-symbols`, above).
Nothing is changed in the build.

## Tests

- `tests/test_usa_alpaca.py`: the client against a fake Alpaca (keys, pages, a rejected symbol,
  `asof=-`, months and resuming) and a guard that the code never names Alpaca's real-money host.
- `tests/test_usa_build.py`: LEAN ids against LEAN's own (AAPL, A), factor rows, gaps, and the
  demo build (rename, reused ticker, delisting, splits, coarse files, rebuilds, `lean-install`).
- `tests/e2e-demo.sh`, step "US data": a plain LEAN backtest on the demo must see the rename,
  both splits, dividends, the delisting and the coarse universe, with adjusted prices continuous
  across the split.
