"""Extra LEAN inputs built from the raw KRX data.

* ``lean/index/krx/daily/{ticker}.zip`` — the main indices (``kospi``, ``kospi200``, ``kosdaq``,
  ``kosdaq150``, ``krx300``) in LEAN's index format (``yyyyMMdd 00:00,o,h,l,c,volume``, levels
  unscaled), for ``AddIndex("KOSPI200", Resolution.Daily, Market.KRX)`` / ``SetBenchmark``.
  LEAN already ships ``Index-krx-[*]`` market hours and symbol properties.
* ``lean/equity/krx/universe/{yyyyMMdd}.zip`` — one file per trading day with every security
  that traded: ``code,market,close,volume,value,market_cap,shares,indices`` (raw KRW, as KRX
  reports them), for a LEAN custom universe (e.g. top N by market cap, or the KOSPI 100 members).
  ``indices`` lists the indices the stock belonged to that day (``kospi100;kospi200``), from
  ``krx-lean krx-members``; empty without those downloads. Only missing or outdated days are
  rewritten.
* ``lean/equity/krx/securities.csv`` — copy of ``securities.csv`` so LEAN-side models can look up
  each code's market (KOSPI / KOSDAQ / KONEX / ETF) for taxes and tick sizes.
"""

from __future__ import annotations

import bisect
import csv
import datetime as dt
import gzip
import io
import logging
import os
import shutil
import zipfile
from pathlib import Path

from krx_lean.krx_api import has_rows

log = logging.getLogger(__name__)

INDEX_TICKERS = {"KOSPI": "kospi", "KOSPI200": "kospi200", "KOSDAQ": "kosdaq",
                 "KOSDAQ150": "kosdaq150", "KRX300": "krx300"}
UNIVERSE_COLUMNS = ["code", "market", "close", "volume", "value", "market_cap", "shares", "indices"]
# A day without its own members file uses the latest earlier one this many days back (members change
# only at rebalances; the latest days may not be downloaded yet).
MEMBERS_CARRY_DAYS = 10


def _zip_one(path: Path, name: str, text: str) -> bool:
    """Write a one-member zip, reproducibly: the member has a fixed timestamp, so the same text
    gives the same bytes, and an unchanged file is left alone (its modification time stays, and
    `lean-install` skips it). Returns True if the file was written."""
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(info, text)
    data = buf.getvalue()
    if path.exists() and path.stat().st_size == len(data) and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def build_lean_indices(root: Path, lean_root: Path, market: str = "krx") -> int:
    n = 0
    for name, ticker in INDEX_TICKERS.items():
        src = root / "index" / f"{name}.csv"
        if not src.exists():
            continue
        lines = []
        with open(src, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                lines.append(f"{r['date']} 00:00,{r['open']},{r['high']},{r['low']},{r['close']},{r['volume'] or 0}")
        _zip_one(lean_root / "index" / market / "daily" / f"{ticker}.zip", f"{ticker}.csv", "\n".join(lines) + "\n")
        n += 1
    return n


def _num(v: str) -> str:
    v = (v or "").replace(",", "").strip()
    return "" if v in ("", "-") else v


def _members_by_day(root: Path) -> dict[str, list[tuple[str, Path]]]:
    """index ticker (kospi200) -> sorted [(date, raw members file)], non-empty files only."""
    out: dict[str, list[tuple[str, Path]]] = {}
    for path in (root / "raw" / "krx_members").glob("*/*/*.csv.gz"):
        if has_rows(path):
            out.setdefault(path.parent.parent.name.lower(), []).append((path.name[:8], path))
    return {k: sorted(v) for k, v in out.items()}


def _members_on(days: list[tuple[str, Path]], date: str) -> Path | None:
    """The members file for ``date``: its own, or the latest one up to MEMBERS_CARRY_DAYS before."""
    i = bisect.bisect_right([d for d, _ in days], date) - 1
    if i < 0:
        return None
    day, path = days[i]
    gap = (dt.datetime.strptime(date, "%Y%m%d") - dt.datetime.strptime(day, "%Y%m%d")).days
    return path if gap <= MEMBERS_CARRY_DAYS else None


def build_universe(root: Path, lean_root: Path, market: str = "krx") -> int:
    """Write universe files for trading days whose raw files are newer than the output."""
    by_date: dict[str, list[Path]] = {}
    for path in (root / "raw" / "krx").glob("*/*/*.csv.gz"):
        by_date.setdefault(path.name[:8], []).append(path)
    members = _members_by_day(root)
    cache: dict[Path, set[str]] = {}
    out_dir = lean_root / "equity" / market / "universe"
    written = 0
    for date, paths in sorted(by_date.items()):
        out = out_dir / f"{date}.zip"
        sources = {index: _members_on(days, date) for index, days in members.items()}
        sources = {index: path for index, path in sources.items() if path}
        if out.exists() and out.stat().st_mtime >= max(p.stat().st_mtime for p in [*paths, *sources.values()]):
            continue
        for path in sources.values():
            if path not in cache:
                with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
                    cache[path] = {r["ISU_SRT_CD"] for r in csv.DictReader(f)}
        rows = []
        for path in sorted(paths):
            board = path.parent.parent.name
            with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    close = _num(r.get("TDD_CLSPRC", ""))
                    if not close or close == "0":
                        continue
                    code = r["ISU_CD"]
                    indices = ";".join(sorted(i for i, p in sources.items() if code in cache[p]))
                    rows.append([code, board, close, _num(r.get("ACC_TRDVOL", "")), _num(r.get("ACC_TRDVAL", "")),
                                 _num(r.get("MKTCAP", "")), _num(r.get("LIST_SHRS", "")), indices])
        if not rows:
            continue  # non-trading day
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(UNIVERSE_COLUMNS)
        w.writerows(sorted(rows))
        _zip_one(out, f"{date}.csv", buf.getvalue())
        written += 1
    return written


def build_lean_extras(root: Path, market: str = "krx") -> dict:
    lean_root = root / "lean"
    stats = {"indices": build_lean_indices(root, lean_root, market),
             "universe_days_written": build_universe(root, lean_root, market)}
    if (root / "securities.csv").exists():
        dst = lean_root / "equity" / market / "securities.csv"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "securities.csv", dst)
    log.info("build: LEAN extras %s", stats)
    return stats
