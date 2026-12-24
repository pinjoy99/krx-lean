"""One-off copy of other KRX Open API data before the service ends on 2027-01-29 (``krx-archive``).

Futures, options, derivatives and bond indices, the KRX index series, government bonds and gold
until 2019-12-31 (data.go.kr is expected to have later days), and one security-master snapshot a
month until today (data.go.kr has no listing date, share class or par value). Nothing in the build
reads these files yet: they are only kept, all fields as returned, as
``raw/krx_archive/{dataset}/{YYYY}/{YYYYMMDD}.csv.gz``.

KRX's terms (제11조 ③) say information from the API can't be used once the agreement has ended. So
nothing is saved unless the caller confirms KRX allows later use (``--krx-allows-later-use``).

The terms also allow 10,000 requests a day per key: the requests of each Korean day are counted in
``raw/krx_archive/requests.json``, and a run stops at the limit to go on the next day.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from krx_lean import krx_api

log = logging.getLogger(__name__)

SUBDIR = "krx_archive"
LAST_DATE = "20191231"             # data.go.kr's stock and index data start on 2020-01-02
SERVICE_END = "20270129"
MAX_REQUESTS = 9000                # a day; KRX allows 10,000, the daily update needs some too


@dataclass(frozen=True)
class Dataset:
    endpoint: str
    service: str                   # its name on openapi.krx.co.kr, for the approval
    first: str = "20100104"
    monthly: bool = False          # one snapshot a month, until today


# In order of priority. First dates are the ones KRX's service list gives.
DATASETS = {
    "futures": Dataset("drv/fut_bydd_trd", "선물 일별매매정보 (주식선물外)"),
    "options": Dataset("drv/opt_bydd_trd", "옵션 일별매매정보 (주식옵션外)"),
    "index_derivatives": Dataset("idx/drvprod_dd_trd", "파생상품지수 시세정보"),
    "master_kospi": Dataset("sto/stk_isu_base_info", "유가증권 종목기본정보", monthly=True),
    "master_kosdaq": Dataset("sto/ksq_isu_base_info", "코스닥 종목기본정보", monthly=True),
    "index_krx": Dataset("idx/krx_dd_trd", "KRX 시리즈 일별시세정보"),
    "bonds_government": Dataset("bon/kts_bydd_trd", "국채전문유통시장 일별매매정보"),
    "index_bonds": Dataset("idx/bon_dd_trd", "채권지수 시세정보"),
    "gold": Dataset("gen/gold_bydd_trd", "금시장 일별매매정보", first="20140324"),
}
ENDPOINTS = {name: d.endpoint for name, d in DATASETS.items()}


class LimitReached(Exception):
    """The day's requests are used up."""


class Budget:
    """Requests made per Korean day, kept on disk so that several runs share one limit."""

    def __init__(self, root: Path, limit: int = MAX_REQUESTS):
        self.path = root / "raw" / SUBDIR / "requests.json"
        self.limit = limit
        self.counts: dict[str, int] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def spend(self) -> None:
        today = dt.datetime.now(krx_api.KST).strftime("%Y%m%d")
        if self.counts.get(today, 0) >= self.limit:
            raise LimitReached(f"{self.limit:,} requests made today (Korean time)")
        self.counts[today] = self.counts.get(today, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.counts))
        os.replace(tmp, self.path)


class ArchiveClient(krx_api.KrxClient):
    """A KrxClient whose every request, retries of bad answers included, counts against the budget."""

    budget: Budget | None = None

    def _throttle(self) -> None:
        if self.budget:
            self.budget.spend()
        super()._throttle()


def client_from_env(root: Path, limit: int = MAX_REQUESTS, min_interval: float = 0.2) -> ArchiveClient:
    plain = krx_api.client_from_env(min_interval=min_interval)
    client = ArchiveClient(plain.session.headers["AUTH_KEY"], min_interval=min_interval)
    client.budget = Budget(root, limit)
    return client


def wanted(root: Path, names: list[str], end: str = LAST_DATE) -> dict[str, list[str]]:
    """dataset -> the days to have: every trading day from its first date to ``end``, or the first
    trading day of each month until today. Trading days come from the KOSPI price files."""
    if not any((root / "raw" / "krx" / "KOSPI").glob("*/*.csv.gz")):
        raise SystemExit(f"{root} has no KOSPI prices, which give the trading days: run `krx-lean --root {root} krx` first")
    from krx_lean.krx_members import trading_days
    days = trading_days(root, "20100104", max(end, dt.datetime.now(krx_api.KST).strftime("%Y%m%d")))
    months: dict[str, str] = {}
    for d in days:
        months.setdefault(d[:6], d)
    return {n: [d for d in (months.values() if DATASETS[n].monthly else days)
                if DATASETS[n].first <= d and (DATASETS[n].monthly or d <= end)] for n in names}


def missing(root: Path, days: dict[str, list[str]]) -> dict[str, list[str]]:
    return {n: [d for d in ds if not krx_api.day_path(root, n, d, SUBDIR).exists()] for n, ds in days.items()}


def check(client: krx_api.KrxClient, names: list[str], date: str = "20191230") -> list[str]:
    """Ask each service for one day, saving nothing. Returns the datasets that aren't approved."""
    refused = []
    for name in names:
        try:
            rows = client.get_day(name, date, ENDPOINTS)
            log.info("  OK  %s: %s (%d rows on %s)", name, DATASETS[name].service, len(rows), date)
        except krx_api.KrxApiError as e:
            if not e.not_approved:
                raise
            refused.append(name)
            log.warning("  --  %s: not approved for your key; apply for \"%s\"", name, DATASETS[name].service)
    return refused


def scrape(client: krx_api.KrxClient, root: Path, days: dict[str, list[str]]) -> dict:
    """Fetch the missing days of each dataset. A service that isn't approved is skipped; any other
    API error stops the run (a re-run goes on). An empty answer isn't saved, since the market was
    open: it is counted, and asked for again by the next run."""
    stats: dict = {"fetched": 0, "rows": 0, "empty": {}, "not_approved": [], "left": 0, "limit": False}
    todo = missing(root, days)
    try:
        for name, dates in todo.items():
            log.info("krx-archive: %s: %d of %d days to fetch", name, len(dates), len(days[name]))
            for date in dates:
                try:
                    rows = client.get_day(name, date, ENDPOINTS)
                except krx_api.KrxApiError as e:
                    if not e.not_approved:
                        raise
                    log.warning("krx-archive: %s skipped: apply for \"%s\" on openapi.krx.co.kr",
                                name, DATASETS[name].service)
                    stats["not_approved"].append(name)
                    break
                if rows:
                    krx_api.write_day(krx_api.day_path(root, name, date, SUBDIR), rows)
                else:
                    stats["empty"][name] = stats["empty"].get(name, 0) + 1
                stats["fetched"] += 1
                stats["rows"] += len(rows)
                if stats["fetched"] % 100 == 0:
                    log.info("krx-archive: %s %s (%d fetched)", name, date, stats["fetched"])
    except LimitReached as e:
        stats["limit"] = True
        log.info("krx-archive: %s: run the same command again after midnight in Korea to go on", e)
    stats["left"] = sum(len(v) for v in missing(root, days).values())
    log.info("krx-archive: %s", stats)
    return stats
