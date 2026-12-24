# Changelog

## 0.0.71 — 2026-12-24

- **`klean update archive`** (`krx-lean krx-archive`): a one-off copy of KRX futures, index options, more indices,
  government bonds, gold (2010–2019) and monthly security masters, before KRX's Open API ends on 2027-01-29.
  It downloads nothing unless you confirm that KRX allows later use (`--krx-allows-later-use`; see its terms,
  article 11(3)). `--check` shows which services your key has.

## 0.0.70 — 2026-12-23

- **US companies only**: `f.company_reference.country_id` (LEAN's own field) now has each company's country, from its
  business address at SEC, and the templates `top-market-cap` and `value` hold only US companies. Parameter
  `country`: another country's code, or `all` for no filter (as before).
- Run `klean update data` first: it downloads SEC's files again for the addresses (about 3 GB), then
  rebuilds. Until then no company has a country and the new templates find nothing; `klean doctor` says so.
- Existing projects keep their code: copy the two lines with `country` from a new project
  (`klean create-project NAME --template top-market-cap`).

## 0.0.69 — 2026-12-23

- US market caps: Berkshire has one again in 2016 (0.0.68 dropped it), and an ADS whose company split its
  shares keeps its size until the next annual report states the new ratio (Hutchmed, Zai Lab: were 10 times too large).

## 0.0.68 — 2026-12-23

- US market caps, what a check of 0.0.67's largest companies still showed. Run `klean update data` (reads the
  annual reports of some more foreign companies first), then your US backtests again:
  - counts that only repeat an earlier date, restated in a later document, are not used (Alibaba was 8 times too
    large from November 2019 to July 2020, Lucid in early 2022);
  - a filing whose count fits nothing is left out (Colliers, Ares, Knife River);
  - a company with every filing for years 1,000 times too large is recognized (Repay);
  - ADSs whose name doesn't say so and that file 10-K (Shire).

## 0.0.67 — 2026-12-23

- **US market caps: the errors 0.0.66 left. Run `klean update data`, then your US backtests again.** The
  first run reads about 3,000 annual reports from sec.gov (some 10 minutes, needs `SEC_USER_AGENT`).
  - **Foreign companies**: what trades in the US is often a depositary share (ADS) for several ordinary
    shares, and filings count the ordinary ones (TSMC 5 per ADS, LATAM 2,000). The ratio is now read from
    each annual report's cover page (`usa_lean/ads.py`), and the count divided by it. An ADS
    whose ratio isn't found gets no market cap.
  - **Filings 1,000 times off, many in a row** (Chesapeake Utilities, Repay): 0.0.66 only recognized
    single ones. All of a company's filings are now judged together, with its trading volume.
  - ETNs and ETFs no longer get the size of the bank or sponsor that issues them, and warrants
    ("WT") and depositary shares of preferred stock are no longer taken for common stock.

## 0.0.66 — 2026-12-23

- **US market caps corrected. Results of `top-market-cap` and `value` backtests made before this
  release are wrong**: run `klean update data`, then the backtests again. Four errors:
  - A quarterly report has two average share counts, the quarter's and the year to date's. They were
    added up, which doubled the market cap of about 1 in 10 large companies (Meta, Mastercard, Comcast, UPS).
    Now the quarter's is used.
  - A few filings give the count 1,000 or 1,000,000 times too large (YUM in 2016, Edison
    International and Carnival in 2020 and 2021), which put those companies at the top of the ranking.
    Such slips are recognized by comparing with the company's other filings.
  - A filing made just after a split often restates the count before it: the split was applied
    twice (Alphabet in 2022: 20 times too large for a quarter).
  - Gold, silver, crypto and commodity funds are recognized by their SEC name and treated like other
    ETFs. The rule before (neither equity nor revenue reported) also hid real companies: Buckeye Partners,
    Capital Clean Energy, and others such as KKR for a time.

## 0.0.65 — 2026-12-23

- **US strategies are plain QuantConnect code**: the same `main.py` (or `Main.cs`) runs in
  QuantConnect's cloud and in klean. New US projects have no helper file (`usa_models.py`,
  `UsaModels.cs`) any more; existing ones keep working.
  - LEAN's own fundamentals (`f.market_cap`, `f.valuation_ratios.earning_yield`,
    `f.financial_statements...`, `f.company_reference.company_id`) are filled from the SEC data by a
    LEAN plugin klean builds and sets, in backtests, optimizations and notebooks.
  - `set_benchmark("SPY")` works: `usa-lean hourly` (part of `klean update data`) downloads hourly
    bars since 2016 for 37 common ETFs from Alpaca; `--add ARKK,SMH` for more. `klean doctor`
    checks SPY's.
  - `start_date` / `end_date` parameters replace the dates of a plain `set_start_date` /
    `set_end_date` in US workspaces, and the GUI's forms list them.
  - `top-market-cap` sells dropped companies together with its purchases, as `value` does; it sold
    them a day earlier before.
- A US workspace can also be a LEAN CLI folder (`lean init`): new US projects have the `config.json` the
  LEAN CLI needs, so `lean cloud backtest NAME --push` runs them in the cloud, and `lean data download`
  writes into the same `data/`. Setup: "One folder for klean and the LEAN CLI" in `9-usa-data.md`.
- Docs: hourly data sources compared (Alpaca, Interactive Brokers, LEAN CLI) in `9-usa-data.md`.

## 0.0.64 — 2026-12-23

- US `value` template: 0.0.63's rule against commodity and crypto trusts (no stockholders' equity)
  also left out partnerships such as EPD and MPLX, which report partners' capital instead. Now only
  what reports neither equity nor revenue is left out. Create a new project to get it.

## 0.0.63 — 2026-12-23

- US `value` template: gold, silver and bitcoin trusts (GLD, IAU, SLV, IBIT) are no longer bought
  as cheap companies. They file with SEC, and their net income is the price gain; the strategy now
  leaves out whatever reports no stockholders' equity. Projects made with 0.0.62 keep the old
  `main.py`: create a new one.

## 0.0.62 — 2026-12-23

- New US strategy template `value` (Python and C#, the same results): every month, the 50 cheapest
  of the 500 largest US companies by SEC fundamentals, equal weight. Parameters `metric`
  (`earnings-yield`, `book-to-price`, `cash-flow-yield`, `sales-yield`), `holdings` and `largest`.
  `klean create-project NAME --template value`, or the GUI's New project form in a US workspace.

## 0.0.61 — 2026-12-22

- US fundamentals from SEC filings, point in time: revenue, net income and operating cash flow
  (last twelve months), equity (book value) and total assets (latest balance sheet). Values as
  first reported, known from the day after the filing, for at most 400 days.
  - `usa-lean sec` keeps them in `raw/sec/fundamentals.csv.gz` (the same download as the share
    counts; the next `usa-lean all` downloads SEC again to make it).
  - The universe files get five more columns; `usa_fundamentals(day)` in `usa_models.py` and
    `UsaModels.Fundamentals(day)` in C# read them (the existing readers are unchanged).
  - `usa-lean fundamentals TICKER`: a company's values with their periods and dates, to check
    against its filings.
  - The demo data has made-up fundamentals.

## 0.0.60 — 2026-12-22

- Faster US daily update (`klean update data` / `usa-lean all`), with the same output byte for byte:
  - The build about 1.7 times faster (on a fifth of the real data: 160 s → 92 s for a new
    day): raw bars parsed without `csv.DictReader`; a zip whose text hasn't changed (delisted
    tickers, past days' market caps) is not compressed again (`.build-cache/zips.json`); the
    zips that changed are compressed by several threads; SEC counts looked up once per filing
    instead of once per row.
  - Tickers added to the download list (new listings, `add-symbols`) are fetched with one
    request per 400 tickers over all months on disk, and only months that got bars are rewritten
    (was: every month re-read and rewritten, about 2.5 s each, 131 months).

## 0.0.59 — 2026-12-22

- **klean knows markets.** `klean init DIR --market usa` makes a US workspace (a `klean.json`
  without a market is "usa" when it holds usa_lean's data, so existing US workspaces need nothing).
  In a US workspace:
  - `klean install data --root ~/usa-data` / `--demo` install usa_lean's data or its synthetic
    demo; `klean update data` runs `usa-lean all` (Alpaca, SEC every two weeks, build), then
    installs; `klean schedule install` runs it at 18:30 New York time on weekdays.
  - `klean create-project`: US `buy-hold` (SPY), `top-market-cap` and `empty` templates in Python
    and C#, with usa_lean's helpers copied next to them: `usa_models.py` gains `set_period`;
    new `UsaModels.cs` (`SetPeriod`, `Benchmark`, `MarketCaps`) and the C# example
    `UsaTopMarketCapAlgorithm.cs` (same result as the Python one).
  - `klean doctor`, `status data`, `status models`, the research notebook and the GUI show the US
    data and helpers; the benchmark of a US run is named (SPY).
  - KRX-only commands (`live`, `update members`) say so.
- Demo banners no longer mention Korea (they also appear in US demo workspaces).

## 0.0.58 — 2026-12-22

- **KRX benchmark one day ahead (affects Alpha, Beta and the other benchmark statistics of every
  KRX backtest so far).** `krx_benchmark` (Python) and `KrxIndex.Benchmark` (C#) returned a day's
  close from midnight on, while LEAN values a daily portfolio at midnight with the day before's
  closes. Now a close counts from 15:30 Seoul time. Returns, drawdowns and trades are unchanged; on
  synthetic data Beta went from about 0 to about 0.4, as built.
- US: `usa_benchmark("SPY")`, the same for US data (`set_benchmark("SPY")` alone asks LEAN for
  hourly data usa_lean doesn't have: Alpha and Beta 0). `usa_market_caps(day)` reads a day's market
  caps; `usa_top_market_cap` now selects with LEAN's coarse universe and reads them once a month:
  seconds instead of 27 minutes for 2017-2025.

## 0.0.57 — 2026-12-22

- US market caps: an older security whose ticker another company holds today took that company's
  name and SEC match (the old Paramount, PARA.1, had Parabolic Technologies' market cap). Older
  securities now take only their own names.
- Partnerships' units (`LimitedPartnersCapitalAccountUnitsOutstanding`: Magellan, Energy Transfer)
  count as shares. Needs `usa-lean sec --force` once.

## 0.0.56 — 2026-12-22

- US market caps: 0.0.55's name check for companies found by ticker only rejected GE (General
  Electric), Charles Schwab, D.R. Horton and others that SEC names surname-first. Names now need a
  distinctive word in common, or initials. Counts are used for 400 days after their filing (was
  450 after their as-of date), which closes the yearly gaps of annual filers (Visa's float, SHOP, TSM).

## 0.0.55 — 2026-12-22

From the first real run (65% of trading volume with a market cap; 92% of stocks' volume, the rest
being ETFs, which have none):
- **Delisted stocks found by name**: `usa-lean add-names FILE` (QuoteMedia's ticker list) and every
  saved Alpaca asset list give names to delisted tickers (TWTR, ATVI, PXD, ...), which SEC no longer
  lists by ticker.
- **Companies that moved into a new holding company** (Exxon 2026, Disney 2019, Broadcom 2018,
  BlackRock 2024) keep their history: the predecessor's counts fill the days before the new one's.
  Names are compared ignoring spaces.
- **Public float** as the last resort for companies that report shares only per class (Visa,
  Berkshire). Needs `usa-lean sec --force` once, to extract it.
- A company found only by ticker must share the first word of the security's name: VXX, an ETN, had
  Barclays Bank's market cap.

## 0.0.54 — 2026-12-22

- **US market caps from SEC EDGAR** (phase 2). `usa-lean sec` downloads SEC's bulk company facts
  and submissions (needs `SEC_USER_AGENT="Your Name you@example.com"`, as SEC asks) and keeps the
  shares outstanding of every filing. The build matches securities to companies by ticker and name,
  uses each count from the day after its filing (no look-ahead), adjusts it for later splits, and
  writes `equity/usa/universe/yyyyMMdd.zip` with `market_cap` and `shares`.
- `examples/python/usa_models.py` (`UsaUniverseData`) and `usa_top_market_cap/main.py`: the 20
  largest US companies, monthly. The synthetic demo has SEC data too; the end-to-end test trades
  on its market caps.
- `all` refreshes the SEC data every two weeks when `SEC_USER_AGENT` is set.

## 0.0.53 — 2026-12-22

- `usa-lean bars` after 20:00 New York time stopped with Alpaca's 403 "subscription does not
  permit querying recent SIP data": today's date was sent as the end, which Alpaca reads as the
  end of the day. It is now sent as 16 minutes ago; the 403 no longer blames the keys.
- An interrupted run adding new tickers to months on disk resumes where it stopped: a month that
  already has bars of the new tickers is skipped.

## 0.0.52 — 2026-12-22

- **US: delisted stocks were missing.** Alpaca's asset list keeps a delisted stock only under a
  placeholder symbol (a CUSIP), so the download never asked for its ticker: about 6,700 tickers
  QuoteMedia has since 2016 (AES, AvalonBay, American Woodmark, ...) had no bars at all. Now
  every ticker named in a corporate action (the acquired company of a merger, a spin-off's
  source, ...) is downloaded too, and `usa-lean add-symbols FILE` adds a list of your own (such
  as `reports/quotemedia-missing.csv`). When the list grows, `bars` (and `all`) fetch the new
  tickers for every month already on disk; `bars/symbols.txt` records what was asked.

## 0.0.51 — 2026-12-22

- A split made together with a rename (KTRA → HURA 1-for-35, FIXX → QTTB, INPX → XTIA) was
  dropped: Alpaca files it under either ticker, dated on the new ticker's first day, which fell
  outside both tickers' date ranges. Found by `compare-quotemedia`.

## 0.0.50 — 2026-12-22

- `usa-lean compare-quotemedia QUOTEMEDIA_PRICES.csv`: checks the US build against your own
  QuoteMedia files where both have data. Month-to-month adjusted returns of every security (with
  renames followed), months whose raw prices disagree counted apart, and QuoteMedia tickers with
  no security here. Reports in `reports/`; see docs/dev/9-usa-data.md.

## 0.0.49 — 2026-12-22

- **Spin-offs adjust US prices.** From Alpaca's `spin_offs` records (recent years: FNF → FG,
  DuPont → Qnity): a price factor with the new shares' value at the new ticker's first close.
  Older spin-offs Alpaca lists as reverse splits with made-up ratios (Delphi → Aptiv, EQT →
  Equitrans, DuPont → Corteva, Arconic → Alcoa): a reverse split the price doesn't confirm, on a
  day the price fell 3-70%, is now taken as a spin-off, factor close / close before. Before, a
  backtest holding DLPH through 2017-12-05 lost 46% that holders didn't lose.

## 0.0.48 — 2026-12-22

- A split of 5x or more is looked for up to 10 trading days after Alpaca's ex date (5 before):
  BURU's 1-for-40 in 2026 showed 7 days late, after a stale price, and was skipped.
- Of the other splits the first real build skipped, most should stay skipped: prices that never
  moved (stale bars, or history Alpaca already adjusted), units of SPACs that stopped trading, and
  **spin-offs Alpaca lists as splits** (DuPont/Corteva, Delphi/Aptiv, EQT/Equitrans, ...). Those
  spin-offs still need a price adjustment: next, from Alpaca's `spin_offs` records.

## 0.0.47 — 2026-12-22

From the first real US download (3,561 renames, 110 splits that didn't match the prices):
- **Renames are placed by the bars.** When an acquirer takes over its target's ticker on the
  rename date (New Media → GCI, Gardner Denver → IR, Cott → PRMW), the ticker's earlier bars stay
  the target's, a separate security; when a new company takes the old ticker right after (CECO,
  JAMF), its bars are a separate security too. Renames Alpaca dates weeks late (CBS → VIAC) are
  found by the new ticker's first bar. Before, both cases left one ticker's history as one company.
- **Splits are applied on the day the price moves** by about the split ratio (from 3 trading days
  before to 5 after Alpaca's ex date) and skipped when it never does (ASTI's 5000:1 in 2022 with
  an unchanged price). `factor_events.csv` says `yes`, `moved` or `skipped`; the build log counts them.
- A stray security of fewer than 3 bars that no longer trades is left out.

## 0.0.46 — 2026-12-22

- `usa-lean bars` no longer asks Alpaca for its CUSIP-like placeholder assets (contingent value
  rights, escrow shares such as `003CVR016`): they never traded, and finding each one in a batch
  cost a few requests in the first real download. Symbols Alpaca refuses are remembered in
  `raw/alpaca/rejected-symbols.txt` and not asked again.

## 0.0.45 — 2026-12-22

- **US stocks and ETFs (early): `usa-lean`**, a second data pipeline beside `krx-lean`, phase 1 of
  the US plan ([docs/dev/9-usa-data.md](docs/dev/9-usa-data.md)). It downloads daily bars of
  every listed and delisted US ticker since 2016, corporate actions and the asset list from
  Alpaca's market data API (a free account's **paper** keys, `ALPACA_PAPER_KEY_ID` /
  `ALPACA_PAPER_SECRET_KEY`), and builds them in **LEAN's own US equity format**: daily zips per
  ticker, map files (renames such as FB → META, delistings, tickers used again by another
  company), factor files (splits, cash dividends) and coarse universe files. Plain LEAN reads
  them: `add_equity("SPY")`, `add_universe(...)` by price and dollar volume, LEAN's US fees.
  `usa-lean check` tests what the account gets before the first download; `usa-lean all` is the
  download and the daily update; `usa-lean lean-install` copies the result into a LEAN data
  folder (e.g. a klean workspace's). `usa-lean demo` builds synthetic US demo data without an
  account.
- klean itself doesn't know about markets yet (templates and models are KRX's); a plain US
  algorithm already runs with `klean backtest`. Next: fundamentals from SEC EDGAR.
- The end-to-end test runs a plain LEAN backtest on the US demo data and checks the rename, both
  splits, dividends, the delisting and the coarse universe.

## 0.0.44 — 2026-12-22

- Index members no longer need a KRX login once KRX opens its statistics screens to everyone, which
  its notice says happens on 2026-12-25 (the same day it deletes the member accounts of people who
  never bought a data product). `krx-members` asks without a login first and logs in only when
  the site answers LOGOUT and `KRX_ID` / `KRX_PW` are set. Without a login on a members-only site
  `klean update data` skips the members with a note instead of failing, and `klean update
  members` says what to do.
- `klean update data` fetches the last month of members for everyone, not only with a login.

## 0.0.43 — 2026-12-21

- `krx-members` asks data.krx.co.kr again after a timeout, a dropped connection or a 5xx answer
  (after 10, 30, 90 and 270 seconds) instead of stopping: the site stalled once after about 600
  requests in the first real download.
- It downloads both indices day by day (it used to do all of KOSPI 200 first), so a run that stops
  early leaves KOSPI 100 members for the same days.

## 0.0.42 — 2026-12-21

- **Index members**: which stocks were in the KOSPI 200 and the KOSPI 100 on each trading day since
  2014-05-02, from KRX's data site (data.krx.co.kr), which needs a free member login: `KRX_ID` and
  `KRX_PW` in `~/.config/krx-lean.env`. `klean update members` downloads them (the first time
  about two hours, one request a second; resumable), rebuilds and installs; `klean update data`
  then keeps the last month up to date. `krx-lean krx-members` is the pipeline command.
- The daily universe files get an 8th column, `indices` (`kospi100;kospi200`), and the models read
  it: `in_index(row, "kospi100")` in Python, `row.InIndex("kospi100")` in C#. A strategy can trade
  an index's members as they were that day (no survivorship bias) instead of the largest stocks
  by market cap. Files and models from before 0.0.42 still work together (a missing column is
  empty); projects need `klean update models NAME` for `in_index`.
- The synthetic demo data has made-up members (KOSPI 200 = the 20 largest, KOSPI 100 = the 10
  largest, rechosen every June and December), so members universes can be tried without a login.

## 0.0.41 — 2026-12-20

- **KIWOOM-PAPER**: a second broker for real 모의투자 accounts, Kiwoom Securities, through its REST
  API (`mockapi.kiwoom.com` only; klean never connects to Kiwoom's real-trading server).
  `klean live deploy NAME --broker kiwoom-paper` works like KIS-PAPER: the account's cash and
  holdings, orders in KRX's pre-open auction, the previous day's prices from Kiwoom, fills read on
  the next run, one strategy per account, the same pre-open schedule. Keys `KIWOOM_PAPER_APP_KEY`
  and `KIWOOM_PAPER_SECRET_KEY` in `~/.config/krx-lean.env` (no account number: the key says which).
- `klean live kiwoom-check` checks the keys (token, account, cash, prices, today's orders);
  `--order` also sends one 모의투자 order that can't fill, reads it back and cancels it.
- Requests to Kiwoom send a browser-like User-Agent: Kiwoom's web firewall refuses Python's default
  one with an HTML "400 Bad Request".
- The GUI's Live page offers KIWOOM-PAPER when its keys are set; `klean live status`, the pre-open
  notes and warnings name the broker.
- Inside: one brokerage for both brokers in the LEAN plugin (`BrokerPaperBrokerage`, with a KIS and a
  Kiwoom client); the run config says `krx-broker` instead of `krx-kis-prices`.
- `kiwoom-check --order` sends its test order only on weekdays 08:00–15:30 KST (Kiwoom refuses
  orders on other days with RC4010); Kiwoom's `(RC4010:…)` style of message code is read too.

## 0.0.40 — 2026-12-10

- `klean gui`'s start-up message names the computer's address ("… on 192.168.1.24") and words the
  SSH tunnel line more plainly. Without an SSH session the address is the computer's network
  address instead of its name.

## 0.0.39 — 2026-12-09

- `klean gui` prints the SSH tunnel command for opening the page from another computer. Research's
  JupyterLab now runs on the page's port + 1 when free, so one command forwards both.

## 0.0.38 — 2026-12-07

- `klean schedule status`: "last run" is the last run that did something (traded a day, or failed),
  not the evening's second pre-open slot that only skipped.
- Workspace dashboard: *New project* comes first, above *Projects*, as a box that unfolds (folded
  once the workspace has projects, open in an empty one).

## 0.0.37 — 2026-11-27

- Fix: an edit made in Research right before switching to another dashboard or project could be
  lost (seen once in CI): the autosave extension starts saving when JupyterLab loses focus, but
  the page was replaced at once, which could cut the save off. Leaving Research now takes focus
  out of JupyterLab and waits a moment for the save before switching.

## 0.0.36 — 2026-11-27

- `klean live status`: once the pre-open run is scheduled, a KIS-PAPER deployment's "missed" note
  says so ("it trades from the next one") instead of still asking to schedule it; a deployment with
  no trading day yet shows "—" in the "to" column (it showed the day before its first).

## 0.0.35 — 2026-11-27

A KIS-PAPER deployment trades only when `klean live run` runs in KRX's pre-open auction
(08:30–08:59 KST). Without that schedule it waited silently, shown as "waiting for data":
- **`klean live status`** has a broker column; KIS-PAPER deployments say "waiting for the pre-open
  run" with the next pre-open in KST and your local time, and **"missed N pre-open runs"** when a
  trading day's pre-open passed without a run. The Live page shows the same, and a "Not scheduled"
  warning while no pre-open run is in the crontab.
- **`klean live deploy --broker kis-paper`** checks the crontab and warns with the exact line to add.
- **`klean schedule install | status | remove`**: the daily data update and the KIS-PAPER pre-open run
  in your crontab, at the right times for your time zone (both daylight-saving hours). It keeps
  lines you wrote (a data update you scheduled yourself stays), saves the old crontab first, logs
  to `.klean/logs/`; `status` shows next and last runs and whether cron is running.

## 0.0.34 — 2026-11-26

- Starting cash is ₩100,000,000 everywhere by default: the top-market-cap template and example
  (Python and C#) started with ₩1,000,000,000; the other templates and live deployments already
  used ₩100,000,000. Existing projects keep the cash in their own `main.py` / `Main.cs`.

## 0.0.33 — 2026-11-26

Backtest dashboard:
- The left column reads top to bottom: *New backtest*, *Backtest runs*, *New optimization*,
  *Optimization runs* (always shown).
- Deleting or renaming a run refreshes the runs list and the right column at once (deleting the
  run shown by default left the page unchanged).
- The Equity chart names the run's own benchmark instead of always "KOSPI 200": klean finds it from
  the benchmark's values (an index, or a stock named in the code or parameters), so a strategy
  that picks KOSDAQ at run time shows KOSDAQ; "Benchmark" if it can't tell.
- The Drawdown chart says the maximum drawdown, its date, the peak before it and when (or whether)
  it recovered.

## 0.0.32 — 2026-11-26

- The GUI uses the krx-lean site's icon (pinjoy99.github.io/krx-lean): in the browser tab and
  next to "klean" in the top bar.

## 0.0.31 — 2026-11-26

- `krx_benchmark("005930")` / `KrxIndex.Benchmark("005930")` with no data for that stock said only
  "no 005930 index data"; for a code it now names both places it looked (the index file and the
  stock's daily file) and how to get the data. Codes with letters (`0041B0`) count as codes.
  (A project whose models copy predates 0.0.30 shows the old index-only error:
  `klean update models NAME`.)

## 0.0.30 — 2026-11-26

- **A stock or ETF as the benchmark:** `krx_benchmark("005930")` / `KrxIndex.Benchmark("005930")`,
  its daily closes adjusted for splits and dividends exactly as LEAN adjusts prices (checked
  against LEAN over a split and dividends; Python and C# identical). Indices as before.
  `set_benchmark("005930")` gives no benchmark (LEAN makes a bare ticker a US stock and asks for
  hourly data): the docs say so. The KRX models changed: `klean update models NAME` (or `--all`)
  for existing projects (a live deployment needs the current models).

## 0.0.29 — 2026-11-25

- **One browser tab at a time per project's Research.** With a project's Research open in two
  tabs, JupyterLab gave the second an empty layout, both tabs edited their own copies of the same
  files, and saving from both ended in "File Changed: overwrite or revert?" (one side's edits
  lost). Now opening it in another tab, or with *Open in a new tab*, moves it there: the first
  tab saves, unloads JupyterLab and shows "open in another klean tab" with *Use it here*.

## 0.0.28 — 2026-11-25

- **Edits in Research are saved when you click away.** JupyterLab saved files only every 2
  minutes, so a backtest started right after editing `main.py` could run the old code, and
  clicking a top-bar tab (*Backtest*, *Live*, another project) replaced JupyterLab's frame and
  dropped the unsaved edit. klean now installs the JupyterLab extension
  `jupyterlab-autosave-on-focus-change` 0.4.1 (BSD-3) with JupyterLab: a file is saved as soon as
  it loses focus, also to klean's page. Existing environments get it the next time Research
  starts. It can be turned off in JupyterLab's settings.
- Pages open faster: the top bar's project list comes from a small `/api/projects` (it used to
  load the whole Workspace summary, setup check included, before every page) and loads beside the
  page, not before it.

## 0.0.27 — 2026-11-25

- Fix (0.0.26): two klean processes starting at the same moment could each conclude that file
  locks don't work in a folder (they checked with one shared probe file) and then run without
  the lock. Each process now checks with its own file, and only an "unsupported" error counts.
  Found by CI on Ubuntu; a test now races eight processes through the check.
- "waiting for …" / "skipped, already being run by …" messages name the other process (its pid)
  even when it has only just taken the lock.

## 0.0.26 — 2026-11-25

klean processes (the GUI, schedules, the command line) no longer collide when they run at the
same time:

- **Live runs:** one run at a time per deployment. A second `klean live run`, `klean update data`
  or GUI run skips it ("already being run by pid …"), and the days to process are worked out
  inside the lock: no trading day processed twice, **no KIS-PAPER order sent twice**. *Stop*
  during a run stops it after the day in progress.
- **One KIS 모의투자 account, one strategy, in all your klean workspaces:** deploying checks and
  claims the account in one step (`~/.klean/kis-accounts.json`); *Stop* releases it. Existing
  KIS-PAPER deployments are claimed on their next run.
- **Data updates** replace each file in one step (a run reading it sees the old file or the new
  one, never part of one) and wait for a live trading day in progress; two updates never overlap.
- **pip** installs into the shared Python environment one at a time, and `requirements.txt` is
  skipped when nothing changed (backtests start faster).
- **The live plugin** is built once when two runs need it, and replaced in one step.
- Locks are released by the system when a process ends, even after a crash; klean warns if the
  workspace is on a drive without file locks.

## 0.0.25 — 2026-11-24

- **Parameters found in the strategy's code.** The Backtest dashboard's *New backtest* form lists
  the parameters the strategy reads (`get_parameter("name", default)` / `GetParameter`, and
  `set_period` / `SetPeriod` as `start_date` / `end_date`) with their defaults; only the values
  you change are sent. *New optimization* starts with one row per numeric parameter at its
  default (min = max) and a step to widen it. Python is read with its syntax tree (defaults such
  as `str(self.HOLDINGS)` resolve), C# with patterns; the KRX models file is left out.

## 0.0.24 — 2026-11-24

- **One JupyterLab layout per project.** Each project opens in its own layout (open files, tabs,
  splits), kept in the project as `.jupyter/layout.json` with paths relative to the project: it
  survives a rename, travels with a copied folder, and is left out of git (its own `.gitignore`),
  run snapshots and live deployments. Saved when you switch project or dashboard, every minute,
  and when JupyterLab stops; `klean research P` uses it too. Before, projects shared one layout
  after their first opening.
- Research bar: *Reset layout* (the strategy and `research.ipynb` side by side again) and *Shut
  down kernels* (this project's notebook kernels, with how many are running).
- JupyterLab stops a kernel after an hour idle with no notebook open on it (each holds LEAN in
  memory; closing a tab doesn't stop its kernel). Layouts are stored per klean workspace.
- **Top bar:** *Workspace*, a **project switcher** and the project's **Research · Backtest ·
  Live** on every dashboard. Choosing another project keeps the dashboard; the Workspace page
  shows the last project used. The per-page Research/Backtest/Live buttons and the Research
  page's notebook list are gone; *Open JupyterLab (all files)* on the Workspace page opens the
  whole workspace. The top bar wraps on narrow windows.

## 0.0.23 — 2026-11-24

- **New project in the GUI:** the Workspace dashboard has a *New project* box (name, language,
  template → *Create project*). It runs `klean create-project`, then opens the new project's
  Research dashboard with the strategy (`main.py`, or `Main.cs` in C#) and `research.ipynb`
  side by side in JupyterLab.
- `klean create-project` also writes the starter research notebook, `research.ipynb` (before,
  `klean research` wrote it the first time). Older projects still get one from `klean research`.
- Project names must stay inside the workspace (no `..`, absolute paths, hidden folders, or
  `data` / `storage`).
- The Research dashboard opens a project's notebook by its path in the workspace.

## 0.0.22 — 2026-11-23

Documentation for the current scope: research and paper trading, no real-money orders.

- README (English and Korean), the beginner's guide (both languages), the users and developers
  tracks, CONTRIBUTING and SECURITY describe daily paper trading (klean's paper broker or a KIS
  모의투자 account) as in scope and real-money trading as out of scope; the guide's FAQ no
  longer says nothing connects to a broker.
- Users: KIS-PAPER keys next to the other keys, a `~/bin/klean-kis-paper` script and cron line
  for the pre-open schedule, and why `klean update data` skips KIS-PAPER deployments; a
  troubleshooting table for live paper trading.
- Developers: how a live session runs, succeeds or rolls back (6. klean internals); the plugin
  in the architecture; the roadmap's live items; a KIS-PAPER step in the release checklist.

## 0.0.21 — 2026-11-23

- **KIS-PAPER broker** for live deployments: `klean live deploy NAME --broker kis-paper` sends
  the strategy's orders to a **Korea Investment 모의투자 (paper trading) account**; klean
  connects only to KIS's 모의투자 server and has no real-money mode. Keys in
  `~/.config/krx-lean.env`: `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT`;
  `klean live kis-check` tests them. Runs happen in KRX's pre-open auction (08:30–08:59 KST): the
  strategy sees the previous trading day's prices from KIS (universe strategies: the latest KRX
  universe file), its market orders fill at the open, and the next run reads the fills back.
  Tokens are cached in `~/.klean/`. `klean live run --now` for trying it in market hours.
- One 모의투자 account, one strategy: a second running deployment on the same account is refused
  (a strategy treats the whole account as its own).
- Live dashboard: a broker choice when deploying, and a broker badge on every deployment.
- `tests/fake_kis.py`: a simulated KIS 모의투자 server; the end-to-end check runs the
  top-market-cap universe through it. A test fails if klean's code ever contains a KIS
  real-trading server address or real-account order id.
- `klean … | head` or `| grep -q` no longer ends with a broken-pipe error.
- Docs: klean and krx-lean place no real-money orders and are not investment advice.
- Not yet checked against KIS itself: the API facts come from KIS's official sample code
  (github.com/koreainvestment/open-trading-api); `klean live kis-check` is the first real test.

## 0.0.19 — 2026-11-23

- Live dashboard: "starting cash" showed the current cash; negative amounts read "−₩69,000"
  (was "₩-69,000") everywhere in the GUI.

## 0.0.18 — 2026-11-23

- `klean live deploy` refuses a project whose KRX models copy isn't current (live runs need
  the universe reader of 0.0.17): `klean update models NAME` first, or `--models-as-is`.
- A live day counts as done only when the strategy got that day's data; otherwise (an error, or
  no data within 3 minutes, down from 10) the account is restored and the day is retried on the
  next run. Before, a project with old models waited 10 minutes per day and recorded the days as
  done without trading.
- Docs: running the daily update from Windows Task Scheduler; times for KST, US Eastern, UTC.

## 0.0.17 — 2026-11-23

- **Live paper trading in LEAN's live mode** replaces 0.0.15's forward tests:
  `klean live deploy | run | status | stop`, and `klean update data` lets every running
  deployment trade the new days. The strategy runs unchanged (live mode ignores its dates);
  orders fill at the next trading day's open through klean's paper broker. Universe
  strategies work (the KRX universe reader takes the run's day from `KRX_SESSION_DATE`).
- **Live dashboard**: new paper deployment (parameters from a backtest, starting cash), the
  deployments, and for the selected one its account, equity vs KOSPI 200, positions, waiting
  orders, fills and daily runs with LEAN's console output; *Trade new days*, *Stop*.
- `set_period` stays, optional: it lets `start_date` / `end_date` parameters move a backtest.
- C# projects: `live/` is kept out of the build and klean's plugin isn't referenced (older
  project files are updated automatically).
- Checked: buy-and-hold fills match a backtest of the same days; the top-market-cap universe
  trades identically in C# and Python in live mode.

## 0.0.16 — 2026-11-23

Groundwork for live paper trading in LEAN's own live mode (commands and GUI follow).

- **klean's LEAN plugin** (`klean/plugin`, built into the LEAN build as `QuantConnect.Krx.dll`
  when first needed): `KrxDailyDataQueue` feeds one trading day of KRX bars per run;
  `KrxPaperBrokerage` keeps a paper account in `ledger.json` and fills the orders of one day
  at the next trading day's open, with KRX commission, sell tax (by settlement date) and
  slippage in ticks, before the strategy runs; each run ends by itself.
- `klean/live.py`: deployments (frozen code + paper account) and the daily runs, one LEAN
  process per trading day, catching up missed days in order.
- Checked: buy-and-hold on the demo data over three trading days fills the same shares at the
  same price as a backtest of those days. The live commission is on the traded value; the
  backtest's KRX fee model uses the previous close (₩260 apart on a ₩90M buy).

## 0.0.15 — 2026-11-23

- **Forward tests (Live dashboard, `klean live`)**: paper trading on daily data. A forward test
  freezes the project's code and parameters; after each `klean update data` it runs that code
  from its start date to the latest data with the same fees, taxes and slippage as a backtest,
  so its results are out of sample. Start one from the Live dashboard (parameters from a
  backtest) or `klean live start`; `status`, `refresh`, `stop`. A start date on days the data
  already had is labeled *backdated*. No broker, no money.
- **`set_period(self, "2011-01-01", "2026-09-30")`** (C#: `KrxModels.SetPeriod`) in the KRX
  models: the backtest period, which the `start_date` / `end_date` parameters can move. The
  templates and examples use it; forward tests need it. Existing projects: `klean update models
  NAME`, then replace `set_start_date` / `set_end_date` with `set_period`.
- Workspace dashboard: live runs per project and the last one. Live dashboard: start form,
  forward tests, the selected one's refresh history and results.

## 0.0.14 — 2026-11-23

`klean gui` is organized as four dashboards (Workspace, Research, Backtest, Live).

- **Workspace** (landing page): projects with their backtests and live runs on the left; KRX
  data, setup check and settings on the right. A project's name opens its Research.
- **Backtest**: forms, runs and optimizations on the left; the selected run (the latest by
  default), an optimization or a comparison of the ticked runs on the right. Choosing another
  run redraws only the right column, so a running backtest and the forms stay as they are; a
  finished backtest is selected automatically.
- **Research** and **Backtest** have a title bar with the project and links between the
  dashboards. **Live** is a placeholder until forward tests arrive.
- Addresses from earlier versions (`#/project/…`, `#/run/…`, `#/optimization/…`, `#/compare?…`)
  lead to the new dashboards.

## 0.0.13 — 2026-11-22

- **Research tab in `klean gui`:** JupyterLab for the whole workspace inside the page, with LEAN
  loaded in every notebook. Pick a project's `research.ipynb` at the top (or *Open … in
  Research* on a project page); notebooks run in their project's folder, so its `krx_models`
  imports. Files, code editor and terminal are JupyterLab's own. Started on first use
  (installing JupyterLab once), stopped with the GUI, also when its terminal is closed.
- The browser check runs a notebook cell in the Research tab on the LEAN kernel.
- Fix: `klean gui` could hang at start on macOS: Python's web server looks up a host name for
  127.0.0.1 (reverse DNS), which stalled there. klean's server skips that lookup.

## 0.0.12 — 2026-11-22

First step of the GUI and research upgrade (the page looks the same; the work is underneath).

- **Charts on uPlot:** zoom by dragging (double-click resets), values at the cursor in the
  legend (the latest ones otherwise), log scale for equity curves; the optimization chart marks
  the tested parameter values. uPlot 1.6.32 (MIT) is copied into `klean/static/vendor/` (no CDN).
- The page is split into modules (`klean/static/js/`: router, one module per page, charts,
  helpers) and has a Content-Security-Policy that allows only its own scripts.
- **Browser check** (`tests/gui-browser.py`, Playwright) in CI after the end-to-end check: every
  page in light and dark mode without console errors, chart zoom and legend, compare, a backtest
  started from the page.
- Checked for the next steps: JupyterLab started at the workspace folder can be embedded in the
  GUI page (LEAN kernel, the project's `krx_models` importable).

## 0.0.11 — 2026-11-13

- `klean install python` creates the environment with `uv venv --seed` instead of
  `python -m venv`, whose ensurepip step failed on some machines without saying why. An
  environment left half-made by an earlier attempt is replaced; any other existing folder is
  left alone. `klean --help` has the same layout on Python 3.10 as on 3.11+.
- Projects: **`klean create-project`** and **`klean delete-project`** (one command each, as in
  lean's `create-project` alias). 0.0.10's `create project` / `delete project` and the older
  `project-create` / `project-delete` still work, unlisted.

## 0.0.10 — 2026-11-13

- **Commands read `klean <verb> <noun>`:** `install lean | python | data`, `update data | lean |
  models | klean | all`, `status data | lean | models | all`, `create project`, `delete project`.
  `klean --help` groups them (setup, keeping up to date, projects and runs) and lists
  `--timeout` / `--detach`.
- New: **`klean update klean`** (git pull of the krx-lean clone; reinstalls if `pyproject.toml`
  changed), **`klean update all`** (klean, then LEAN only if krx-lean now uses another commit,
  then data, then a models check; the steps after the pull run with the new code) and
  **`klean status all`**.
- The 0.0.9 names (`install-lean`, `install-python`, `data install|status`, `project-create`,
  `project-delete`, `lean status|update`, `models status|update`, bare `update`) still work but
  are no longer listed in `--help`. All docs use the new names.

## 0.0.9 — 2026-11-11

- **KOSDAQ** is in scope. `krx-lean all` / `klean update` also download KOSDAQ prices and the
  KOSDAQ index family when the KRX key has those services (코스닥 일별매매정보, KOSDAQ 시리즈
  일별시세정보; 코스닥 종목기본정보 for `krx-info`), and skip them with a warning when it doesn't.
  Yahoo cross-checks use `.KQ`. Benchmarks `kosdaq`, `kosdaq150`.
- A security's market is the endpoint its data came from (`KOSPI` / `KOSDAQ` / `ETF`), not KRX's
  `MKT_NM`, which also carries segment names such as "KOSDAQ GLOBAL".
- `top-market-cap` example and template: parameter `market` = `KOSPI` (default), `KOSDAQ` or `ALL`.
- Demo data: 6 KOSDAQ-like stocks and synthetic KOSDAQ / KOSDAQ 150 indices (the KOSPI and ETF
  demo series are unchanged). `krx-index --sample`.
- Checked: KRX's sample data in the real formats (KOSDAQ index levels match the published ones);
  the end-to-end check runs a KOSDAQ strategy with slippage, identical in C# and Python.
  **Not yet checked:** a full real KOSDAQ download against `verify`; the pre-2023 KOSDAQ tick
  table against a primary source.

## 0.0.8 — 2026-11-11

- **Faster daily update:** builds are reproducible byte for byte (fixed zip timestamps, unchanged
  files not rewritten) and data installs copy only files that changed.
- **`klean backtest --detach`** runs in the background; foreground runs show elapsed time; a
  running run is shown as "running" by `klean logs` and the GUI; Ctrl+C stops LEAN too.
- **GUI:** start an optimization from the project page, start JupyterLab for a project, rename
  and delete runs.
- **macOS (Apple Silicon), experimental:** the end-to-end check passes in CI (LEAN build,
  C# = Python, report, notebook); install steps in docs/user/1-install.md. Not hand-tested.
- **Project files:** CONTRIBUTING.md, SECURITY.md, issue and pull-request templates.
- **Korean:** beginner page (docs/ko/, linked from the English page) and README.ko.md.
- CI also runs on macOS; tests no longer assume unresolved temp paths or a case-sensitive file
  system.

## 0.0.7 — 2026-11-10

- Slippage stays off by default, and that is now visible: `klean backtest` prints
  `slippage: off … Switch it on with --parameter slippage_ticks 1` (or the ticks used) for
  strategies that read the parameter; the first-backtest guide, the strategies page, the README
  and the beginner page say how to switch it on.

## 0.0.6 — 2026-11-10

- **Slippage model** (`KrxSlippageModel`, C# and Python, identical results): each fill is N KRX
  ticks per share worse than the bar's price. Off by default (results unchanged); the templates
  and the example read the parameter `slippage_ticks`
  (`klean backtest P --parameter slippage_ticks 1`). `krx_initialize(..., slippage_ticks=N)`;
  new C# helper `KrxModels.Initialize(security, boards, commissionRate, slippageTicks)`.
- **`klean update`**: the daily routine in one command (keys from `~/.config/krx-lean.env`,
  `krx-lean all`, install into the workspace). The workspace remembers its data root.
- **`klean models status | update`**: projects keep their own copy of the KRX models; `klean
  backtest`, `doctor` and the GUI now say when a copy differs from the current models, and
  `models update` replaces it (the old copy is kept as `.bak`).
- The end-to-end check covers slippage (C# = Python) and the models commands. 7 new tests.

## 0.0.5 — 2026-11-10

Security and robustness fixes, and continuous integration.

- **API keys no longer appear in error messages.** data.go.kr takes its key in the URL, and
  connection errors quoted that URL: a failed `dividends` / `rights` download could print the
  key. Errors and logs are now redacted (`serviceKey=***`). If you shared such a log, reissue
  the data.go.kr key.
- `klean data install lean.zip` refuses zip entries that would be written outside the workspace.
- Run folders are unique even when two runs start in the same second (`…-2`).
- `klean backtest --timeout SECONDS` and `klean optimize --timeout SECONDS` stop LEAN after that
  long; the run is reported as failed.
- **CI** on GitHub Actions: lint and unit tests on Ubuntu 22.04 / 24.04 (Python 3.10, 3.12,
  3.13), and `tests/e2e-demo.sh`, an end-to-end check on the synthetic demo data (LEAN build,
  C# = Python parity, failure detection, optimize, report, research notebook).
- Tests: 37 pipeline + 39 klean.

## 0.0.4 — 2026-11-08

- `klean research`: JupyterLab no longer shows "news" and "new version" pop-ups or contacts
  jupyter.org for them; starter notebooks have cell ids (no nbformat warning).
- Docs revised throughout for 0.0.3–0.0.4: research in the README, the users track (install,
  workspace layout, strategies, tools, troubleshooting), the developers track (architecture,
  LEAN build versions, manual notebook steps, klean internals, a verification record on the
  demo data, roadmap) and the beginner page (a "notebook" step with a screenshot).

## 0.0.3 — 2026-11-08

- **`klean research PROJECT`**: JupyterLab with LEAN's `QuantBook` on the workspace's data, like
  `lean research` without Docker. Uses LEAN's own `start.py` from the source build; installs
  JupyterLab 4.5.1, ipykernel, clr-loader 0.2.9 and matplotlib into the Python 3.11 environment on
  first use; writes a starter `research.ipynb` (history, a moving average, the stock against the
  KOSPI 200) if the project has none; `--execute` runs a notebook without a browser. The
  project's `krx_models.py` is importable (C# projects get a copy on the path). LEAN's config is
  pinned to klean's file, so a project's own `config.json` isn't read; the object store is
  `<workspace>/storage/` (now kept out of run code snapshots).
- Checked on the synthetic demo data: the starter notebook runs headless (`--execute`) and in
  JupyterLab in a browser, for a Python and a C# project. Real-data notebooks use the same code
  path with the real data folder.
- Docs: users 5-tools "Research notebooks", demo page, troubleshooting; developers 6-klean
  "Research", roadmap; beginner page.

## 0.0.2 — 2026-11-05

Fixes from the first users-track test (a new user following the docs on Ubuntu 24.04).

- **Failed backtests are reported as failed.** LEAN writes a summary even when the algorithm
  throws (e.g. in `initialize`); klean now reads its status: `backtest` prints
  `backtest FAILED` with LEAN's error and exits 1, the manifest records `ok: false` and the
  error, `optimize` ranks such runs as failed, `report` refuses them, `logs` and the GUI show
  the error. The pythonnet `GIL` message at exit gets a one-line explanation.
- **Synthetic demo data** for trying krx-lean without API keys: `klean data install --demo`
  (or `krx-lean demo`) generates made-up KOSPI-like stocks, ETFs and KOSPI / KOSPI 200 indices
  in the raw download formats and runs the real build. Clearly marked everywhere (codes `D…`,
  names, marker files, banners in the CLI, reports and GUI, run manifests); demo and real data
  can't share a workspace. Doubles as test data. New page: docs/user/demo.md.
- **Benchmark data:** `krx_benchmark` / `KrxIndex.Benchmark` stop with a message saying how to
  get the index data; `klean doctor` checks for the KOSPI 200 index.
- **Network errors** during downloads stop with "re-run the same command to resume" instead of
  a traceback.
- `buy-hold` template: the stock is the parameter `code` (default Samsung, or the demo stock in
  a demo workspace); it buys only once the stock has data.
- Docs: no more "private repository" notes; realistic install times; `/tmp` space for the .NET
  installer; failure output; `--sample`'s limits; new troubleshooting rows.

Results on real data are unchanged (top-market-cap C# = Python, identical to 0.0.1).

## 0.0.1 — 2026-11-02 (first release)

First release as krx-lean (previously developed as qc-krx). Tested with LEAN commit
`80e7843f645673bcbeaab963049f76f20f6785e1` and .NET 10 on Ubuntu (native and WSL2).

- **Data pipeline** (`krx-lean`): KOSPI and ETF daily prices and the KOSPI index family from the
  KRX Open API (2010 onward), dividends and corporate-action dates from data.go.kr; LEAN daily,
  factor, map and universe files; KRX market hours and symbol properties; cross-checks against
  aikstockdata and Yahoo (optional `[crosscheck]` extra). `all` now includes dividends when
  `DATA_GO_KR_KEY` is set.
- **KRX models** in C# and Python (identical results): sell-side tax by settlement date,
  commission, tick sizes, daily universe, KOSPI / KOSPI 200 benchmark.
- **klean**: install LEAN and Python 3.11 (via uv), workspaces, project templates, backtests with
  run manifest and code snapshot, compare, logs, grid optimization, LEAN reports (HTML, PDF),
  local GUI. Under WSL2 the GUI opens the Windows browser through `wslview`.
- Strictly local: no Colab, Google Drive or Docker paths.
