"""Shares outstanding from SEC EDGAR, for US market caps (phase 2 of docs/dev/8-roadmap.md).
(Ordinary shares per ADS, for foreign companies: ``usa_lean.ads``.)

Download (``usa-lean sec``): SEC's two nightly bulk files, then a compact extract of them.

* ``companyfacts.zip``: every XBRL fact each company filed. Kept: the shares outstanding,
  ``dei:EntityCommonStockSharesOutstanding`` (the cover page's count, as of a date close to the
  filing), else ``us-gaap:CommonStockSharesOutstanding`` (the balance sheet's), else
  ``us-gaap:WeightedAverageNumberOfSharesOutstandingBasic``.
* ``submissions.zip``: each company's name, former names and current tickers.

Raw files under ``<root>/raw/sec/``: ``shares.csv.gz`` (``cik,concept,accn,end,filed,form,val``)
and ``companies.csv.gz`` (``cik,name,former_names,tickers,exchanges,business,incorporated,sic``: the last three are SEC's
codes, see ``usa_lean.countries``). The two zips (about
3 GB) are deleted after the extract unless ``--keep``.

SEC asks automated clients to identify themselves: ``SEC_USER_AGENT`` (``"Your Name
you@example.com"``) must be set; nothing else about you is sent. SEC's terms:
https://www.sec.gov/os/accessing-edgar-data (at most 10 requests a second; this makes 2).

Build (``usa_lean.build`` calls ``match`` and ``SharesSeries``):

* **Matching** a security to a company (CIK): candidates are the companies whose current SEC
  tickers include one of the security's tickers, and those whose name (or a former name)
  matches the security's Alpaca name once both are normalized. A candidate must have a shares
  count published during the security's life (a reused ticker's company today has none in an
  older security's years). The best: ticker and name, then ticker, then name; then most counts.
* **Shares on a day**: the latest count published (filed) before that day, published at most 400 days before,
  adjusted by the security's split factors from the count's as-of date to the day, so a split
  after a filing doesn't change the market cap. Counts are known only from the day after the
  filing: no look-ahead.
"""

from __future__ import annotations

import bisect
import csv
import datetime as dt
import gzip
import io
import json
import logging
import math
import os
import re
import zipfile
from pathlib import Path

import requests

from usa_lean import ads, alpaca, countries, fundamentals

log = logging.getLogger(__name__)

FACTS_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
SUBMISSIONS_URL = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
CONCEPTS = (("dei", "EntityCommonStockSharesOutstanding"), ("us-gaap", "CommonStockSharesOutstanding"),
            ("us-gaap", "LimitedPartnersCapitalAccountUnitsOutstanding"),       # partnerships' units
            ("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic"))
FLOAT = "EntityPublicFloat"   # dollars: the last resort, for companies that count shares only per class
MAX_AGE_DAYS = 400          # a count published longer ago than this isn't used (annual filers: ~365)
MIN_SHARES = 1000           # smaller counts are tagging errors (thousands, or one share class's par)


class SecError(Exception):
    pass


def sec_dir(root: Path) -> Path:
    return root / "raw" / "sec"


def user_agent() -> str:
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not re.search(r"\S+@\S+\.\S+", ua):
        raise SecError('SEC_USER_AGENT is not set: SEC asks for a name and an e-mail address, e.g. '
                       'SEC_USER_AGENT="Jane Doe jane@example.com" in ~/.config/krx-lean.env (sent only to sec.gov)')
    return ua


# ---- download and extract

def download(url: str, path: Path, ua: str, session: requests.Session | None = None) -> None:
    session = session or requests.Session()
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    with session.get(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, stream=True, timeout=120) as r:
        if r.status_code == 403:
            raise SecError(f"sec.gov refused the download (403): check SEC_USER_AGENT; {r.text[:200]}")
        r.raise_for_status()
        size = int(r.headers.get("Content-Length") or 0)
        got, step = 0, 200 << 20
        with open(part, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                got += len(chunk)
                if got // step != (got - len(chunk)) // step:
                    log.info("sec: %s: %d of %d MB", path.name, got >> 20, size >> 20)
    os.replace(part, path)


def shares_rows(facts: dict) -> list[tuple]:
    """(concept, accn, end, filed, form, val) of the shares concepts in one companyfacts JSON."""
    out = []
    for taxonomy, name in CONCEPTS:
        units = facts.get("facts", {}).get(taxonomy, {}).get(name, {}).get("units", {})
        # latest start last: of a quarter's and the year to date's averages, the quarter's
        for f in sorted(units.get("shares", []), key=lambda f: f.get("start") or ""):
            try:
                val = int(float(f["val"]))
            except (KeyError, TypeError, ValueError):
                continue
            if val >= MIN_SHARES and f.get("end") and f.get("filed") and f.get("accn"):
                out.append((name, f["accn"], f["end"], f["filed"], f.get("form", ""), val))
    for f in facts.get("facts", {}).get("dei", {}).get(FLOAT, {}).get("units", {}).get("USD", []):
        try:
            val = int(float(f["val"]))
        except (KeyError, TypeError, ValueError):
            continue
        if val >= MIN_SHARES and f.get("end") and f.get("filed") and f.get("accn"):
            out.append((FLOAT, f["accn"], f["end"], f["filed"], f.get("form", ""), val))
    return out


def company_row(sub: dict) -> list[str]:
    former = "|".join(x.get("name", "") for x in sub.get("formerNames") or [] if x.get("name"))
    return [sub.get("name", ""), former, ";".join(t for t in sub.get("tickers") or [] if t),
            ";".join(e for e in sub.get("exchanges") or [] if e), *countries.codes(sub), str(sub.get("sic") or "")]


def extract(root: Path) -> dict:
    """companyfacts.zip and submissions.zip -> shares.csv.gz and companies.csv.gz."""
    d = sec_dir(root)
    ciks: set[str] = set()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["cik", "concept", "accn", "end", "filed", "form", "val"])
    fbuf = io.StringIO()
    fw = csv.writer(fbuf, lineterminator="\n")
    fw.writerow(["cik", "field", "avail", "end", "value", "concept"])
    n_fund = 0
    with zipfile.ZipFile(d / "companyfacts.zip") as z:
        names = [n for n in z.namelist() if n.startswith("CIK") and n.endswith(".json")]
        for i, n in enumerate(names, 1):
            facts = json.loads(z.read(n))
            rows = shares_rows(facts)
            if rows:      # fundamentals only of companies with shares counts (the ones matched)
                cik = str(int(n[3:13]))
                ciks.add(cik)
                w.writerows([cik, *r] for r in rows)
                frows = fundamentals.company_rows(facts)
                fw.writerows([cik, *r] for r in frows)
                n_fund += bool(frows)
            if i % 2000 == 0:
                log.info("sec: company facts %d of %d", i, len(names))
    _write_gz(d / "shares.csv.gz", buf.getvalue())
    _write_gz(d / "fundamentals.csv.gz", fbuf.getvalue())
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["cik", "name", "former_names", "tickers", "exchanges", "business", "incorporated", "sic"])
    with zipfile.ZipFile(d / "submissions.zip") as z:
        have = set(z.namelist())
        for cik in sorted(ciks, key=int):
            n = f"CIK{int(cik):010d}.json"
            if n in have:
                w.writerow([cik, *company_row(json.loads(z.read(n)))])
    _write_gz(d / "companies.csv.gz", buf.getvalue())
    return {"companies_with_shares": len(ciks), "companies_with_fundamentals": n_fund}


def _write_gz(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def _has_country(d: Path) -> bool:
    path = d / "companies.csv.gz"
    if not path.exists():
        return False
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return "business" in f.readline()


def scrape(root: Path, keep: bool = False, max_age_days: int = 7) -> dict:
    """Download the bulk files (when the extract is older than ``max_age_days``) and extract."""
    d = sec_dir(root)
    out = d / "shares.csv.gz"
    if (out.exists() and (d / "fundamentals.csv.gz").exists() and _has_country(d)      # (since 0.0.61, 0.0.70)
            and (dt.datetime.now().timestamp() - out.stat().st_mtime) < max_age_days * 86400):
        log.info("sec: the extract is less than %d days old, kept (--force to download again)", max_age_days)
        stats = {"downloaded": False}
        if os.environ.get("SEC_USER_AGENT") or not ads.path(root).exists():       # reports not read yet
            stats["ads"] = ads.scrape(root, user_agent(), alpaca.known_names(root))
        return stats
    ua = user_agent()
    session = requests.Session()
    for url in (FACTS_URL, SUBMISSIONS_URL):
        path = d / url.rsplit("/", 1)[1]
        log.info("sec: downloading %s", url)
        download(url, path, ua, session)
    stats = extract(root)
    if not keep:
        for name in ("companyfacts.zip", "submissions.zip"):
            (d / name).unlink(missing_ok=True)
    stats["ads"] = ads.scrape(root, ua, alpaca.known_names(root))
    stats["downloaded"] = True
    log.info("sec: %s", stats)
    return stats


# ---- loading and matching

def _read_gz(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


STOP = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "llc", "lp",
        "the", "sa", "nv", "ag", "se", "holdings", "holding", "group", "trust", "new", "de", "com"}
CUT = re.compile(r"\b(common stock|common shares|ordinary shares|class [a-z]\b|american depositary|depositary"
                 r"|sponsored adr|\badr\b|\bads\b|units?\b|warrants?\b|rights?\b|shares of beneficial|series [a-z0-9]+\b"
                 r"|\$|par value).*$")


def norm_name(name: str) -> str:
    """'The AES Corporation Common Stock' and 'AES CORP' -> 'aes'; 'APPLE INC /CA/' -> 'apple'."""
    s = re.sub(r"\([^)]*\)", " ", re.sub(r"/[a-z]{2,3}/?", " ", name.lower()))
    s = CUT.sub("", s.replace("&", " and "))
    words = [w for w in re.sub(r"[^a-z0-9]+", " ", s).split() if w not in STOP]
    return " ".join(words)


def name_key(name: str) -> str:
    """norm_name without spaces: 'ExxonMobil Holdings Corp' and 'Exxon Mobil Corporation' agree."""
    return norm_name(name).replace(" ", "")


GENERIC = {"and", "of", "bank", "financial", "capital", "international", "global", "american", "national", "first",
           "united", "energy", "resources", "technologies", "technology", "systems", "services", "industries",
           "partners", "acquisition", "bancorp", "fund", "series", "etn", "etf", "s", "p", "a", "b"}


def similar(a: list[str], b: list[str]) -> bool:
    """Two normalized names share a distinctive word ('charles schwab' and SEC's 'schwab charles'),
    or one's first word is the other's initials ('ge aerospace' and 'general electric')."""
    if {w for w in a if len(w) > 1} - GENERIC & {w for w in b if len(w) > 1} - GENERIC:
        return True
    return bool(a and b) and (a[0] == "".join(w[0] for w in b) or b[0] == "".join(w[0] for w in a))


def norm_ticker(t: str) -> str:
    return t.strip().upper().replace("-", ".")


class Companies:
    def __init__(self, root: Path):
        d = sec_dir(root)
        self.ok = (d / "shares.csv.gz").exists() and (d / "companies.csv.gz").exists()
        self.by_ticker: dict[str, set[str]] = {}
        self.by_name: dict[str, set[str]] = {}
        self.names: dict[str, str] = {}
        self.country: dict[str, str] = {}
        self.words: dict[str, list[list[str]]] = {}
        self.series: dict[str, SharesSeries] = {}
        if not self.ok:
            return
        facts: dict[str, list[tuple]] = {}
        self.ratios = ads.Ratios(root)
        annual: dict[str, tuple[str, str]] = {}         # cik -> its latest annual report: (filed, form)
        for r in _read_gz(d / "shares.csv.gz"):
            form = r["form"].split("/")[0]
            if form in ("10-K", *countries.FOREIGN_FORMS) and r["filed"] > annual.get(r["cik"], ("",))[0]:
                annual[r["cik"]] = (r["filed"], form)
            facts.setdefault(r["cik"], []).append((r["concept"], r["accn"], r["end"], r["filed"], int(r["val"])))
        self.series = {cik: SharesSeries(rows) for cik, rows in facts.items()}
        for r in _read_gz(d / "companies.csv.gz"):
            cik = r["cik"]
            self.names[cik] = r["name"]
            self.country[cik] = countries.country(r.get("business") or "", r.get("incorporated") or "",
                                                  annual.get(cik, ("", ""))[1] in countries.FOREIGN_FORMS)
            for t in filter(None, r["tickers"].split(";")):
                self.by_ticker.setdefault(norm_ticker(t), set()).add(cik)
            for n in [r["name"], *filter(None, r["former_names"].split("|"))]:
                if name_key(n):
                    self.by_name.setdefault(name_key(n), set()).add(cik)
                    self.words.setdefault(cik, []).append(norm_name(n).split())

    def match(self, tickers: list[str], name: str, first: str, last: str) -> list[str]:
        """The CIKs of a security with these tickers, Alpaca name and life (YYYYMMDD), best
        first; the later ones fill days the first has no count for (a company that moved into a
        new holding company: Exxon in 2026, Disney in 2019). A company found by ticker only must
        have a name like the security's (``similar``), unless the security has no name (Barclays
        Bank lists its ETNs' tickers)."""
        by_t = set().union(*(self.by_ticker.get(norm_ticker(t), set()) for t in tickers)) if tickers else set()
        key = name_key(name) if name else ""
        by_n = self.by_name.get(key, set()) if key else set()
        words = norm_name(name).split() if key else []
        found = []
        for cik in by_t | by_n:
            if cik in by_t and cik not in by_n and words and not any(similar(words, w) for w in self.words.get(cik, [])):
                continue
            s = self.series.get(cik)
            n = s.published_between(first, last) if s else 0
            if n:
                found.append(((cik in by_t and cik in by_n, cik in by_t, cik in by_n, n), cik))
        return [cik for _, cik in sorted(found, reverse=True)]


FUND = re.compile(r"\bet[fn]\b|^(?!.*\b(royalty|mining|mines)\b)(?=.*\b(trust|funds?)\b).*\b(gold|silver|platinum|palladium"
                  r"|precious metals?|bitcoin|ether|ethereum|solana|xrp|litecoin|dogecoin|crypto\w*|commodit(y|ies)"
                  r"|oil|gasoline|natural gas|currency\w*)\b", re.I)


def is_commodity_fund(name: str) -> bool:
    """A fund holding metal, coins, commodities or currencies, by its SEC name (SPDR GOLD TRUST,
    iShares Bitcoin Trust ETF): it files with SEC like a company but isn't one. Its "net income"
    is the price gain."""
    return bool(FUND.search(name))


ISSUER_NOTE = re.compile(r"\bET[FN]s?\b|\bexchange[- ]traded\b|\bproshares\b", re.I)


def is_fund_or_note(name: str) -> bool:
    """An ETF or ETN, by its Alpaca name: SEC lists the sponsor's or the issuing bank's shares (UBS for
    its notes), which are not the size of the fund."""
    return bool(ISSUER_NOTE.search(name))


def _days_before(day: str, n: int) -> str:
    return (dt.date(int(day[:4]), int(day[4:6]), int(day[6:])) - dt.timedelta(days=n)).strftime("%Y%m%d")


def _expiry(avail: str) -> str:
    return (dt.date(int(avail[:4]), int(avail[4:6]), int(avail[6:])) + dt.timedelta(days=MAX_AGE_DAYS)).strftime("%Y%m%d")


class SharesSeries:
    """One company's shares counts: per filing the cover page's count, else the balance sheet's,
    else the weighted average, else the public float in dollars (``is_float``: turned into shares at
    the security's price on its as-of date). SEC's company facts hold one count per date, except
    the averages: a 10-Q has the quarter's and the year to date's. They are never added; the last
    one, the quarter's, is used."""

    def __init__(self, facts: list[tuple]):
        by_accn: dict[str, dict] = {}
        rank = {name: i for i, (_, name) in enumerate(CONCEPTS)}
        rank[FLOAT] = len(CONCEPTS)
        for concept, accn, end, filed, val in facts:
            a = by_accn.setdefault(accn, {"filed": filed, "by": {}})
            a["filed"] = min(a["filed"], filed)
            a["by"].setdefault((rank.get(concept, 9), end), []).append(val)
        points = []
        self.filings = []           # per filing: every (concept's rank, as-of date, value), best first
        for a in by_accn.values():
            r = min(k[0] for k in a["by"])
            end = max(e for k, e in a["by"] if k == r)
            vals = a["by"][(r, end)]
            shares = vals[-1]
            avail = (dt.date.fromisoformat(a["filed"]) + dt.timedelta(days=1)).strftime("%Y%m%d")
            points.append((avail, end.replace("-", ""), shares, r == len(CONCEPTS)))
            last = {}
            for k, e in sorted(a["by"]):
                last[k] = (k, e.replace("-", ""), a["by"][(k, e)][-1])
            self.filings.append((avail, end.replace("-", ""), shares, r == len(CONCEPTS), list(last.values())))
        points.sort()
        self.filings.sort(key=lambda p: p[:4])
        self.points = points
        self.avail = [p[0] for p in points]
        # the last day each count is used: MAX_AGE_DAYS after it became available
        self.expires = [_expiry(a) for a in self.avail]

    def clean(self, split_factor, close_on=None, ratio=None, traded=None) -> "SharesSeries":
        """A copy in listed shares with filing errors corrected, for a security with these split
        factors (``split_factor(day)``) and closes. ``ratio(day)``: ordinary shares per listed share for a count
        published that day (``usa_lean.ads``); counts without a known ratio are dropped.

        Errors: a count tagged in thousands or millions once too often, in one filing (YUM, 2016) or in
        many (Chesapeake Utilities, 2023-2025; Repay, 2023 on); another number in its place (CIT, 2021: the
        value of its shares); one filed after a split for a date before it, which may or may not
        include the split (the averages and balance sheets do: Alphabet, July 2022).

        Filings that only repeat an older date's count, perhaps restated for a later split, are left out
        (Alibaba's 6-K of November 2019). Each other filing can be read in a few ways: as it is, by another of
        its counts, divided or multiplied by 1000 or a million, with or without the split, or not at all
        (one that fits nothing: Colliers, 2025). The cheapest path through all filings
        is taken: a jump between two filings costs its size (log10), every departure from the
        filing's own first count a little, and a market cap that the trading contradicts
        (``traded(day)``: the usual daily dollar volume around that day; under 0.0003% of the market
        cap, 0.003% if that is over $50bn, or over 100%) costs as well. Later filings only help to recognize an error; the count stays the filing's own."""
        def listed(value, asof, is_float, per):
            sf = split_factor(asof)
            if is_float:
                close = close_on(asof) if close_on else None
                return value / close / sf if close and sf else 0
            return value / per / sf if sf else 0

        steps = []              # per filing: (avail, [(cost, shares in today's terms, as-of day, value, is_float)])
        newest, since = "", ""
        for avail, asof, _, is_float, facts in self.filings:
            trust = is_float or facts[0][0] == 0            # the cover's is new whatever its date says (SAP, 2019)
            if not trust and asof < _days_before(avail, 300):
                continue                                    # last year's count, in this year's report
            if not trust and asof <= newest and since >= _days_before(avail, 200):
                continue                                    # (a float is always half a year old)
            if asof > newest:
                newest, since = asof, avail
            pers = [ratio(avail) if ratio else 1.0]
            if ratio:       # a share split before the annual report that states the new ratio
                later = ratio((dt.date(int(avail[:4]), int(avail[4:6]), int(avail[6:])) + dt.timedelta(days=365)).strftime("%Y%m%d"))
                pers += [later] if later and pers[0] and later != pers[0] else []
            ways = []
            for i, (rank, asof, value) in enumerate(facts):
                is_float = rank == len(CONCEPTS)
                if not is_float and not pers[0]:
                    continue
                base = (0.8 if is_float else 0.3) if i else 0.0
                days = [asof]
                if not is_float and asof < avail and split_factor(asof) != split_factor(avail):
                    days = [avail, asof] if rank > 0 else [asof, avail]
                for m, per in enumerate(pers[:1] if is_float else pers):
                    for n, day in enumerate(days):
                        x = listed(value, day, is_float, per)
                        if x > 0:
                            ways.append((base + 0.05 * n + 0.1 * m, x, day, value if is_float else value / per, is_float))
            if ways:
                steps.append((avail, ways))
        points = []
        if steps:
            firsts = [math.log10(w[0][1]) for _, w in steps]
            powers = {0} | {round((a - b) / 3) for a in (min(firsts), max(firsts)) for b in firsts}
            powers = sorted(k for k in powers | {1} if -2 <= k <= 2)
            paths: list[list[tuple]] = []           # per filing: (cost so far, log10 shares, previous way, point)
            for avail, ways in steps:
                volume = traded(avail) if traded else None
                close = close_on(avail) if volume and close_on else None
                here = []
                for cost, x, day, value, is_float in ways:
                    for k in powers:
                        y = x / 1000 ** k
                        c = cost + (0.3 * k if k > 0 else -1.3 * k)       # too small is rare
                        size = y * split_factor(avail) * close if close else 0
                        if size and not (3e-5 if size > 5e10 else 3e-6) <= volume / size <= 1:
                            c += 1.0
                        here.append((c, math.log10(y), (avail, day, value / 1000 ** k if k else value, is_float)))
                if not paths:
                    paths.append([(c, y, None, p) for c, y, p in here] + [(1.0, None, None, None)])
                    continue
                before = paths[-1]
                now = []
                for c, y, p in here:
                    best, at = min((b[0] + (abs(y - b[1]) if b[1] is not None else 0), i) for i, b in enumerate(before))
                    now.append((c + best, y, at, p))
                for i in sorted(range(len(before)), key=lambda i: before[i][0])[:4]:      # this filing left out
                    now.append((before[i][0] + 1.0, before[i][1], i, None))
                paths.append(now)
            at = min(range(len(paths[-1])), key=lambda i: paths[-1][i][0])
            for ways in reversed(paths):
                if ways[at][3]:
                    points.append(ways[at][3])
                at = ways[at][2]
            points.reverse()
        copy = object.__new__(SharesSeries)
        copy.__dict__.update(self.__dict__, points=points, avail=[p[0] for p in points])
        copy.expires = [_expiry(a) for a in copy.avail]
        return copy

    def published_between(self, first: str, last: str) -> int:
        return bisect.bisect_right(self.avail, last) - bisect.bisect_left(self.avail, first)

    def on(self, day: str) -> tuple[str, int, bool] | None:
        """(as-of date, shares or float dollars, is_float) of the latest count known on ``day``."""
        i = bisect.bisect_right(self.avail, day) - 1
        if i < 0:
            return None
        if day > self.expires[i]:
            return None
        _, asof, value, is_float = self.points[i]
        return asof, value, is_float
