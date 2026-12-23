"""Hourly bars of the usual benchmark ETFs (SPY, QQQ, ...), so ``set_benchmark("SPY")`` works as on
QuantConnect's cloud: LEAN reads a benchmark hourly. Free with Alpaca's paper account, since 2016.

Download (``usa-lean hourly``, and part of ``all``): Alpaca's 30-minute bars, not its hourly ones,
because Alpaca's 09:00 hour also holds the trades before the 09:30 open. Same request settings as the
daily bars (raw prices, all exchanges, the ticker as traded). Raw files:

* ``raw/alpaca/bars30/{SYMBOL}.csv.gz``: ``date,time,open,high,low,close,volume``, New York time
  (the bar's start), 09:30 to 16:00. Later runs fetch only the days since the last one.
* ``raw/alpaca/calendar.json.gz``: Alpaca's trading calendar, for the early closes (13:00).

Build (part of ``usa-lean build``): ``lean/equity/usa/hour/{symbol}.zip``, as LEAN's own sample
(``yyyyMMdd HH:00`` = the hour's start, prices x 10000): the regular session only, the first bar
(09:00) holding 09:30-10:00, and the day's first open and last close those of the daily bar, the
official opening and closing prices (the closing auction prints just after 16:00).

The tickers: ``SYMBOLS``, and those in ``<root>/hourly-symbols.txt`` (``usa-lean hourly --add``).
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import logging
import os
import zipfile
from pathlib import Path

from usa_lean import alpaca

log = logging.getLogger(__name__)

SYMBOLS = (
    "SPY", "VOO", "IVV", "RSP", "QQQ", "DIA", "IWM", "MDY", "VTI",          # US market
    "VTV", "VUG", "IWD", "IWF", "MTUM", "QUAL", "USMV",                      # styles
    "XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY",           # sectors
    "VT", "VXUS", "EFA", "EEM", "EWY",                                       # world, Korea
    "AGG", "BND", "TLT", "IEF", "SHY", "BIL", "GLD",                         # bonds, cash, gold
)
FIELDS = ["date", "time", "open", "high", "low", "close", "volume"]
FIRST_DAY = "2016-01-01"
OPEN, CLOSE = "09:30", "16:00"


def extra_path(root: Path) -> Path:
    return root / "hourly-symbols.txt"


def symbols(root: Path) -> list[str]:
    path = extra_path(root)
    extra = path.read_text(encoding="utf-8").split() if path.exists() else []
    return list(dict.fromkeys([*SYMBOLS, *(s.upper() for s in extra)]))


def add(root: Path, tickers: list[str]) -> list[str]:
    """Add tickers to ``hourly-symbols.txt``; the new ones."""
    new = [t for t in dict.fromkeys(t.strip().upper() for t in tickers) if t and t not in symbols(root)]
    if new:
        path = extra_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(t + "\n" for t in new)
    return new


def raw_path(root: Path, symbol: str) -> Path:
    return root / "raw" / "alpaca" / "bars30" / f"{symbol}.csv.gz"


def calendar_path(root: Path) -> Path:
    return root / "raw" / "alpaca" / "calendar.json.gz"


# ---- download

def new_york(t: str) -> tuple[str, str]:
    """'2016-01-04T14:30:00Z' -> ('20160104', '09:30')."""
    at = dt.datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(alpaca.NEW_YORK)
    return at.strftime("%Y%m%d"), at.strftime("%H:%M")


def fetch(client: alpaca.AlpacaClient, symbol: str, start: str, end: str) -> list[dict]:
    """30-minute bars of the regular session, ``start`` to ``end`` (YYYY-MM-DD, both included)."""
    rows: list[dict] = []
    params = {"symbols": symbol, "timeframe": "30Min", "start": start, "end": alpaca.bars_end(end),
              "adjustment": "raw", "feed": "sip", "asof": "-", "limit": 10000, "sort": "asc"}
    while True:
        page = client.request(f"{client.base_url}/v2/stocks/bars", params)
        for b in (page.get("bars") or {}).get(symbol, []):
            date, time = new_york(b["t"])
            if OPEN <= time < CLOSE:
                rows.append({"date": date, "time": time, "open": b["o"], "high": b["h"], "low": b["l"],
                             "close": b["c"], "volume": b["v"]})
        token = page.get("next_page_token")
        if not token:
            return rows
        params["page_token"] = token


def read(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def scrape(client: alpaca.AlpacaClient, root: Path, force: bool = False, last_day: dt.date | None = None) -> dict:
    last = (last_day or alpaca.last_complete_day()).isoformat()
    stats = {"symbols": 0, "bars": 0, "up_to_date": 0, "none": []}
    calendar = client.request(f"{client.paper_url}/v2/calendar", {"start": FIRST_DAY, "end": last})
    alpaca.write_json(calendar_path(root), [{k: d[k] for k in ("date", "open", "close")} for d in calendar])
    last_session = max((d["date"] for d in calendar), default=last)
    for symbol in symbols(root):
        path = raw_path(root, symbol)
        have = read(path) if path.exists() and not force else []
        start = FIRST_DAY
        if have:
            d = have[-1]["date"]
            start = f"{d[:4]}-{d[4:6]}-{d[6:]}"          # its last day again, in case it was partial
            if start >= last_session:
                stats["up_to_date"] += 1
                continue
        try:
            new = fetch(client, symbol, start, last)
        except alpaca.BadRequest as e:
            log.warning("hourly: Alpaca rejected %s (%s), skipped", symbol, e)
            new = []
        if not new:
            if not have:
                stats["none"].append(symbol)
            continue
        write(path, [r for r in have if r["date"] < new[0]["date"]] + new)
        stats["symbols"] += 1
        stats["bars"] += len(new)
        log.info("hourly: %s: %d half-hour bars, %s to %s", symbol, len(new), new[0]["date"], new[-1]["date"])
    log.info("hourly: %s", stats)
    return stats


# ---- build

def hours(rows: list[dict], daily: dict[str, tuple], closes: dict[str, str]) -> list[str]:
    """LEAN's hourly lines from half-hour rows. ``daily``: day -> (open, high, low, close) in LEAN's
    deci-cents; days without a daily bar are left out. ``closes``: day -> the early close (HH:MM)."""
    days: dict[str, dict[str, list]] = {}
    for r in rows:
        if r["date"] not in daily or not OPEN <= r["time"] < closes.get(r["date"], CLOSE):
            continue
        o, h, l, c = (round(float(r[k]) * 10000) for k in ("open", "high", "low", "close"))
        v = int(float(r["volume"]))
        bar = days.setdefault(r["date"], {}).get(r["time"][:2])
        if bar is None:
            days[r["date"]][r["time"][:2]] = [o, h, l, c, v]
        else:
            bar[1], bar[2], bar[3], bar[4] = max(bar[1], h), min(bar[2], l), c, bar[4] + v
    out = []
    for day in sorted(days):
        bars = [days[day][h] for h in sorted(days[day])]
        bars[0][0], bars[-1][3] = daily[day][0], daily[day][3]
        for hour, (o, h, l, c, v) in zip(sorted(days[day]), bars):
            out.append(f"{day} {hour}:00,{o},{max(o, h, c)},{min(o, l, c)},{c},{v}")
    return out


def _zip_lines(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        return z.read(z.namelist()[0]).decode().splitlines()


def build(root: Path) -> dict:
    """``lean/equity/usa/hour`` from the raw half-hour bars and the built daily files."""
    from usa_lean.build import _zip_one
    usa = root / "lean" / "equity" / "usa"
    out = usa / "hour"
    path = calendar_path(root)
    calendar = alpaca.read_json(path) if path.exists() else []
    closes = {d["date"].replace("-", ""): d["close"] for d in calendar if d["close"] < CLOSE}
    stats: dict = {"symbols": 0, "missing_days": 0}
    written = set()
    for raw in sorted((root / "raw" / "alpaca" / "bars30").glob("*.csv.gz")):
        name = raw.name.removesuffix(".csv.gz").lower()
        daily_zip = usa / "daily" / f"{name}.zip"
        if not daily_zip.exists():
            log.warning("hourly: %s has no daily data, left out", name.upper())
            continue
        daily = {c[0][:8]: tuple(int(x) for x in c[1:5]) for c in (l.split(",") for l in _zip_lines(daily_zip))}
        lines = hours(read(raw), daily, closes)
        if not lines:
            continue
        first, last = lines[0][:8], lines[-1][:8]
        stats["missing_days"] += sum(first <= d <= last for d in daily) - len({l[:8] for l in lines})
        target = out / f"{name}.zip"
        if not target.exists() or _zip_lines(target) != lines:
            _zip_one(target, f"{name}.csv", "\n".join(lines) + "\n")
        written.add(target.name)
        stats["symbols"] += 1
        stats["first_date"] = min(first, stats.get("first_date", first))
        stats["last_date"] = max(last, stats.get("last_date", last))
    if out.is_dir():
        for old in out.glob("*.zip"):
            if old.name not in written:
                old.unlink()
    log.info("hourly build: %s", stats)
    return stats


# ---- the demo

def write_demo(root: Path, symbol: str, days: list[dict]) -> None:
    """Made-up half-hour bars that agree with a demo ticker's daily bars."""
    rows = []
    n = 13
    for d in days:
        o, h, l, c = (float(d[k]) for k in ("open", "high", "low", "close"))
        path = [o + (c - o) * i / n for i in range(n + 1)]
        path[4], path[9] = (l, h) if c >= o else (h, l)
        for i in range(n):
            a, b = round(path[i], 4), round(path[i + 1], 4)
            minutes = 9 * 60 + 30 + 30 * i
            rows.append({"date": d["date"], "time": f"{minutes // 60:02d}:{minutes % 60:02d}", "open": a,
                         "high": max(a, b), "low": min(a, b), "close": b, "volume": int(d["volume"]) // n})
    write(raw_path(root, symbol), rows)
