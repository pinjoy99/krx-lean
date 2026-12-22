# krx-lean

[![CI](https://github.com/pinjoy99/krx-lean/actions/workflows/ci.yml/badge.svg)](https://github.com/pinjoy99/krx-lean/actions/workflows/ci.yml)

**English** · [한국어](README.ko.md)

Korean stock market (KRX) data and market models for
[QuantConnect LEAN](https://github.com/QuantConnect/Lean), the open-source backtesting engine,
built from source on your own machine. Backtest KOSPI and KOSDAQ stocks and ETFs in Python or C#, with
KRX fees, taxes and tick sizes, optional slippage, the KOSPI 200 benchmark, daily universes including delisted
stocks, and prices adjusted for splits, rights issues and dividends; explore the data in Jupyter
notebooks with LEAN's QuantBook; then paper-trade a strategy day by day in LEAN's live mode.

Everything runs locally: no Docker, no QuantConnect account, no cloud service. You download the
data yourself with your own free API keys.

```
KRX Open API ─┐                                 ┌─▶ Python strategies
data.go.kr  ──┴─▶ krx-lean (download → build) ──▶ LEAN (built from source)
                                                └─▶ C# strategies
        klean: workspace, projects, backtests, optimization, reports, notebooks, GUI,
               live paper trading (LEAN live mode, daily)
```

**Research and paper trading only.** krx-lean places no real-money orders: live deployments
trade on klean's own paper broker or, optionally, a Korea Investment (KIS) or Kiwoom
**모의투자** (paper trading) account; klean never connects to a real-money trading server. Nothing here is
investment advice.

**Scope (0.0.x):** KOSPI stocks, ETFs and (needs its own KRX service approvals) KOSDAQ
stocks, daily bars; backtests, optimization, research notebooks and daily paper trading. Not
covered: real-money trading, KONEX, NXT, minute data.

**Platforms:** Linux (Ubuntu 24.04 / 22.04 tested) and Windows through WSL2. Other glibc Linux
distributions should work. macOS on Apple Silicon passes the automated end-to-end check
(experimental: not yet tried by hand; see the [install page](docs/user/1-install.md#macos)).

**New here?** The [beginner's guide](https://pinjoy99.github.io/krx-lean/) ([한국어](https://pinjoy99.github.io/krx-lean/ko/)) walks you from a
fresh computer to your first backtest and notebook in under an hour.

## Pick a track

| | [Users](docs/user/) | [Developers](docs/dev/) |
|---|---|---|
| For | writing and testing strategies | changing the data rules, the models or the tools |
| Works with | `klean` (one command per step) | the same steps by hand, plus the internals |
| Start at | [1. Install](docs/user/1-install.md) | [1. Architecture](docs/dev/1-architecture.md) |

## Quick look

No keys yet? `klean install data --demo` installs **synthetic** demo data (made-up prices,
clearly marked) so you can try everything first: [Try it without keys](docs/user/demo.md).

```bash
krx-lean --root ~/krx-data all                 # download KRX prices + dividends, build LEAN data
klean init ~/krx-workspace --lean ~/Lean --python-venv ~/.klean/py311
cd ~/krx-workspace && klean install data --root ~/krx-data
klean create-project Top20 --template top-market-cap
klean backtest Top20
klean report Top20
klean gui
klean research Top20                           # Jupyter notebook with LEAN's QuantBook
klean update all                               # later: new krx-lean, LEAN if needed, new KRX days
klean live deploy Top20                        # paper trading from the next trading day (no real money)
                                               # (--broker kis-paper / kiwoom-paper: a KIS / Kiwoom 모의투자 account)
```

**US stocks (early):** `usa-lean` builds US stocks and ETFs from 2016 (a free Alpaca account) in
LEAN's own US format, so plain LEAN algorithms (`add_equity("SPY")`, coarse universes) run on
them: [9. US data](docs/dev/9-usa-data.md).

Most commands read `klean <verb> <noun>` (`klean install lean`, `klean update data`, `klean status all`);
`klean --help` lists them.

## What you need

- Linux or WSL2, about 5 GB of disk (LEAN build ~1 GB, data ~1 GB for 2010 onward, the Python
  3.11 environment ~0.5 GB with the notebook packages).
- git, Python 3.10+ for the tools, the .NET 10 SDK, and Python 3.11 for LEAN's Python
  strategies (installed for you by `klean install python` via [uv](https://docs.astral.sh/uv/)).
- Free API keys: [KRX Open API](https://openapi.krx.co.kr/) (prices) and
  [data.go.kr](https://www.data.go.kr/) (dividends). See [2. Keys and data](docs/user/2-data.md).
- Optional, for the KIS-PAPER or KIWOOM-PAPER broker: API keys of a Korea Investment or a Kiwoom
  모의투자 account ([5. Tools](docs/user/5-tools.md#kis-paper-a-korea-investment-모의투자-paper-account)).

## License and data

krx-lean is licensed under [Apache-2.0](LICENSE). It is not affiliated with QuantConnect or
Korea Exchange (see [NOTICE](NOTICE)). No market data is included: the data you download is
subject to the terms of each source (KRX Open API terms; data.go.kr 공공누리 terms; Alpaca's terms for US data; the optional
cross-check sources Yahoo Finance and aikstockdata.com are for personal, non-commercial use).
Don't redistribute it.

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)
