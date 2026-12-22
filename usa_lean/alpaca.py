"""Download US daily bars, corporate actions and the asset list from Alpaca (a free account).

Keys: ``ALPACA_PAPER_KEY_ID`` and ``ALPACA_PAPER_SECRET_KEY``, an Alpaca **paper** account's keys
(they also work for market data). Only two hosts are used: ``data.alpaca.markets`` (market data)
and ``paper-api.alpaca.markets`` (the asset list); never the real-money trading host.

Raw files, kept as Alpaca sends them so the build can change without downloading again:

* ``raw/alpaca/assets/{YYYYMM}.json.gz``: ``{"active": [...], "inactive": [...]}``, every
  ``us_equity`` asset (rewritten on each run during the month).
* ``raw/alpaca/bars/{YYYY}/{YYYYMM}.csv.gz``: the daily bars of every symbol in one month,
  ``symbol,date,open,high,low,close,volume,trades,vwap``. Raw prices (``adjustment=raw``), the
  consolidated feed (``feed=sip``), and each ticker exactly as it traded (``asof=-``: no symbol
  mapping, so FB's bars stay under FB after it became META). The build turns ticker histories
  into securities with LEAN's map files.
* ``raw/alpaca/actions/{YYYY}/{YYYYMM}.json.gz``: corporate actions in one month, as returned
  (``{"forward_splits": [...], "cash_dividends": [...], "name_changes": [...], ...}``).

History starts in January 2016 (Alpaca's free history). Months in the last RECENT_DAYS days are
fetched again on every run: the current month grows daily, and late corrections arrive.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import json
import logging
import os
import re
from pathlib import Path

import requests

from krx_lean.client import Client, redact

log = logging.getLogger(__name__)

DATA_URL = "https://data.alpaca.markets"
PAPER_URL = "https://paper-api.alpaca.markets"
FIRST_MONTH = "201601"
RECENT_DAYS = 10
# Symbols per bars request: about 21 bars each in a month, so one page (10,000 bars) per request.
BATCH = 400
# Listing exchanges as Alpaca names them -> LEAN's exchange codes (map files' third column).
EXCHANGES = {"NYSE": "N", "NASDAQ": "Q", "ARCA": "P", "AMEX": "A", "BATS": "Z"}
# What a US exchange ticker looks like: letters, then optional ".X" class or suffix parts (BRK.B,
# AACT.U). Alpaca's inactive assets also hold CUSIP-like placeholders for contingent value rights
# and escrow shares (003CVR016, 021993365): never traded on an exchange, and refused by the bars API.
TICKER = re.compile(r"[A-Z]{1,6}(\.[A-Z]{1,4})*")
BAR_FIELDS = ("symbol", "date", "open", "high", "low", "close", "volume", "trades", "vwap")

try:
    from zoneinfo import ZoneInfo
    NEW_YORK = ZoneInfo("America/New_York")
except Exception:   # no time zone database: Eastern standard time is close enough here
    NEW_YORK = dt.timezone(dt.timedelta(hours=-5))


class AlpacaError(Exception):
    """An error answer from Alpaca that retrying won't fix (keys, permissions)."""


class BadRequest(Exception):
    """Alpaca rejected the request's parameters (400 or 422), e.g. a malformed symbol."""


def keys_from_env() -> tuple[str, str]:
    return (os.environ.get("ALPACA_PAPER_KEY_ID", "").strip(),
            os.environ.get("ALPACA_PAPER_SECRET_KEY", "").strip())


class AlpacaClient(Client):
    def __init__(self, key_id: str, secret: str, min_interval: float = 0.35,
                 data_url: str = DATA_URL, paper_url: str = PAPER_URL):
        # 0.35 s between requests: about 170 a minute, under the free plan's 200
        super().__init__(base_url=data_url, min_interval=min_interval)
        self.paper_url = paper_url.rstrip("/")
        self.secrets = (key_id, secret)
        self.rejected: set[str] = set()     # symbols Alpaca refused: not asked again
        self.session.headers.update({"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret,
                                     "Accept": "application/json"})

    def request(self, url: str, params: dict) -> dict | list:
        self._throttle()
        resp = self.session.get(url, params=params, timeout=self.timeout)
        if resp.status_code == 403 and "subscription" in resp.text:
            raise AlpacaError(f"Alpaca's plan refused the request (403: {redact(resp.text[:200], *self.secrets)})")
        if resp.status_code in (401, 403):
            raise AlpacaError(f"Alpaca refused the request ({resp.status_code}: {redact(resp.text[:200], *self.secrets)}); "
                              "check ALPACA_PAPER_KEY_ID / ALPACA_PAPER_SECRET_KEY (an Alpaca paper account's keys)")
        if resp.status_code in (400, 422):
            raise BadRequest(f"{resp.status_code}: {redact(resp.text[:300], *self.secrets)}")
        resp.raise_for_status()
        return resp.json()

    def assets(self, status: str) -> list[dict]:
        out = self.request(f"{self.paper_url}/v2/assets", {"status": status, "asset_class": "us_equity"})
        if not isinstance(out, list):
            raise AlpacaError(f"unexpected asset list answer: {str(out)[:200]}")
        return out

    def bars(self, symbols: list[str], start: str, end: str) -> list[dict]:
        """Daily bars of ``symbols`` from ``start`` to ``end`` (YYYY-MM-DD, both included) as
        rows of BAR_FIELDS. A batch with a symbol Alpaca rejects is split until the bad symbol is
        alone; that symbol is skipped with a warning, and left out of later requests."""
        symbols = [s for s in symbols if s not in self.rejected]
        if not symbols:
            return []
        try:
            return self._bars(symbols, start, end)
        except BadRequest as e:
            if len(symbols) == 1:
                log.warning("bars: Alpaca rejected %s (%s), skipped", symbols[0], e)
                self.rejected.add(symbols[0])
                return []
            half = len(symbols) // 2
            return self.bars(symbols[:half], start, end) + self.bars(symbols[half:], start, end)

    def _bars(self, symbols: list[str], start: str, end: str) -> list[dict]:
        rows: list[dict] = []
        params = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start, "end": bars_end(end),
                  "adjustment": "raw", "feed": "sip", "asof": "-", "limit": 10000, "sort": "asc"}
        while True:
            page = self.request(f"{self.base_url}/v2/stocks/bars", params)
            for sym, bars in (page.get("bars") or {}).items():
                for b in bars:
                    rows.append({"symbol": sym, "date": bar_date(b["t"]), "open": b["o"], "high": b["h"],
                                 "low": b["l"], "close": b["c"], "volume": b["v"], "trades": b.get("n", ""),
                                 "vwap": b.get("vw", "")})
            token = page.get("next_page_token")
            if not token:
                return rows
            params["page_token"] = token

    def actions(self, start: str, end: str) -> dict[str, list]:
        """Every corporate action dated ``start``..``end``, merged over pages: type -> records."""
        out: dict[str, list] = {}
        params = {"start": start, "end": end, "limit": 1000, "sort": "asc"}
        while True:
            page = self.request(f"{self.base_url}/v1/corporate-actions", params)
            for kind, records in (page.get("corporate_actions") or {}).items():
                out.setdefault(kind, []).extend(records)
            token = page.get("next_page_token")
            if not token:
                return out
            params["page_token"] = token


def client_from_env(min_interval: float = 0.35) -> AlpacaClient:
    key, secret = keys_from_env()
    if not key or not secret:
        raise SystemExit("ALPACA_PAPER_KEY_ID and ALPACA_PAPER_SECRET_KEY are not set "
                         "(an Alpaca paper account's API keys; see docs/dev/9-usa-data.md)")
    return AlpacaClient(key, secret, min_interval=min_interval, data_url=DATA_URL, paper_url=PAPER_URL)


def bar_date(t: str) -> str:
    """Alpaca stamps a daily bar at midnight New York time in UTC ('2016-01-04T05:00:00Z'),
    which is the same calendar day: the first 10 characters, as YYYYMMDD."""
    return t[:10].replace("-", "")


# ---- months and paths

def months(first: str, last: str):
    y, m = int(first[:4]), int(first[4:6])
    while f"{y:04d}{m:02d}" <= last:
        yield f"{y:04d}{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def month_range(month: str, last_day: dt.date) -> tuple[str, str]:
    """First and last day of ``month`` as YYYY-MM-DD, the last capped at ``last_day``."""
    first = dt.date(int(month[:4]), int(month[4:]), 1)
    nxt = dt.date(first.year + (first.month == 12), first.month % 12 + 1, 1)
    return first.isoformat(), min(nxt - dt.timedelta(days=1), last_day).isoformat()


def bars_end(end: str, now: dt.datetime | None = None) -> str:
    """The ``end`` to send for bars up to the day ``end`` (YYYY-MM-DD). Alpaca reads a plain date as
    the end of that day, and the free plan refuses SIP data of the last 15 minutes, so today's
    date (after 20:00 in New York, when today's bar is final) is sent as 16 minutes ago."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if end < now.astimezone(NEW_YORK).date().isoformat():
        return end
    return (now - dt.timedelta(minutes=16)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def last_complete_day(now: dt.datetime | None = None) -> dt.date:
    """The latest US trading day whose daily bar is final: today in New York after 20:00 (the end
    of after-hours trading), else yesterday. The free plan also refuses the last 15 minutes."""
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(NEW_YORK)
    return now.date() if now.hour >= 20 else now.date() - dt.timedelta(days=1)


def assets_path(root: Path, month: str) -> Path:
    return root / "raw" / "alpaca" / "assets" / f"{month}.json.gz"


def bars_path(root: Path, month: str) -> Path:
    return root / "raw" / "alpaca" / "bars" / month[:4] / f"{month}.csv.gz"


def actions_path(root: Path, month: str) -> Path:
    return root / "raw" / "alpaca" / "actions" / month[:4] / f"{month}.json.gz"


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)


def read_json(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def write_bars(path: Path, rows: list[dict]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=BAR_FIELDS, lineterminator="\n")
    w.writeheader()
    w.writerows(sorted(rows, key=lambda r: (r["symbol"], r["date"])))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        f.write(buf.getvalue())
    os.replace(tmp, path)


def latest_assets(root: Path) -> dict | None:
    files = sorted((root / "raw" / "alpaca" / "assets").glob("*.json.gz"))
    return read_json(files[-1]) if files else None


# ---- downloads

def scrape_assets(client: AlpacaClient, root: Path, today: dt.date | None = None) -> dict:
    today = today or dt.datetime.now(NEW_YORK).date()
    data = {"active": client.assets("active"), "inactive": client.assets("inactive")}
    write_json(assets_path(root, today.strftime("%Y%m")), data)
    stats = {k: len(v) for k, v in data.items()}
    log.info("assets: %s", stats)
    return stats


def scrape_actions(client: AlpacaClient, root: Path, start: str | None = None, end: str | None = None,
                   force: bool = False, last_day: dt.date | None = None) -> dict:
    last_day = last_day or last_complete_day()
    recent = (last_day - dt.timedelta(days=RECENT_DAYS)).strftime("%Y%m")
    stats = {"fetched": 0, "skipped": 0, "records": 0}
    for month in months(max(start or FIRST_MONTH, FIRST_MONTH), end or last_day.strftime("%Y%m")):
        path = actions_path(root, month)
        if path.exists() and not force and month < recent:
            stats["skipped"] += 1
            continue
        data = client.actions(*month_range(month, last_day))
        write_json(path, data)
        stats["fetched"] += 1
        stats["records"] += sum(len(v) for v in data.values())
    log.info("actions: %s", stats)
    return stats


def listed_symbols(root: Path) -> set[str]:
    """Tickers from Alpaca's asset list: listed active assets, all inactive ones (a delisted stock
    is often moved to OTC before Alpaca marks it inactive), and renamed tickers (FB). Before 0.0.52
    this was the whole download list (see ``symbols_to_fetch``)."""
    assets = latest_assets(root)
    if assets is None:
        raise SystemExit("no asset list yet: run `usa-lean assets` first")
    out = {a["symbol"] for a in assets.get("active", []) if a.get("exchange") in EXCHANGES}
    out |= {a["symbol"] for a in assets.get("inactive", []) if a.get("exchange") != "CRYPTO"}
    for path in (root / "raw" / "alpaca" / "actions").glob("*/*.json.gz"):
        for r in read_json(path).get("name_changes", []):
            if r.get("old_symbol"):
                out.add(r["old_symbol"])
    return out


def action_symbols(root: Path) -> set[str]:
    """Every ticker any corporate action names: the acquired company of a merger, a spin-off's
    source, a removed worthless stock, ... Alpaca's asset list keeps a delisted stock only under a
    placeholder symbol (a CUSIP), so these are where most delisted tickers come from."""
    out: set[str] = set()
    for path in (root / "raw" / "alpaca" / "actions").glob("*/*.json.gz"):
        for records in read_json(path).values():
            for r in records:
                out.update(v for k, v in r.items() if k.endswith("symbol") and isinstance(v, str))
    return out


def extra_symbols_path(root: Path) -> Path:
    return root / "raw" / "alpaca" / "extra-symbols.txt"


def add_symbols(root: Path, source: Path) -> int:
    """Add tickers from a file to the download list (``extra-symbols.txt``): one per line, or a
    CSV with a ``ticker`` or ``symbol`` column (QuoteMedia's ticker list, or the
    ``reports/quotemedia-missing.csv`` of ``compare-quotemedia``). QuoteMedia's BRK_B is written
    BRK.B; its preferred shares, warrants and units (AHT_P_D, ..._WS, ..._U) are left out. Returns
    the number of new tickers."""
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    head = [h.strip().lower() for h in lines[0].split(",")] if lines else []
    col = next((head.index(c) for c in ("ticker", "symbol") if c in head), None)
    rows = [l.split(",") for l in (lines[1:] if col is not None else lines)]
    found = set()
    for r in rows:
        t = r[col if col is not None else 0].strip().strip('"').upper()
        if "_P" in t or t.endswith(("_W", "_WS", "_U", "_R", "_RT")):
            continue
        t = t.replace("_", ".")
        if TICKER.fullmatch(t):
            found.add(t)
    path = extra_symbols_path(root)
    known = set(path.read_text(encoding="utf-8").split()) if path.exists() else set()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{t}\n" for t in sorted(known | found)), encoding="utf-8")
    return len(found - known)


def extra_names_path(root: Path) -> Path:
    return root / "raw" / "alpaca" / "extra-names.csv"


def add_names(root: Path, source: Path) -> int:
    """Company names for tickers Alpaca's asset list has no name for (delisted ones), from a CSV
    with a ``ticker``/``symbol`` column and a ``company_name``/``name``/``security name`` column
    (QuoteMedia's ticker list). Kept in ``extra-names.csv``; the build uses them to find the
    company at SEC. Returns the number of names added or changed."""
    with open(source, encoding="utf-8", errors="replace", newline="") as f:
        rows = list(csv.reader(f))
    head = [h.strip().lower() for h in rows[0]] if rows else []
    tcol = next((head.index(c) for c in ("ticker", "symbol") if c in head), None)
    ncol = next((head.index(c) for c in ("company_name", "name", "security name", "company") if c in head), None)
    if tcol is None or ncol is None:
        raise SystemExit(f"{source}: needs a ticker (or symbol) column and a company_name (or name) column")
    path = extra_names_path(root)
    known = {}
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            known = {r["ticker"]: r["name"] for r in csv.DictReader(f)}
    n = 0
    for r in rows[1:]:
        if len(r) <= max(tcol, ncol):
            continue
        t, name = r[tcol].strip().upper(), r[ncol].strip()
        if "_P" in t or not name:
            continue
        t = t.replace("_", ".")
        if TICKER.fullmatch(t) and known.get(t) != name:
            known[t] = name
            n += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["ticker", "name"])
    w.writerows(sorted(known.items()))
    path.write_text(buf.getvalue(), encoding="utf-8")
    return n


def known_names(root: Path, assets: bool = True) -> dict[str, str]:
    """ticker -> company name: ``extra-names.csv``, then (``assets``) every saved asset list, the
    latest last (a delisted stock keeps the name it had while listed)."""
    names: dict[str, str] = {}
    path = extra_names_path(root)
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            names.update((r["ticker"], r["name"]) for r in csv.DictReader(f))
    for p in sorted((root / "raw" / "alpaca" / "assets").glob("*.json.gz")) if assets else []:
        a = read_json(p)
        for status in ("inactive", "active"):
            names.update((x["symbol"], x["name"]) for x in a.get(status, []) if x.get("name") and x.get("symbol"))
    return names


def symbols_to_fetch(root: Path) -> list[str]:
    """Every ticker to ask for: the asset list's, every ticker a corporate action names, and the
    extra ones added with ``usa-lean add-symbols``; less the ones Alpaca refused before."""
    out = listed_symbols(root) | action_symbols(root)
    if extra_symbols_path(root).exists():
        out |= set(extra_symbols_path(root).read_text(encoding="utf-8").split())
    rejected = set(rejected_path(root).read_text(encoding="utf-8").split()) if rejected_path(root).exists() else set()
    return sorted(s for s in out if s and TICKER.fullmatch(s) and s not in rejected)


def fetched_path(root: Path) -> Path:
    """The tickers every month file on disk was asked for, one per line."""
    return root / "raw" / "alpaca" / "bars" / "symbols.txt"


def read_bars(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _save_rejected(client: "AlpacaClient", root: Path) -> None:
    if client.rejected:
        known = set(rejected_path(root).read_text(encoding="utf-8").split()) if rejected_path(root).exists() else set()
        rejected_path(root).write_text("".join(f"{s}\n" for s in sorted(known | client.rejected)), encoding="utf-8")


def rejected_path(root: Path) -> Path:
    """Symbols Alpaca refused in earlier runs, one per line: not asked again."""
    return root / "raw" / "alpaca" / "rejected-symbols.txt"


def scrape_bars(client: AlpacaClient, root: Path, symbols: list[str] | None = None, start: str | None = None,
                end: str | None = None, force: bool = False, last_day: dt.date | None = None) -> dict:
    """Fetch each month in [start, end] (YYYYMM) not on disk yet, plus recent months again; and in
    months on disk, the tickers added to the list since they were fetched (``fetched_path``)."""
    last_day = last_day or last_complete_day()
    tracked = symbols is None
    symbols = symbols if symbols is not None else symbols_to_fetch(root)
    new: list[str] = []
    if tracked:
        done = (set(fetched_path(root).read_text(encoding="utf-8").split()) if fetched_path(root).exists()
                else listed_symbols(root))        # what months fetched before 0.0.52 were asked for
        new = [s for s in symbols if s not in done]
    recent = (last_day - dt.timedelta(days=RECENT_DAYS)).strftime("%Y%m")
    stats = {"fetched": 0, "skipped": 0, "bars": 0, "symbols": len(symbols), "new_symbols": len(new), "added_to": 0}
    try:   # one request that must work: if Alpaca rejects it, stop instead of skipping every symbol
        client._bars(["SPY"], "2016-01-04", "2016-01-08")
    except BadRequest as e:
        raise AlpacaError(f"Alpaca rejected a daily bars request for SPY ({e}): run `usa-lean check`") from e
    wanted = list(months(max(start or FIRST_MONTH, FIRST_MONTH), end or last_day.strftime("%Y%m")))
    on_disk = [m for m in wanted if m < recent and not force and bars_path(root, m).exists()]
    if new and on_disk:
        added_to, n = backfill(client, root, new, on_disk, last_day)
        stats["added_to"] += added_to
        stats["bars"] += n
    for month in wanted:
        path = bars_path(root, month)
        first, last = month_range(month, last_day)
        if month in on_disk:
            stats["skipped"] += 1
            continue
        rows: list[dict] = []
        for i in range(0, len(symbols), BATCH):
            rows += client.bars(symbols[i:i + BATCH], first, last)
        write_bars(path, rows)
        _save_rejected(client, root)
        stats["fetched"] += 1
        stats["bars"] += len(rows)
        stats["rejected"] = len(client.rejected)
        log.info("bars: %s: %d bars, %d symbols", month, len(rows), len({r["symbol"] for r in rows}))
    if tracked:
        fetched_path(root).parent.mkdir(parents=True, exist_ok=True)
        fetched_path(root).write_text("".join(f"{s}\n" for s in symbols), encoding="utf-8")
    log.info("bars: %s", stats)
    return stats


BACKFILL_FLUSH = 2_000_000      # bars held in memory before they are written into the months


def backfill(client: AlpacaClient, root: Path, new: list[str], on_disk: list[str], last_day: dt.date) -> tuple[int, int]:
    """Bars of tickers added to the list (``new``) for the months already on disk: one request
    per batch of tickers over all those months (Alpaca pages through them), not one per month,
    then only the months that got bars are rewritten. A ticker's rows already in a month (from an
    interrupted earlier run) are replaced. Returns (months rewritten, bars added)."""
    first, last = month_range(on_disk[0], last_day)[0], month_range(on_disk[-1], last_day)[1]
    have = set(on_disk)
    pending: dict[str, list[dict]] = {}
    asked: set[str] = set()
    touched: set[str] = set()
    total = held = 0

    def flush() -> None:
        nonlocal held
        for month, rows in sorted(pending.items()):
            path = bars_path(root, month)
            write_bars(path, [r for r in read_bars(path) if r["symbol"] not in asked] + rows)
            touched.add(month)
        log.info("bars: %d new tickers so far: %d bars written into %d months", len(asked), held, len(pending))
        pending.clear()
        asked.clear()
        held = 0

    for i in range(0, len(new), BATCH):
        batch = new[i:i + BATCH]
        rows = client.bars(batch, first, last)
        asked.update(batch)
        for r in rows:
            if r["date"][:6] in have:
                pending.setdefault(r["date"][:6], []).append(r)
                held += 1
                total += 1
        _save_rejected(client, root)
        if held >= BACKFILL_FLUSH:
            flush()
    if pending or asked:
        flush()
    log.info("bars: %d tickers added to the list: %d bars in %d of the %d months on disk",
             len(new), total, len(touched), len(on_disk))
    return len(touched), total


# ---- a check of what this account gets, before a long download

def check(client: AlpacaClient) -> list[tuple[str, bool, str]]:
    """(name, ok, detail) for each assumption the pipeline makes about Alpaca."""
    out = []

    def run(name, fn):
        try:
            ok, detail = fn()
        except (AlpacaError, BadRequest, requests.RequestException) as e:
            ok, detail = False, f"{type(e).__name__}: {redact(e, *client.secrets)}"
        out.append((name, ok, detail))

    def account():
        a = client.request(f"{client.paper_url}/v2/account", {})
        number = str(a.get("account_number", ""))
        return number.startswith("PA"), f"{number[:4]}… {a.get('status')} {a.get('currency')} (paper accounts start with PA)"

    def history():
        n16 = len(client._bars(["SPY"], "2016-01-04", "2016-01-08"))
        return n16 == 5, f"SPY 2016-01-04..08: {n16} bars (expect 5)"

    def no_mapping():
        fb = client._bars(["FB"], "2021-01-04", "2021-01-08")
        meta = client._bars(["META"], "2021-01-04", "2021-01-08")
        same = bool(fb) and [r["close"] for r in fb] == [r["close"] for r in meta]
        return bool(fb) and not same, (f"FB 2021-01-04..08: {len(fb)} bars; META same days: {len(meta)} bars, "
                                       + ("the same prices: Alpaca mapped the tickers" if same else "not FB's prices"))

    def delisted():
        n = len(client._bars(["SIVB", "TWX"], "2018-06-01", "2023-03-10"))
        return n > 100, f"SIVB and TWX 2018-06..2023-03: {n} bars"

    def batch_with_bad_symbol():
        rows = client.bars(["SPY", "QQQ", "NOT A SYMBOL"], "2025-04-07", "2025-04-11")
        return len({r["symbol"] for r in rows}) == 2, f"SPY, QQQ and a bad symbol: bars for {sorted({r['symbol'] for r in rows})}"

    def splits():
        a = client.actions("2024-06-01", "2024-06-30")
        nvda = [r for r in a.get("forward_splits", []) if r.get("symbol") == "NVDA"]
        return bool(nvda), (f"NVDA 10:1 split June 2024: {nvda[:1] or 'not found'}; types: {sorted(a)}; "
                            f"a dividend: {a.get('cash_dividends', [])[:1]}")

    def renames():
        a = client.actions("2022-06-01", "2022-06-30")
        meta = [r for r in a.get("name_changes", []) if r.get("new_symbol") == "META"]
        return bool(meta), f"FB -> META June 2022: {meta[:1] or 'not found'}"

    def actions_history():
        a = client.actions("2016-01-01", "2016-01-31")
        n = sum(len(v) for v in a.values())
        return n > 0, f"corporate actions in January 2016: {n} ({', '.join(f'{k} {len(v)}' for k, v in sorted(a.items()))})"

    def assets():
        act, ina = client.assets("active"), client.assets("inactive")
        by_ex: dict[str, int] = {}
        for a in act:
            by_ex[a.get("exchange", "?")] = by_ex.get(a.get("exchange", "?"), 0) + 1
        return bool(act) and bool(ina), f"{len(act)} active ({by_ex}), {len(ina)} inactive"

    for name, fn in [("paper account", account), ("history from 2016", history),
                     ("tickers as traded (asof=-)", no_mapping), ("delisted tickers", delisted),
                     ("a bad symbol in a batch", batch_with_bad_symbol), ("splits", splits),
                     ("renames", renames), ("corporate actions from 2016", actions_history),
                     ("asset list", assets)]:
        run(name, fn)
    return out
