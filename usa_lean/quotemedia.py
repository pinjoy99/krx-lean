"""Compare the built US data with your own QuoteMedia files (Nasdaq Data Link's end-of-day US
prices, ``QUOTEMEDIA_PRICES.csv``), where both cover the same days.

QuoteMedia has raw and adjusted prices (splits and dividends) for each ticker and day; this
checks the build's renames, splits, dividends and spin-offs against them:

* **Checkpoints**: the first trading day of each month both sources have.
* For each security and each pair of consecutive checkpoints, the build's adjusted return
  (raw close x LEAN's price and split factors, as LEAN's default ``ADJUSTED`` mode computes it)
  is compared with QuoteMedia's ``adj_close`` return for the ticker the security has at the end
  of the pair (QuoteMedia keeps a renamed company's history under its newer ticker).
* A pair is compared only when the raw closes agree (within 1%) at both ends; otherwise the two
  sources mean different companies or prices there (a reused ticker), counted separately.
* **Coverage**: QuoteMedia tickers trading on a checkpoint that the build has no security for.

Writes ``reports/quotemedia-pairs.csv`` (every pair differing by more than 2%, worst first) and
``reports/quotemedia-missing.csv``, and returns a summary. Reads the 6 GB file once (a few minutes).
"""

from __future__ import annotations

import bisect
import csv
import io
import logging
import math
import zipfile
from pathlib import Path

from usa_lean import build

log = logging.getLogger(__name__)

RAW_TOLERANCE = 0.01
BANDS = (0.005, 0.02, 0.10)


def checkpoints(root: Path) -> list[str]:
    """The first trading day of each month in the build (from its coarse files)."""
    days = sorted(p.stem for p in (root / "lean" / "equity" / "usa" / "fundamental" / "coarse").glob("*.csv"))
    out, month = [], ""
    for d in days:
        if d[:6] != month:
            out.append(d)
            month = d[:6]
    return out


def qm_ticker(ticker: str, known: set[str]) -> str:
    """The QuoteMedia spelling of an Alpaca ticker (BRK.B may be BRK_B or BRKB there)."""
    for t in (ticker, ticker.replace(".", "_"), ticker.replace(".", "-"), ticker.replace(".", "")):
        if t in known:
            return t
    return ticker


def read_quotemedia(path: Path, dates: set[str], since: str) -> tuple[dict, dict]:
    """((ticker, yyyymmdd) -> (close, adj_close)) on ``dates``, and ticker -> [(yyyymmdd,
    dividend, split)] for every day with a dividend or a split."""
    prices: dict[tuple[str, str], tuple[float, float]] = {}
    events: dict[str, list[tuple[str, float, float]]] = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        head = f.readline().strip().split(",")
        col = {name: i for i, name in enumerate(head)}
        ti, di, ci, ai = col["ticker"], col["date"], col["close"], col["adj_close"]
        dv, sp = col.get("dividend"), col.get("split")
        for n, line in enumerate(f, 1):
            r = line.rstrip("\n").split(",")
            if len(r) < len(head):
                continue
            d = r[di].replace("-", "")
            if d in dates:
                try:
                    prices[(r[ti], d)] = (float(r[ci]), float(r[ai]))
                except ValueError:
                    pass
            if d < since:
                continue
            div = r[dv] if dv is not None else ""
            spl = r[sp] if sp is not None else ""
            if (div and div not in ("0", "0.0")) or (spl and spl not in ("1", "1.0")):
                try:
                    events.setdefault(r[ti], []).append((d, float(div or 0), float(spl or 1)))
                except ValueError:
                    pass
            if n % 10_000_000 == 0:
                log.info("quotemedia: %d rows read", n)
    return prices, events


def read_map(path: Path) -> list[tuple[str, str]]:
    return [(r[0], r[1].upper()) for r in csv.reader(path.read_text(encoding="utf-8").splitlines()) if len(r) >= 2]


def ticker_on(rows: list[tuple[str, str]], d: str) -> str | None:
    """The ticker a map file gives for date ``d`` (rows: ``date until which ticker``), or None
    outside the security's life."""
    if not rows or d < rows[0][0] or d > rows[-1][0]:
        return None
    return rows[bisect.bisect_left([r[0] for r in rows], d)][1]


class Closes:
    """Raw closes on the checkpoints, per ticker, from the daily zips."""

    def __init__(self, lean: Path, dates: set[str]):
        self.lean, self.dates, self.cache = lean, dates, {}

    def get(self, ticker: str, d: str) -> float | None:
        if ticker not in self.cache:
            out = {}
            path = self.lean / "daily" / f"{build.file_name(ticker)}.zip"
            if path.exists():
                with zipfile.ZipFile(path) as z:
                    for line in z.read(z.namelist()[0]).decode().splitlines():
                        if line[:8] in self.dates:
                            out[line[:8]] = int(line.split(",")[4]) / 10000
            self.cache[ticker] = out
        return self.cache[ticker].get(d)


def compare(root: Path, prices_path: Path) -> dict:
    lean = root / "lean" / "equity" / "usa"
    dates = checkpoints(root)
    if not dates:
        raise SystemExit(f"no build under {lean}: run `usa-lean build` first")
    qm, qm_events = read_quotemedia(prices_path, set(dates), dates[0])
    known = {t for t, _ in qm}
    qm_dates = sorted({d for _, d in qm})
    dates = [d for d in dates if qm_dates and qm_dates[0] <= d <= qm_dates[-1]]
    if len(dates) < 2:
        raise SystemExit("the build and the QuoteMedia file share fewer than two months")
    closes = Closes(lean, set(dates))
    position = {d: i for i, d in enumerate(dates)}
    our_events: dict[str, list[str]] = {}
    if (root / "factor_events.csv").exists():
        with open(root / "factor_events.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                our_events.setdefault(r["permtick"], []).append(
                    f"{r['date']} {r['type']} {float(r['ratio']):.4g}{' ' + r['applied'] if r.get('applied') else ''}")
    stats = {"months": len(dates), "first": dates[0], "last": dates[-1], "securities": 0, "pairs": 0,
             "raw_mismatch": 0, "not_in_quotemedia": 0, "within": {f"{b:.1%}": 0 for b in BANDS}, "beyond_10%": 0}
    bad = []
    matched: set[tuple[str, str]] = set()
    worst: dict[str, float] = {}
    for path in sorted((lean / "map_files").glob("*.csv")):
        permtick = path.stem.upper()
        rows = read_map(path)
        factor_path = lean / "factor_files" / path.name
        factor = build.factors_on([r.split(",") for r in factor_path.read_text().splitlines()] if factor_path.exists() else [])
        points = []
        for d in dates:
            t = ticker_on(rows, d)
            raw = closes.get(t, d) if t else None
            if raw:
                pf, sf = factor(d)
                points.append((d, t, raw, raw * float(pf) * float(sf)))
                for name in (t, rows[-1][1]):      # QuoteMedia files a renamed company under either
                    matched.add((qm_ticker(name, known), d))
        if len(points) < 2:
            continue
        stats["securities"] += 1
        compared = False
        for (d1, t1, raw1, adj1), (d2, t2, raw2, adj2) in zip(points, points[1:]):
            if position[d2] - position[d1] != 1:
                continue
            q = qm_ticker(t2, known)
            a, b = qm.get((q, d1)), qm.get((q, d2))
            if not a or not b:
                stats["not_in_quotemedia"] += 1
                continue
            if abs(a[0] / raw1 - 1) > RAW_TOLERANCE or abs(b[0] / raw2 - 1) > RAW_TOLERANCE or not a[1] or not b[1]:
                stats["raw_mismatch"] += 1
                continue
            compared = True
            stats["pairs"] += 1
            ours, theirs = adj2 / adj1, b[1] / a[1]
            diff = abs(math.log(ours / theirs))
            for band in BANDS:
                if diff <= band:
                    stats["within"][f"{band:.1%}"] += 1
            if diff > BANDS[-1]:
                stats["beyond_10%"] += 1
            if diff > 0.02:
                worst[permtick] = max(worst.get(permtick, 0), diff)
                bad.append({"permtick": permtick, "from": d1, "to": d2, "tickers": t1 if t1 == t2 else f"{t1}->{t2}",
                            "ours": round(ours, 4), "quotemedia": round(theirs, 4), "diff_pct": round((ours / theirs - 1) * 100, 2),
                            "our_events": "; ".join(e for e in our_events.get(permtick, []) if d1 < e[:8] <= d2),
                            "quotemedia_events": "; ".join(f"{d} div {dv:g} split {sp:g}" for d, dv, sp in qm_events.get(q, [])
                                                           if d1 < d <= d2)})
        stats["compared_securities"] = stats.get("compared_securities", 0) + compared
    stats["securities_off_by_2%"] = len(worst)
    bad.sort(key=lambda r: -abs(math.log(1 + r["diff_pct"] / 100)))
    in_range = set(dates)
    missing = sorted({(t, d) for t, d in qm if (t, d) not in matched and d in in_range})
    by_ticker: dict[str, list[str]] = {}
    for t, d in missing:
        by_ticker.setdefault(t, []).append(d)
    stats["quotemedia_tickers_missing"] = len(by_ticker)
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    _write(reports / "quotemedia-pairs.csv", bad, ["permtick", "from", "to", "tickers", "ours", "quotemedia",
                                                   "diff_pct", "our_events", "quotemedia_events"])
    _write(reports / "quotemedia-missing.csv",
           [{"ticker": t, "months": len(ds), "first": ds[0], "last": ds[-1]} for t, ds in sorted(by_ticker.items(), key=lambda x: -len(x[1]))],
           ["ticker", "months", "first", "last"])
    stats["worst"] = bad[:25]
    stats["missing_sample"] = [(t, len(ds), ds[0], ds[-1]) for t, ds in sorted(by_ticker.items(), key=lambda x: -len(x[1]))[:15]]
    return stats


def _write(path: Path, rows: list[dict], fields: list[str]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")


def print_summary(stats: dict) -> None:
    p = stats["pairs"] or 1
    print(f"months {stats['months']} ({stats['first']}..{stats['last']}), securities with data in both: "
          f"{stats.get('compared_securities', 0)} of {stats['securities']}")
    print(f"month-to-month adjusted returns compared: {stats['pairs']}")
    for band, n in stats["within"].items():
        print(f"  within {band:>5}: {n:8} ({n / p:.2%})")
    print(f"  beyond 10%: {stats['beyond_10%']:8} ({stats['beyond_10%'] / p:.2%})")
    print(f"pairs skipped: raw closes differ (another company or price) {stats['raw_mismatch']}, "
          f"ticker not in QuoteMedia {stats['not_in_quotemedia']}")
    print(f"securities with a month off by more than 2%: {stats['securities_off_by_2%']}")
    print("worst pairs (reports/quotemedia-pairs.csv has all):")
    for r in stats["worst"]:
        print(f"  {r['permtick']:8} {r['from']}->{r['to']} {r['tickers']:12} ours {r['ours']:<8} qm {r['quotemedia']:<8} "
              f"{r['diff_pct']:+.1f}% | ours: {r['our_events'] or '-'} | qm: {r['quotemedia_events'][:120] or '-'}")
    print(f"QuoteMedia tickers trading on a checkpoint with no security here: {stats['quotemedia_tickers_missing']} "
          "(reports/quotemedia-missing.csv); most months:")
    for t, n, first, last in stats["missing_sample"]:
        print(f"  {t:10} {n:4} months {first}..{last}")
