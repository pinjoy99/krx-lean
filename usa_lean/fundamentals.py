"""Fundamentals from SEC EDGAR, point in time: revenue, net income, operating cash flow (trailing
twelve months), equity (book value) and total assets (the latest balance sheet).

``usa-lean sec`` reads them from SEC's companyfacts (the same download as the shares counts) and
keeps ``raw/sec/fundamentals.csv.gz``: one row per company, field and period
(``cik,field,avail,end,value,concept``), a value known from ``avail`` (the day after the filing
that first reported it). The build adds them to the daily universe files.

* **First reported values only.** A period reported again in a later filing (as a comparative,
  or restated) keeps the value of its first filing: what was known then.
* **Trailing twelve months** for income and cash flow items: an annual value as filed in a 10-K;
  after a 10-Q, its year-to-date value + the last fiscal year - the same year-to-date a year
  earlier (all as first reported). Year-to-date: 3, 6 or 9 months from the start of the fiscal
  year (income statements also report the quarter alone; that one isn't used).
* **Concepts**: each field takes the first of its concepts (``FIELDS``) that the company
  reported for a period, so a company that changed concepts (``SalesRevenueNet`` until 2018,
  then ``RevenueFromContractWithCustomerExcludingAssessedTax``) has one series. US GAAP and US
  dollars only: foreign companies filing IFRS (20-F), and values in other currencies, are left
  out.
* **Age**: a value is used for at most ``MAX_AGE_DAYS`` after it became known, like the shares.
"""

from __future__ import annotations

import bisect
import datetime as dt
from array import array

FIELDS: dict[str, tuple[str, tuple[str, ...]]] = {
    # field: ("flow" (trailing twelve months) or "stock" (as of a balance sheet date), us-gaap concepts in order)
    "revenue": ("flow", ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                         "RevenueFromContractWithCustomerIncludingAssessedTax", "RevenuesNetOfInterestExpense")),
    "net_income": ("flow", ("NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss")),
    "operating_cash_flow": ("flow", ("NetCashProvidedByUsedInOperatingActivities",
                                     "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations")),
    "equity": ("stock", ("StockholdersEquity",
                         "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest")),
    "assets": ("stock", ("Assets",)),
}
NAMES = tuple(FIELDS)
FIRST_END = "2014-01-01"      # periods ending earlier aren't kept (the data starts in 2016)
MAX_AGE_DAYS = 400
ANNUAL_DAYS = (350, 380)
YTD_DAYS = ((80, 120), (160, 205), (245, 290))    # 1, 2 and 3 quarters (a 16-week first quarter: 112 days)
NEAR_DAYS = 10


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def first_reported(facts: dict) -> dict[str, dict[tuple[str, str], tuple[int, str]]]:
    """concept -> {(start, end): (value, filed)} of one companyfacts JSON: US dollar facts of the
    concepts in FIELDS, each period with the value of its earliest filing."""
    gaap = facts.get("facts", {}).get("us-gaap", {})
    out: dict[str, dict[tuple[str, str], tuple[int, str]]] = {}
    for _, concepts in FIELDS.values():
        for concept in concepts:
            if concept in out:
                continue
            periods: dict[tuple[str, str], tuple[int, str]] = {}
            for f in gaap.get(concept, {}).get("units", {}).get("USD", []):
                end, filed = f.get("end", ""), f.get("filed", "")
                if not end or not filed or end < FIRST_END:
                    continue
                try:
                    val = int(round(float(f["val"])))
                except (KeyError, TypeError, ValueError):
                    continue
                key = (f.get("start", ""), end)
                if key not in periods or filed < periods[key][1]:
                    periods[key] = (val, filed)
            if periods:
                out[concept] = periods
    return out


def _ytd_kind(days: int) -> int:
    return next((i for i, (lo, hi) in enumerate(YTD_DAYS) if lo <= days <= hi), -1)


def merged(concepts: dict[str, dict[tuple[str, str], tuple[int, str]]], names: tuple[str, ...]) -> dict[tuple[str, str], tuple[int, str, str]]:
    """(start, end) -> (value, filed, concept) over a field's concepts: for each period the
    earliest filing, the first concept in ``names`` on a tie. A company that changed concepts
    (in 2018, to RevenueFromContract...) reports last year again under the new one, months
    after the old one gave it: the old one's value counts, from its own filing."""
    out: dict[tuple[str, str], tuple[int, str, str]] = {}
    for concept in names:
        for key, (val, filed) in concepts.get(concept, {}).items():
            if key not in out or filed < out[key][1]:
                out[key] = (val, filed, concept)
    return out


def trailing_twelve_months(periods: dict[tuple[str, str], tuple]) -> dict[str, tuple[int, str]]:
    """end -> (trailing twelve months value, filed: the latest of the filings it needs) from
    {(start, end): (value, filed, ...)}."""
    annual: list[tuple[dt.date, dt.date, int, str]] = []
    ytd: list[tuple[dt.date, dt.date, int, int, str]] = []
    for (start, end), (val, filed, *_) in periods.items():
        if not start:
            continue
        s, e = _d(start), _d(end)
        days = (e - s).days + 1
        if ANNUAL_DAYS[0] <= days <= ANNUAL_DAYS[1]:
            annual.append((s, e, val, filed))
        elif _ytd_kind(days) >= 0:
            ytd.append((s, e, _ytd_kind(days), val, filed))
    out: dict[str, tuple[int, str]] = {}
    for s, e, val, filed in sorted(annual, key=lambda a: a[3]):
        out.setdefault(e.isoformat(), (val, filed))
    best_kind: dict[str, int] = {}
    near = dt.timedelta(days=NEAR_DAYS)
    for s, e, kind, val, filed in ytd:
        key = e.isoformat()
        if key in out and best_kind.get(key, 99) == 99:
            continue                                 # an annual value for this end
        if best_kind.get(key, -1) >= kind:
            continue
        # the last fiscal year: ends the day before this year-to-date starts
        year = next((a for a in annual if abs(a[1] - (s - dt.timedelta(days=1))) <= near), None)
        if year is None:
            continue
        # the same year-to-date a year earlier: starts with that fiscal year
        prior = next((p for p in ytd if p[2] == kind and abs(p[0] - year[0]) <= near
                      and abs(p[1] - (e - dt.timedelta(days=365))) <= near), None)
        if prior is None:
            continue
        out[key] = (val + year[2] - prior[3], max(filed, year[3], prior[4]))
        best_kind[key] = kind
    return out


def field_points(concepts: dict[str, dict[tuple[str, str], tuple[int, str]]], field: str) -> list[tuple[str, str, int, str]]:
    """(avail YYYYMMDD, period end YYYYMMDD, value, concept) of one field, in order of
    availability; a period is kept only if it ends after the last one already known."""
    kind, names = FIELDS[field]
    periods = merged(concepts, names)
    concept_at = {end: c for (_, end), (_, _, c) in sorted(periods.items(), key=lambda kv: kv[0][0], reverse=True)}
    if kind == "flow":
        values = trailing_twelve_months(periods)
    else:
        values = {end: (val, filed) for (start, end), (val, filed, _) in periods.items() if not start}
    by_end = {end: (val, filed, concept_at.get(end, "")) for end, (val, filed) in values.items()}
    out: list[tuple[str, str, int, str]] = []
    last_end = ""
    for filed, end, val, concept in sorted((f, e, v, c) for e, (v, f, c) in by_end.items()):
        if end <= last_end:
            continue
        last_end = end
        avail = (_d(filed) + dt.timedelta(days=1)).strftime("%Y%m%d")
        out.append((avail, end.replace("-", ""), val, concept))
    return out


def company_rows(facts: dict) -> list[tuple]:
    """(field, avail, end, value, concept) rows of one companyfacts JSON."""
    concepts = first_reported(facts)
    return [(field, *p) for field in NAMES for p in field_points(concepts, field)]


class Series:
    """One company's values of one field: the latest known on a day (YYYYMMDD as an int), at most
    MAX_AGE_DAYS after it became known. Arrays: millions of points in little memory."""

    __slots__ = ("avail", "values", "expires")

    def __init__(self, points: list[tuple[int, int]]):
        points.sort()
        self.avail = array("l", (a for a, _ in points))
        self.values = array("q", (v for _, v in points))
        self.expires = array("l", (int((dt.date(a // 10000, a // 100 % 100, a % 100)
                                        + dt.timedelta(days=MAX_AGE_DAYS)).strftime("%Y%m%d")) for a in self.avail))

    def on(self, day: int) -> int | None:
        i = bisect.bisect_right(self.avail, day) - 1
        if i < 0 or day > self.expires[i]:
            return None
        return self.values[i]


def load(path) -> dict[str, dict[str, Series]]:
    """cik -> field -> Series, from fundamentals.csv.gz."""
    import gzip
    points: dict[str, dict[str, list[tuple[int, int]]]] = {}
    with gzip.open(path, "rt", encoding="utf-8") as f:
        header = f.readline().rstrip("\n").split(",")
        ic, iff, ia, iv = (header.index(k) for k in ("cik", "field", "avail", "value"))
        for line in f:
            c = line.rstrip("\n").split(",")
            points.setdefault(c[ic], {}).setdefault(c[iff], []).append((int(c[ia]), int(c[iv])))
    return {cik: {f: Series(p) for f, p in fields.items()} for cik, fields in points.items()}


def values_on(series: list[dict[str, Series]], day: int) -> tuple:
    """Each field's value on ``day``: from the first company (best match first) that has one."""
    return tuple(next((v for v in (s[field].on(day) for s in series if field in s) if v is not None), None)
                 for field in NAMES)


def text_steps(series: list[dict[str, Series]]) -> tuple[list[int], list[str]]:
    """The universe file's fundamentals text (",v1,v2,...") of a security, as steps: from
    ``days[i]`` (YYYYMMDD as an int) on, ``texts[i]``. Values change only when one becomes known
    or too old, so the build looks them up a few dozen times per security, not every day."""
    change = {0}
    for s in series:
        for x in s.values():
            change.update(x.avail)
            change.update(e + 1 for e in x.expires)     # (not always a real date; only compared)
    days = sorted(change)
    texts = ["".join("," if v is None else f",{v}" for v in values_on(series, d)) for d in days]
    return days, texts
