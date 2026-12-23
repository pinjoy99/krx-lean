"""Build LEAN's US equity data (``lean/equity/usa``) from the raw Alpaca files.

LEAN keeps US data per **ticker** and stitches tickers into securities with map files; this
writes the same layout QuantConnect's own data uses:

* ``daily/{ticker}.zip``: every bar that traded under that ticker, raw prices (not adjusted) in
  LEAN's deci-cents (price x 10,000). One file can hold two companies that used the ticker at
  different times (an old FB 1999-2003, Facebook from 2012); the map files say which is which.
* ``map_files/{permtick}.csv``: ``date,ticker,exchange`` rows: the first date, then the last date
  of each ticker the security used, the last row 20501231 while it still trades (else its last
  trading day: LEAN's delisting). Named after the last ticker; an older security that ended
  with the same ticker gets ``.1``, ``.2``, ... (LEAN's convention, e.g. ``fb.1.csv``).
* ``factor_files/{permtick}.csv``: ``date,price_factor,split_factor,reference_price``, from
  Alpaca's splits and cash dividends (see ``factor_rows``).
* ``fundamental/coarse/{yyyyMMdd}.csv``: one line per security trading that day, LEAN's coarse
  universe format: ``SID,ticker,close,volume,dollar volume,has fundamentals,price factor,split
  factor``. ``AddUniverse`` by price, volume and dollar volume works in plain LEAN. Warrants,
  rights, units and preferred shares are left out (they are in the daily data).
* ``securities.csv`` (in the data root): each security with its tickers, dates, exchange and kind.

Ticker histories become securities like this: a ticker's bars are split where it stopped trading
for a long time (a reused ticker: CAMP was one company in 1984 and another in 2024), and pieces
are joined where Alpaca reports a rename (FB -> META in June 2022).
"""

from __future__ import annotations

import bisect
import concurrent.futures
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import logging
import math
import operator
import os
import re
import shutil
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from krx_lean.factors import FAR_FUTURE, _fmt, write_rows
from krx_lean.lean_extras import _zip_one
from usa_lean import alpaca, demo, fundamentals, hourly, sec as edgar

log = logging.getLogger(__name__)

MARKET = "usa"
# A ticker's bars are split into two securities at a gap longer than this many trading days, or
# at a shorter gap (over SHORT_GAP) across which the price jumps by more than 2x either way.
LONG_GAP = 250
SHORT_GAP = 20
# A rename joins the old ticker's last bar and the new ticker's first within this many trading days.
RENAME_WINDOW = 10
# Alpaca dates some renames weeks after the new ticker started trading (CBS -> VIAC: 48 trading
# days): the new ticker's first bar is looked for this many trading days before the rename date.
RENAME_LAG = 60
# A split is applied on the day the price moves by about its ratio, looked for this many trading
# days before and after Alpaca's ex date (after: further for a split of 5x or more, which can't be
# mistaken for a normal day; BURU's 1-for-40 showed 7 days late after a stale price); a split with
# no such move is skipped.
SPLIT_SEARCH = (3, 5)
SPLIT_SEARCH_LARGE = 10
# A security of fewer bars than this that isn't trading at the end of the data is left out (a stray
# bar of an old ticker on the day of a handover).
MIN_BARS = 3
# A security whose last ticker is an active Alpaca asset still trades if its last bar is this
# recent (trading days before the newest day in the data); else its last bar is its delisting.
ACTIVE_WINDOW = 10
NOT_IN_COARSE = ("warrant", "right", "unit", "preferred")

Bar = tuple[str, float, float, float, float, int]   # date, open, high, low, close, volume


# ---- LEAN security identifiers

_DAYS_OFFSET = 100 * 1000 * 100 * 1_000_000 * 10   # SecurityIdentifier.DaysOffset
_EQUITY, _USA = 1, 1                                # SecurityType.Equity, Market "usa"
_OA_EPOCH = dt.date(1899, 12, 30)


def _base36(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n, 36)
        s = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"[r] + s
    return s or "0"


def sid(first_ticker: str, first_date: str) -> str:
    """LEAN's SecurityIdentifier for a US equity: the first ticker and first date of its map
    file (``SecurityIdentifier.GenerateEquity``), e.g. sid("AAPL", "19980102") == "AAPL R735QTJ8XC9X"."""
    days = (dt.date(int(first_date[:4]), int(first_date[4:6]), int(first_date[6:])) - _OA_EPOCH).days
    return f"{first_ticker.upper()} {_base36(days * _DAYS_OFFSET + _USA * 100 + _EQUITY)}"


def kind_of(symbol: str, name: str) -> str:
    """common (stocks and ETFs), preferred, warrant, right or unit, from the asset name."""
    n = f" {name.lower()} "
    if re.search(r"\bwarrants?\b|\bwts?\b", n) or symbol.endswith((".WS", ".W")):
        return "warrant"
    if re.search(r"\brights?\b", n) and "rights offering" not in n:
        return "right"
    if re.search(r"\bunits?\b", n) or symbol.endswith(".U"):
        return "unit"
    if (re.search(r"\b(preferred|pfd|perpetual|cumulative)\b", n) or ".PR" in symbol
            or re.search(r"\bdepositary shares?\b", n) and not edgar.ads.DEPOSITARY.search(n)):
        return "preferred"
    return "common"


def file_name(ticker: str) -> str:
    return ticker.lower().replace("/", ".")


# ---- staging: monthly files -> one file per ticker

def stage_bars(root: Path, stage: Path) -> list[str]:
    """Regroup raw/alpaca/bars into ``stage/{ticker}.csv`` (``date,o,h,l,c,v``), a year at a
    time to bound memory. Returns the trading calendar (every date with a bar)."""
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    calendar: set[str] = set()
    for year_dir in sorted((root / "raw" / "alpaca" / "bars").glob("*")):
        lines: dict[str, list[str]] = {}
        for path in sorted(year_dir.glob("*.csv.gz")):
            with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
                for symbol, d, o, h, lo, c, v in _bar_fields(f):
                    if not c:
                        continue
                    lines.setdefault(symbol, []).append(f"{d},{o},{h},{lo},{c},{int(float(v or 0))}\n")
                    calendar.add(d)
        for ticker, ls in lines.items():
            with open(stage / f"{file_name(ticker)}.csv", "a", encoding="utf-8") as f:
                f.writelines(ls)
    return sorted(calendar)


def _bar_fields(f):
    """(symbol, date, open, high, low, close, volume) of each row of a raw bars file: a plain split
    (several times faster than csv.DictReader), csv's parser for a line with quotes."""
    header = next(csv.reader([f.readline()]))
    pick = operator.itemgetter(*(header.index(k) for k in ("symbol", "date", "open", "high", "low", "close", "volume")))
    n = len(header)
    for line in f:
        line = line.rstrip("\r\n")
        if not line:
            continue
        c = next(csv.reader([line])) if '"' in line else line.split(",")
        if len(c) < n:
            c += [""] * (n - len(c))
        yield pick(c)


def load_closes(stage: Path, ticker: str) -> list[tuple[str, float, int]]:
    """(date, close, volume) of a staged ticker: ``load_staged`` without open, high and low."""
    bars: dict[str, tuple[str, float, int]] = {}
    with open(stage / f"{file_name(ticker)}.csv", encoding="utf-8") as f:
        for line in f:
            d, _, _, _, c, v = line.rstrip("\n").split(",")
            bars[d] = (d, float(c), int(v))
    return [bars[d] for d in sorted(bars)]


class ZipCache:
    """Content hashes of the zips the last build wrote (``.build-cache/zips.json``): a zip whose
    text is unchanged is neither compressed nor compared again. Its size is checked too, so a
    file changed or removed by hand is written again. Zips that must be written are compressed
    by a few threads (zlib releases the GIL): the same bytes, in a fraction of the time."""

    MAX_PENDING = 64

    def __init__(self, root: Path):
        workers = max(1, min(8, (os.cpu_count() or 1)))
        self.pool = concurrent.futures.ThreadPoolExecutor(workers, thread_name_prefix="zip")
        self.pending: list[concurrent.futures.Future] = []
        self.path = root / ".build-cache" / "zips.json"
        try:
            self.old = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.old = {}
        self.new: dict[str, list] = {}
        self.base = root

    def write(self, path: Path, member: str, text: str) -> bool:
        key = str(path.relative_to(self.base))
        digest = hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest()
        old = self.old.get(key)
        if old and old[0] == digest:
            try:
                if path.stat().st_size == old[1]:
                    self.new[key] = old
                    return False
            except OSError:
                pass
        if len(self.pending) >= self.MAX_PENDING:       # bound the texts held in memory
            self.pending[0].result()
            self.pending = [f for f in self.pending if not f.done()]
        self.pending.append(self.pool.submit(self._write, key, digest, path, member, text))
        return True

    def _write(self, key: str, digest: str, path: Path, member: str, text: str) -> None:
        _zip_one(path, member, text)
        self.new[key] = [digest, path.stat().st_size]

    def wait(self) -> None:
        for f in self.pending:
            f.result()                                   # raises a worker's error here
        self.pending = []

    def save(self) -> None:
        self.wait()
        self.pool.shutdown()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.new, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.path)


def load_staged(stage: Path, ticker: str) -> list[Bar]:
    bars: dict[str, Bar] = {}
    with open(stage / f"{file_name(ticker)}.csv", encoding="utf-8") as f:
        for line in f:
            d, o, h, l, c, v = line.rstrip("\n").split(",")
            bars[d] = (d, float(o), float(h), float(l), float(c), int(v))   # a re-fetched month wins
    return [bars[d] for d in sorted(bars)]


def write_daily(path: Path, ticker: str, bars: list[Bar], zips: ZipCache | None = None) -> bool:
    lines = [f"{d} 00:00,{round(o * 10000)},{round(h * 10000)},{round(l * 10000)},{round(c * 10000)},{v}"
             for d, o, h, l, c, v in bars]
    text = "\n".join(lines) + "\n"
    if zips is not None:
        return zips.write(path, f"{file_name(ticker)}.csv", text)
    return _zip_one(path, f"{file_name(ticker)}.csv", text)


# ---- corporate actions

def load_actions(root: Path) -> dict[str, list[dict]]:
    """type -> records over every raw month, without duplicates (a month is fetched again while
    recent, and an action can be listed in two months)."""
    out: dict[str, list[dict]] = {}
    seen: set[str] = set()
    for path in sorted((root / "raw" / "alpaca" / "actions").glob("*/*.json.gz")):
        for kind, records in alpaca.read_json(path).items():
            for r in records:
                key = kind + (r.get("id") or repr(sorted(r.items())))
                if key not in seen:
                    seen.add(key)
                    out.setdefault(kind, []).append(r)
    return out


def _day(value) -> str:
    return (value or "")[:10].replace("-", "")


def split_events(actions: dict[str, list[dict]]) -> dict[str, list[tuple[str, float]]]:
    """ticker -> [(ex date, split factor)]: old_rate / new_rate (a 4-for-1 split is 0.25, a
    1-for-10 reverse split 10): prices before the ex date are multiplied by it."""
    out: dict[str, list[tuple[str, float]]] = {}
    for kind in ("forward_splits", "reverse_splits"):
        for r in actions.get(kind, []):
            ex = _day(r.get("ex_date") or r.get("process_date"))
            try:
                ratio = float(r["old_rate"]) / float(r["new_rate"])
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                continue
            if r.get("symbol") and ex and ratio > 0 and ratio != 1:
                out.setdefault(r["symbol"], []).append((ex, ratio))
    return out


def spin_off_events(actions: dict[str, list[dict]]) -> list[tuple[str, str, str, float]]:
    """[(source ticker, ex date, new ticker, new shares per source share)] from Alpaca's
    ``spin_offs`` records (recent years; older spin-offs appear as reverse splits, see
    ``factor_rows``)."""
    out = []
    for r in actions.get("spin_offs", []):
        ex = _day(r.get("ex_date") or r.get("process_date"))
        try:
            rate = float(r["new_rate"]) / float(r["source_rate"])
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        if r.get("source_symbol") and r.get("new_symbol") and ex and rate > 0:
            out.append((r["source_symbol"], ex, r["new_symbol"], rate))
    return out


def spin_off_values(spin_offs: list[tuple[str, str, str, float]], stage: Path,
                    calendar: list[str]) -> dict[str, list[tuple[str, float]]]:
    """source ticker -> [(ex date, value per source share)]: the new shares at the new ticker's
    first close within 5 trading days of the ex date. A spin-off whose new ticker has no such bar
    is left to the price-drop rule in ``factor_rows``."""
    out: dict[str, list[tuple[str, float]]] = {}
    for source, ex, new, rate in spin_offs:
        path = stage / f"{file_name(new)}.csv"
        if not path.exists():
            continue
        i = bisect.bisect_left(calendar, ex)
        until = calendar[min(i + 5, len(calendar) - 1)]
        first = next(((d, c) for d, _, _, _, c, _ in load_staged(stage, file_name(new)) if ex <= d <= until), None)
        if first:
            out.setdefault(source, []).append((ex, rate * first[1]))
    return out


def dividend_events(actions: dict[str, list[dict]]) -> dict[str, list[tuple[str, float]]]:
    """ticker -> [(ex date, cash per share)]."""
    out: dict[str, list[tuple[str, float]]] = {}
    for r in actions.get("cash_dividends", []):
        ex = _day(r.get("ex_date"))
        try:
            rate = float(r["rate"])
        except (KeyError, TypeError, ValueError):
            continue
        if r.get("symbol") and ex and rate > 0:
            out.setdefault(r["symbol"], []).append((ex, rate))
    return out


def rename_events(actions: dict[str, list[dict]]) -> list[tuple[str, str, str]]:
    """[(date, old ticker, new ticker)] by date."""
    out = []
    for r in actions.get("name_changes", []):
        d = _day(r.get("process_date") or r.get("effective_date") or r.get("ex_date"))
        if d and r.get("old_symbol") and r.get("new_symbol") and r["old_symbol"] != r["new_symbol"]:
            out.append((d, r["old_symbol"], r["new_symbol"]))
    return sorted(out)


# ---- ticker histories -> securities

@dataclass
class Segment:
    ticker: str
    first: str
    last: str
    bars: int = 0
    nxt: "Segment | None" = None
    prev: "Segment | None" = None


@dataclass
class Security:
    segments: list[Segment]
    permtick: str = ""
    active: bool = False
    asset: dict = field(default_factory=dict)

    @property
    def first(self) -> str:
        return self.segments[0].first

    @property
    def last(self) -> str:
        return self.segments[-1].last

    @property
    def ticker(self) -> str:
        return self.segments[-1].ticker


def gap_cuts(bars: list[Bar], index: dict[str, int]) -> set[int]:
    """Bar positions where a reused ticker starts another security (see LONG_GAP)."""
    out = set()
    for i in range(1, len(bars)):
        gap = index[bars[i][0]] - index[bars[i - 1][0]]
        before, after = bars[i - 1][4], bars[i][1] or bars[i][4]
        jump = before > 0 and after > 0 and not 0.5 <= after / before <= 2
        if gap > LONG_GAP or (gap > SHORT_GAP and jump):
            out.add(i)
    return out


def slices(n: int, cuts: set[int]) -> list[tuple[int, int]]:
    """[(start, end)] of ``n`` bars cut before each position in ``cuts``."""
    starts = sorted({0} | {c for c in cuts if 0 < c < n})
    return list(zip(starts, starts[1:] + [n]))


def rename_switches(days: dict[str, "array"], renames: list[tuple[str, str, str]]) -> tuple[dict[str, set[int]], list[tuple[str, int, str, int]]]:
    """Where each rename switched tickers, from the bars: (cuts, links).

    ``days`` holds each ticker's trading days as calendar positions. The switch day is the new
    ticker's first bar near the rename date: within RENAME_LAG trading days before it (a rename
    Alpaca dates late) or, when the new ticker was already trading (an acquirer taking over the
    target's ticker: New Media -> GCI, Gardner Denver -> IR), on the rename date. The old ticker's
    last bar must come at most RENAME_WINDOW trading days before the switch.

    ``cuts``: ticker -> bar positions where another security starts (the old ticker's next bar,
    when a new company takes the ticker over; the new ticker's switch day, when its earlier bars
    were another company's). ``links``: (old ticker, its last day, new ticker, its first day)."""
    cuts: dict[str, set[int]] = {}
    links = []
    for at, old, new in renames:
        od, nd = days.get(old), days.get(new)
        if not od or not nd:
            continue
        k = bisect.bisect_left(nd, at - RENAME_LAG)
        if k == len(nd) or nd[k] > at + RENAME_WINDOW:
            continue
        if k > 0 and nd[k] - nd[k - 1] <= RENAME_WINDOW:     # already trading: taken over on the date
            k = bisect.bisect_left(nd, at)
            if k == len(nd) or nd[k] > at + RENAME_WINDOW:
                continue
        switch = nd[k]
        j = bisect.bisect_left(od, switch) - 1
        if j < 0 or switch - od[j] > RENAME_WINDOW:
            continue
        cuts.setdefault(old, set()).add(j + 1)
        cuts.setdefault(new, set()).add(k)
        links.append((old, od[j], new, switch))
    return cuts, links


def link_segments(segments: dict[str, list[Segment]], links: list[tuple[str, int, str, int]],
                  calendar: list[str]) -> int:
    """Join the segments the rename links name. Returns the number of joins."""
    n = 0
    for old, last, new, first in links:
        o = next((x for x in segments.get(old, []) if x.last == calendar[last]), None)
        t = next((x for x in segments.get(new, []) if x.first == calendar[first]), None)
        if o and t and o.nxt is None and t.prev is None and o is not t:
            o.nxt, t.prev = t, o
            n += 1
    return n


def securities_from(segments: dict[str, list[Segment]], assets: dict | None, calendar: list[str]) -> list[Security]:
    """Chains of segments as securities, with permticks, asset records and active flags."""
    chains = []
    recent = calendar[-ACTIVE_WINDOW] if len(calendar) >= ACTIVE_WINDOW else (calendar[0] if calendar else "")
    for segs in segments.values():
        for s in segs:
            if s.prev is None:
                chain = [s]
                while chain[-1].nxt is not None:
                    chain.append(chain[-1].nxt)
                if sum(x.bars for x in chain) >= MIN_BARS or chain[-1].last >= recent:
                    chains.append(Security(chain))
    active, inactive = {}, {}
    for a in (assets or {}).get("active", []):
        active.setdefault(a["symbol"], a)
    for a in (assets or {}).get("inactive", []):
        inactive.setdefault(a["symbol"], a)
    by_ticker: dict[str, list[Security]] = {}
    for sec in chains:
        by_ticker.setdefault(sec.ticker, []).append(sec)
    for ticker, secs in by_ticker.items():
        secs.sort(key=lambda s: s.last, reverse=True)
        for i, sec in enumerate(secs):
            sec.permtick = ticker if i == 0 else f"{ticker}.{i}"
            listed = ticker in active if assets is not None else True
            sec.active = i == 0 and listed and sec.last >= recent
            # an older security never takes the asset of the company that has its ticker today
            sec.asset = (active.get(ticker) if i == 0 else None) or inactive.get(ticker) or {}
    return sorted(chains, key=lambda s: s.permtick)


def event_windows(sec: Security) -> list[tuple[str, str, str]]:
    """[(ticker, after, until)]: the ex dates whose corporate actions under ``ticker`` belong to
    the security. Around a rename both tickers' windows reach from the old ticker's last day to
    the new one's first: Alpaca files a split made with a rename (KTRA -> HURA, 1-for-35) under
    either ticker, dated on the new ticker's first day."""
    out = []
    segs = sec.segments
    for k, seg in enumerate(segs):
        lo = segs[k - 1].last if k else seg.first
        hi = segs[k + 1].first if k + 1 < len(segs) else seg.last
        out.append((seg.ticker, lo, hi))
    return out


def map_rows(sec: Security) -> list[list[str]]:
    exchange = alpaca.EXCHANGES.get(sec.asset.get("exchange", ""), "")
    rows = [[sec.first, sec.segments[0].ticker.lower()]]
    for i, s in enumerate(sec.segments):
        end = FAR_FUTURE if sec.active and i == len(sec.segments) - 1 else s.last
        rows.append([end, s.ticker.lower()])
    return [r + [exchange] if exchange else r for r in rows]


def factor_rows(bars: list[tuple[str, float]], splits: list[tuple[str, float]],
                dividends: list[tuple[str, float]],
                spin_offs: list[tuple[str, float]] = ()) -> tuple[list[list[str]], list[dict]]:
    """LEAN factor file rows for one security, plus the events used (for factor_events.csv).

    ``bars`` is [(date, raw close)] over the security's life, ``splits`` and
    ``dividends`` [(ex date, value)] already limited to the ticker in use at the time. Each event
    gets a row on the last trading day before its ex date, with that day's close as the reference
    price; a row's factors apply to prices up to its date (back to the row before). The price
    factor of a dividend is ``(close - dividend) / close``, and of a spin-off the same with the
    value of the new shares (``spin_offs``: [(ex date, value per share)]).

    Before 2022 Alpaca lists spin-offs as reverse splits with meaningless ratios (Delphi -> Aptiv
    on 2017-12-05: "1-for-3", the price fell from 104.30 to 56.50). A reverse split the price
    doesn't confirm, on a day the price fell 3% to 70%, is taken as such a spin-off: price factor
    close / close before (that day's market move included)."""
    if not bars:
        return [], []
    dates = [b[0] for b in bars]
    events: dict[str, dict] = {}
    used = []
    for kind, items in (("split", splits), ("dividend", dividends), ("spin-off", spin_offs)):
        for ex, value in items:
            i = bisect.bisect_left(dates, ex)          # first bar on or after the ex date
            if i == 0 or i == len(dates):
                continue
            if kind == "split":
                j = split_day(bars, i, value)
                if j is None and value > 1 and bars[i - 1][1] > 0 and 0.3 <= bars[i][1] / bars[i - 1][1] <= 0.97:
                    cum, close = bars[i - 1]
                    factor = bars[i][1] / close
                    ev = events.setdefault(cum, {"split": 1.0, "price": 1.0, "ref": close})
                    ev["price"] *= factor
                    used.append({"type": "split", "date": dates[i], "cum_date": cum, "ratio": factor,
                                 "applied": "as spin-off"})
                    continue
                if j is None:
                    used.append({"type": "split", "date": dates[i], "cum_date": dates[i - 1], "ratio": value,
                                 "applied": "skipped"})
                    continue
                cum, close = bars[j - 1]
                ev = events.setdefault(cum, {"split": 1.0, "price": 1.0, "ref": close})
                ev["split"] *= value
                used.append({"type": "split", "date": dates[j], "cum_date": cum, "ratio": value,
                             "applied": "yes" if j == i else "moved"})
                continue
            cum, close = bars[i - 1]
            ev = events.setdefault(cum, {"split": 1.0, "price": 1.0, "ref": close})
            if 0 < value < close:
                ev["price"] *= (close - value) / close
                used.append({"type": kind, "date": dates[i], "cum_date": cum,
                             "ratio": (close - value) / close, "amount": value})
    events = {d: e for d, e in events.items() if e["split"] != 1 or e["price"] != 1}
    if not events:
        return [], used
    rows = []
    price = split = 1.0
    for d in sorted(events, reverse=True):
        price *= events[d]["price"]
        split *= events[d]["split"]
        rows.append([d, _fmt(price), _fmt(split), _fmt(events[d]["ref"])])
    rows.reverse()
    if rows[0][0] > dates[0]:
        rows.insert(0, [dates[0], rows[0][1], rows[0][2], "0"])
    rows.append([FAR_FUTURE, "1", "1", "0"])
    return rows, used


def split_day(bars: list[tuple[str, float]], i: int, ratio: float) -> int | None:
    """The bar on which a split of ``ratio`` (price after / price before) shows: the one nearest
    ``i`` (Alpaca's ex date) within SPLIT_SEARCH whose close moved by about the ratio, or None.
    About: within half the split's size on a log scale (at least 10%), so a 3-for-2 split needs a
    drop of 19-45%, and a 1-for-216 reverse split a rise of 15-3,200x."""
    want = math.log(ratio)
    tolerance = max(abs(want) / 2, 0.1)
    before, after = SPLIT_SEARCH
    if abs(want) >= math.log(5):
        after = SPLIT_SEARCH_LARGE
    for j in sorted(range(max(1, i - before), min(len(bars), i + after + 1)), key=lambda j: (abs(j - i), j)):
        prev, cur = bars[j - 1][1], bars[j][1]
        if prev > 0 and cur > 0 and abs(math.log(cur / prev) - want) <= tolerance:
            return j
    return None


def factors_on(rows: list[list[str]]):
    """A function date -> (price factor, split factor) for a factor file's rows."""
    if not rows:
        return lambda d: ("1", "1")
    dates = [r[0] for r in rows]

    def at(d: str) -> tuple[str, str]:
        i = min(bisect.bisect_left(dates, d), len(rows) - 1)
        return rows[i][1], rows[i][2]
    return at


# ---- the build

UNIVERSE_HEADER = ("sid,ticker,close,volume,dollar_volume,market_cap,shares,cik,"
                   + ",".join(fundamentals.NAMES) + ",country\n")
NO_FUNDAMENTALS = "," * len(fundamentals.NAMES)


def shares_on(series: list["edgar.SharesSeries"], factor, day: str, close_on=None) -> int:
    """Shares outstanding on ``day``: the latest SEC count known then (from the first company in
    ``series`` that has one), adjusted for the splits between its as-of date and ``day`` with the
    security's split factors. A public float (dollars) is turned into shares at the security's
    close on its as-of date (``close_on``)."""
    known = next((k for k in (s.on(day) for s in series) if k), None)
    return shares_from(known, factor, float(factor(day)[1]), close_on)


def shares_from(known: tuple | None, factor, sf_day: float, close_on=None) -> int:
    """``shares_on`` for a count already looked up (``known``) and the day's split factor."""
    if not known:
        return 0
    asof, shares, is_float = known
    if is_float:
        close = close_on(asof) if close_on else None
        if not close:
            return 0
        shares = shares / close
    then = float(factor(asof)[1])
    return round(shares * sf_day / then) if then else 0


def _cap_stats(cap: dict, have_sec: bool) -> dict | str:
    if not have_sec:
        return "no SEC data (usa-lean sec)"
    return {"securities_matched": cap["securities_matched"], "active_matched": cap["active_matched"],
            "rows_with_cap": f"{cap['rows_with_cap'] / max(cap['rows'], 1):.1%}",
            "dollar_volume_with_cap": f"{cap['dollar_volume_with_cap'] / max(cap['dollar_volume'], 1):.1%}"}


def prune(directory: Path, pattern: str, keep: set[str]) -> int:
    n = 0
    for path in directory.glob(pattern):
        if path.name not in keep:
            path.unlink()
            n += 1
    return n


def _write_text_if_changed(path: Path, text: str) -> bool:
    data = text.encode("utf-8")
    if path.exists() and path.stat().st_size == len(data) and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return True


def build(root: Path) -> dict:
    stage = root / ".build" / "usa_staged"
    calendar = stage_bars(root, stage)
    if not calendar:
        raise SystemExit(f"no bars under {root / 'raw' / 'alpaca' / 'bars'}: run `usa-lean bars` (or `usa-lean demo`) first")
    index = {d: i for i, d in enumerate(calendar)}
    tickers = sorted(p.stem for p in stage.glob("*.csv"))
    lean = root / "lean" / "equity" / MARKET
    zips = ZipCache(root)
    assets = alpaca.latest_assets(root)
    actions = load_actions(root)
    splits, dividends, renames = split_events(actions), dividend_events(actions), rename_events(actions)
    spin_offs = spin_off_values(spin_off_events(actions), stage, calendar)

    # 1. each ticker's daily file; its trading days and where a long gap cuts it
    days: dict[str, array] = {}
    cuts: dict[str, set[int]] = {}
    daily_keep: set[str] = set()
    for fname in tickers:
        bars = load_staged(stage, fname)
        ticker = fname.upper()   # Alpaca's tickers are upper case
        write_daily(lean / "daily" / f"{fname}.zip", ticker, bars, zips)
        daily_keep.add(f"{fname}.zip")
        days[ticker] = array("H", (index[b[0]] for b in bars))
        cuts[ticker] = gap_cuts(bars, index)
    # 2. renames: cut at each switch, then join old -> new
    rename_cuts, links = rename_switches(days, [(bisect.bisect_left(calendar, d), o, n) for d, o, n in renames])
    for ticker, cs in rename_cuts.items():
        cuts[ticker] |= cs
    segments = {t: [Segment(t, calendar[d[a]], calendar[d[b - 1]], b - a) for a, b in slices(len(d), cuts[t])]
                for t, d in days.items()}
    del days
    n_joined = link_segments(segments, links, calendar)
    secs = securities_from(segments, assets, calendar)

    # 3. map files, factor files and coarse lines per security
    coarse_stage = stage.parent / "usa_coarse"
    coarse_stage.mkdir(parents=True, exist_ok=True)
    handles: dict[str, io.TextIOWrapper] = {}
    audit = io.StringIO()
    audit.write("permtick,type,date,cum_date,ratio,amount,applied\n")
    keep_map, keep_factor = set(), set()
    sec_rows = []
    companies = edgar.Companies(root)
    fund_path = edgar.sec_dir(root) / "fundamentals.csv.gz"
    fund = fundamentals.load(fund_path) if companies.ok and fund_path.exists() else {}
    fund_rows = 0
    names = alpaca.known_names(root)
    old_names = alpaca.known_names(root, assets=False)
    universe_stage = stage.parent / "usa_universe"
    universe_stage.mkdir(parents=True, exist_ok=True)
    uhandles: dict[str, io.TextIOWrapper] = {}
    cap = {"securities_matched": 0, "active_matched": 0, "rows": 0, "rows_with_cap": 0,
           "dollar_volume": 0.0, "dollar_volume_with_cap": 0.0}
    split_use = {"yes": 0, "moved": 0, "as spin-off": 0, "skipped": 0}
    n_spin = 0
    cache: dict[str, list[tuple[str, float, int]]] = {}
    for sec in secs:
        life: list[tuple[str, str, float, int]] = []    # date, ticker, close, volume
        sp: list[tuple[str, float]] = []
        dv: list[tuple[str, float]] = []
        so: list[tuple[str, float]] = []
        for seg in sec.segments:
            if seg.ticker not in cache:
                cache.clear()
                cache[seg.ticker] = load_closes(stage, file_name(seg.ticker))
            for d, c, v in cache[seg.ticker]:
                if seg.first <= d <= seg.last:
                    life.append((d, seg.ticker, c, v))
        for ticker, lo, hi in event_windows(sec):
            sp += [(ex, r) for ex, r in splits.get(ticker, []) if lo < ex <= hi]
            dv += [(ex, r) for ex, r in dividends.get(ticker, []) if lo < ex <= hi]
            so += [(ex, v) for ex, v in spin_offs.get(ticker, []) if lo < ex <= hi]
        sp, dv, so = sorted(set(sp)), sorted(set(dv)), sorted(set(so))
        name = file_name(sec.permtick)
        write_rows(lean / "map_files" / f"{name}.csv", map_rows(sec))
        keep_map.add(f"{name}.csv")
        rows, used = factor_rows([(d, c) for d, _, c, _ in life], sp, dv, so)
        if rows:
            write_rows(lean / "factor_files" / f"{name}.csv", rows)
            keep_factor.add(f"{name}.csv")
        for e in used:
            if e["type"] == "split":
                split_use[e["applied"]] += 1
            n_spin += e["type"] == "spin-off"
            audit.write(f"{sec.permtick},{e['type']},{e['date']},{e['cum_date']},{e['ratio']:.10g},"
                        f"{e.get('amount', '')},{e.get('applied', '')}\n")
        the_sid = sid(sec.segments[0].ticker, sec.first)
        own = names if "." not in sec.permtick[len(sec.ticker):] else old_names     # PARA.1: not today's PARA
        name = sec.asset.get("name", "") or next((own[x.ticker] for x in reversed(sec.segments) if x.ticker in own), "")
        kind = kind_of(sec.ticker, name)
        ciks = (companies.match([x.ticker for x in sec.segments], name, sec.first, sec.last)
                if companies.ok and kind not in NOT_IN_COARSE else [])
        ciks = [c for c in ciks if not edgar.is_commodity_fund(companies.names.get(c, "")) and not edgar.is_fund_or_note(name)]
        cik = ciks[0] if ciks else None
        sec_rows.append([sec.permtick, the_sid, ";".join(s.ticker for s in sec.segments), sec.first, sec.last,
                         "yes" if sec.active else "no", sec.asset.get("exchange", ""), kind, name,
                         cik or ""])
        if kind in NOT_IN_COARSE:
            continue
        cap["securities_matched"] += cik is not None
        cap["active_matched"] += cik is not None and sec.active
        fdays, ftexts = fundamentals.text_steps([fund[c] for c in ciks if c in fund])
        k, last_k = 0, len(fdays) - 1
        dates = [d for d, _, _, _ in life]

        def close_on(day, life=life, dates=dates):
            i = bisect.bisect_right(dates, day) - 1
            return life[max(i, 0)][2] if life else None
        factor = factors_on(rows)

        def traded(day, life=life, dates=dates):
            i = bisect.bisect_right(dates, day)
            a = max(0, i - 60)
            some = sorted(c * v for _, _, c, v in life[a:max(i, a + 20)])
            return some[len(some) // 2] if some else None
        series = [companies.series[c].clean(lambda day: float(factor(day)[1]), close_on, companies.ratios.of(c, name), traded)
                  for c in ciks]
        fdates = [r[0] for r in rows]
        j, last_row = 0, len(rows) - 1
        cik_text = cik or ""
        country = companies.country.get(cik, "") if cik else ""
        memo_key, memo = None, 0                 # shares change only with a count or a split
        for d, t, c, v in life:
            year = d[:4]
            if year not in handles:
                handles[year] = open(coarse_stage / f"{year}.csv", "w", encoding="utf-8")
                uhandles[year] = open(universe_stage / f"{year}.csv", "w", encoding="utf-8")
            # factors_on(rows)(d), stepping forward (life is in date order)
            while j < last_row and fdates[j] < d:
                j += 1
            pf, sf = (rows[j][1], rows[j][2]) if rows else ("1", "1")
            cs, dollars = _fmt(c), round(c * v)
            handles[year].write(f"{d},{the_sid},{t},{cs},{v},{dollars},False,{pf},{sf}\n")
            if series:
                known = next((k for k in (x.on(d) for x in series) if k), None)
                if (known, sf) != memo_key:
                    memo_key, memo = (known, sf), shares_from(known, factor, float(sf), close_on)
                shares = memo
            else:
                shares = 0
            if last_k:
                di = int(d)
                while k < last_k and fdays[k + 1] <= di:
                    k += 1
                ftext = ftexts[k]
                fund_rows += ftext != NO_FUNDAMENTALS
            else:
                ftext = NO_FUNDAMENTALS
            uhandles[year].write(f"{d},{the_sid},{t},{cs},{v},{dollars},{round(c * shares)},{shares},{cik_text}{ftext},{country}\n")
            cap["rows"] += 1
            cap["dollar_volume"] += c * v
            if shares:
                cap["rows_with_cap"] += 1
                cap["dollar_volume_with_cap"] += c * v
    for h in [*handles.values(), *uhandles.values()]:
        h.close()

    # 4. coarse universe files, a year at a time
    coarse_dir = lean / "fundamental" / "coarse"
    keep_coarse: set[str] = set()
    for path in sorted(coarse_stage.glob("*.csv")):
        by_day: dict[str, list[str]] = {}
        with open(path, encoding="utf-8") as f:
            for line in f:
                d, rest = line.split(",", 1)
                by_day.setdefault(d, []).append(rest)
        for d, lines in by_day.items():
            lines.sort()
            _write_text_if_changed(coarse_dir / f"{d}.csv", "".join(lines))
            keep_coarse.add(f"{d}.csv")

    # 5. universe files with market caps (usa_models.UsaUniverseData), a year at a time
    universe_dir = lean / "universe"
    keep_universe: set[str] = set()
    for path in sorted(universe_stage.glob("*.csv")):
        by_day = {}
        with open(path, encoding="utf-8") as f:
            for line in f:
                d, rest = line.split(",", 1)
                by_day.setdefault(d, []).append(rest)
        for d, lines in by_day.items():
            lines.sort()
            zips.write(universe_dir / f"{d}.zip", f"{d}.csv", UNIVERSE_HEADER + "".join(lines))
            keep_universe.add(f"{d}.zip")

    zips.wait()
    pruned = (prune(universe_dir, "*.zip", keep_universe) + prune(lean / "daily", "*.zip", daily_keep) + prune(lean / "map_files", "*.csv", keep_map)
              + prune(lean / "factor_files", "*.csv", keep_factor) + prune(coarse_dir, "*.csv", keep_coarse))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["permtick", "sid", "tickers", "first_date", "last_date", "active", "exchange", "kind", "name", "cik"])
    w.writerows(sec_rows)
    (root / "securities.csv").write_text(buf.getvalue(), encoding="utf-8")
    (root / "factor_events.csv").write_text(audit.getvalue(), encoding="utf-8")
    if (root / demo.MARKER).exists():
        shutil.copy(root / demo.MARKER, lean / demo.MARKER)
    shutil.rmtree(stage.parent, ignore_errors=True)
    zips.save()
    hourly.build(root)              # the benchmark ETFs' hourly bars, from the daily files just written
    stats = {"tickers": len(tickers), "securities": len(secs), "active": sum(s.active for s in secs),
             "renames_joined": n_joined, "renames_reported": len(renames), "factor_files": len(keep_factor),
             "splits": split_use, "spin_offs": n_spin, "market_caps": _cap_stats(cap, companies.ok),
             "rows_with_fundamentals": f"{100 * fund_rows / max(cap['rows'], 1):.1f}%" if fund else "no SEC fundamentals (usa-lean sec)", "coarse_days": len(keep_coarse), "removed": pruned,
             "first_date": calendar[0], "last_date": calendar[-1]}
    log.info("build: %s", stats)
    if split_use["skipped"]:
        log.warning("build: %d splits skipped: the price never moved by about the split ratio near the ex date "
                    "(factor_events.csv, applied=skipped)", split_use["skipped"])
    return stats
