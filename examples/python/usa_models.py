"""US data types for QuantConnect LEAN, in Python (krx-lean's usa_lean).

Copy this file next to your algorithm's main.py (in a klean workspace: into the project
folder). It reads the data `usa-lean lean-install` puts in <workspace>/data:

    data/equity/usa/universe/yyyyMMdd.zip   one row per security that traded that day: sid, ticker,
                                            close, volume, dollar_volume, market_cap, shares, cik,
                                            revenue, net_income, operating_cash_flow, equity, assets

market_cap = close x shares outstanding from SEC filings (`usa-lean sec`), known from the day after
each filing and adjusted for later splits; 0 when no SEC count is known (ETFs, funds, some
foreign companies, or before `usa-lean sec`). Delisted securities are included, each with its
own security identifier, so renames and reused tickers resolve as in LEAN's coarse universe.

Two ways to select by market cap:

    # fast: LEAN's own coarse universe (parsed in C#), market caps read only when you need them
    from usa_models import usa_benchmark, usa_market_caps
    self.add_universe(self.select)                     # select(coarse): see usa_top_market_cap/main.py
    caps = usa_market_caps(coarse_day)                 # {sid: (market_cap, shares, cik)}
    f = usa_fundamentals(coarse_day)                   # {sid: {"market_cap", "revenue", "equity", ...}}

    # simple but slow (every row of every day through Python: ~0.7 s a day for ~12,000 rows)
    from usa_models import UsaUniverseData
    self.add_universe(UsaUniverseData, "usa-universe", Resolution.DAILY, self.select)

The benchmark: ``self.set_benchmark(usa_benchmark("SPY"))``. ``set_benchmark("SPY")`` alone
subscribes hourly data, which usa_lean doesn't have, and Alpha and Beta come out 0.
"""

from AlgorithmImports import *

import bisect
import os
import zipfile
from datetime import timedelta


def _data_folder() -> str:
    return str(Globals.data_folder)


class UsaUniverseData(PythonData):
    """One row of data/equity/usa/universe/yyyyMMdd.zip. Properties: close, volume,
    dollar_volume, market_cap, shares (raw USD and shares) and cik (the SEC company, "" if none)."""

    def get_source(self, config, date, is_live):
        path = os.path.join(_data_folder(), "equity", "usa", "universe", f"{date:%Y%m%d}.zip")
        return SubscriptionDataSource(path, SubscriptionTransportMedium.LOCAL_FILE, FileFormat.CSV)

    def reader(self, config, line, date, is_live):
        if not line or line.startswith("sid"):
            return None
        c = line.split(",")

        def num(s):
            try:
                return float(s)
            except ValueError:
                return 0.0
        row = UsaUniverseData()
        row.symbol = Symbol(SecurityIdentifier.parse(c[0]), c[1])
        row.time = date
        row.end_time = date + timedelta(days=1)
        row.value = num(c[2])
        row["close"] = num(c[2])
        row["volume"] = num(c[3])
        row["dollar_volume"] = num(c[4])
        row["market_cap"] = num(c[5])
        row["shares"] = num(c[6])
        row["cik"] = c[7].strip() if len(c) > 7 else ""
        return row


def usa_market_caps(day, data_folder: str = None) -> dict:
    """{security id string: (market_cap, shares, cik)} of the universe file for ``day`` (a
    datetime or date: the coarse data's date, ``coarse[0].time``); {} if there is none. Keys
    match ``str(symbol.id)``."""
    path = os.path.join(data_folder or _data_folder(), "equity", "usa", "universe", f"{day:%Y%m%d}.zip")
    if not os.path.exists(path):
        return {}
    with zipfile.ZipFile(path) as z:
        lines = z.read(z.namelist()[0]).decode().splitlines()
    out = {}
    for line in lines[1:]:
        c = line.split(",")
        out[c[0]] = (float(c[5]), float(c[6]), c[7] if len(c) > 7 else "")
    return out


FUNDAMENTALS = ("revenue", "net_income", "operating_cash_flow", "equity", "assets")


def usa_fundamentals(day, data_folder: str = None) -> dict:
    """{security id string: {"market_cap", "shares", "cik", "revenue", "net_income",
    "operating_cash_flow", "equity", "assets"}} of the universe file for ``day``. US dollars,
    from SEC filings, as known on that day: revenue, net income and operating cash flow over the
    last twelve months, equity (book value) and total assets of the latest balance sheet. None
    when not known (ETFs, foreign companies filing IFRS, before ``usa-lean sec``)."""
    path = os.path.join(data_folder or _data_folder(), "equity", "usa", "universe", f"{day:%Y%m%d}.zip")
    if not os.path.exists(path):
        return {}
    with zipfile.ZipFile(path) as z:
        lines = z.read(z.namelist()[0]).decode().splitlines()
    header = lines[0].split(",")
    at = {k: header.index(k) for k in FUNDAMENTALS if k in header}
    out = {}
    for line in lines[1:]:
        c = line.split(",")
        row = {"market_cap": float(c[5]), "shares": float(c[6]), "cik": c[7] if len(c) > 7 else ""}
        for k in FUNDAMENTALS:
            i = at.get(k)
            row[k] = float(c[i]) if i is not None and i < len(c) and c[i] else None
        out[c[0]] = row
    return out


def usa_benchmark(ticker: str = "SPY", data_folder: str = None):
    """Benchmark function for ``self.set_benchmark(...)``: the security's last daily close known
    at the time asked (the algorithm's time zone: New York), adjusted for splits and dividends with its factor file (as LEAN's
    default adjusted prices)."""
    folder = os.path.join(data_folder or _data_folder(), "equity", "usa")
    path = os.path.join(folder, "daily", f"{ticker.lower()}.zip")
    if not os.path.exists(path):
        raise FileNotFoundError(f"no daily file for {ticker}: {path} (usa-lean lean-install)")
    with zipfile.ZipFile(path) as z:
        bars = [l.split(",") for l in z.read(z.namelist()[0]).decode().splitlines() if l]
    factors = []
    fpath = os.path.join(folder, "factor_files", f"{ticker.lower()}.csv")
    if os.path.exists(fpath):
        with open(fpath) as f:
            factors = [l.strip().split(",") for l in f if l.strip()]
    fdates = [r[0] for r in factors]
    dates, closes = [], []
    for b in bars:
        d = b[0][:8]
        i = bisect.bisect_left(fdates, d)
        pf, sf = (float(factors[i][1]), float(factors[i][2])) if i < len(factors) else (1.0, 1.0)
        dates.append(d)
        closes.append(int(b[4]) / 10000 * pf * sf)

    def level(time) -> float:
        # a day's close is known after the close (LEAN's daily bar ends at midnight): before 16:00
        # New York time, the day before's
        day = f"{time:%Y%m%d}"
        i = (bisect.bisect_right(dates, day) if time.hour >= 16 else bisect.bisect_left(dates, day)) - 1
        return closes[max(i, 0)]
    return level


def set_period(algorithm, start: str, end: str = None) -> None:
    """The backtest period, as "YYYY-MM-DD": ``start`` and ``end`` (no ``end``: up to the latest
    data), unless the run passes the parameters ``start_date`` / ``end_date`` (klean's forward
    tests do; a backtest can: ``--parameter start_date 2020-01-02``)."""
    start = algorithm.get_parameter("start_date") or start
    end = algorithm.get_parameter("end_date") or end
    y, m, d = (int(x) for x in start.split("-"))
    algorithm.set_start_date(y, m, d)
    if end:
        y, m, d = (int(x) for x in end.split("-"))
        algorithm.set_end_date(y, m, d)
