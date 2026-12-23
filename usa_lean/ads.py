"""How many ordinary shares one American depositary share (ADS) stands for, from SEC filings.

A foreign company's filings count ordinary shares, but what trades in the US is often an ADS for
several of them (Toyota 10, TSMC 5, LATAM 2,000) or for a part of one. Shares outstanding times the
ADS's price is then too large by that ratio. The annual report's cover page (20-F; 10-K for
the few that file one) states it: "American Depositary Shares, each representing five common shares".

``scrape`` (part of ``usa-lean sec`` and ``all``) reads the start of those filings from sec.gov and keeps
``raw/sec/ads.csv.gz``: ``cik,accn,filed,form,ads,ratio,text`` (``ads``: the cover names depositary
shares; ``ratio``: ordinary shares per ADS, empty if not found). The first and the last report of
a company are read first; those between only if the two differ. Later runs read new reports only.

``Ratios`` (used by ``usa_lean.build``) gives the ratio for a count by the annual report filed with
it or before it, so a count and its ratio belong together even when a company changes both (Alibaba's
8-for-1 share split in 2019).
"""

from __future__ import annotations

import collections
import concurrent.futures
import csv
import gzip
import html
import io
import logging
import re
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)

FILING_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn}.txt"
PER_SECOND = 7              # SEC allows 10 requests a second
THREADS = 8
COVER = 14_000              # characters of the cover page, as plain text
MAX_BYTES = 8 << 20         # of one filing, read when the cover names an ADS without its ratio
COLUMNS = ["cik", "accn", "filed", "form", "ads", "ratio", "text"]

ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                                   "fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
PARTS = {"half": 2, "third": 3, "quarter": 4, "fourth": 4, "fifth": 5, "sixth": 6, "eighth": 8, "ninth": 9, "tenth": 10,
         "twentieth": 20, "fortieth": 40, "hundredth": 100, "thousandth": 1000}
PARTS.update({p + "s": n for p, n in list(PARTS.items())} | {"halves": 2})
_W = "|".join(sorted([*ONES, *TENS, *PARTS, "hundred", "thousand", "million", "and", "a", "an"], key=len, reverse=True))
NUM = (r"(?:\d[\d,]*(?:\.\d+)?(?:\s?/\s?\d[\d,]*)?(?:st|nd|rd|th|ths)?|(?:(?:" + _W + r")\b[\s-]*)+)"
       r"(?:\s?\(\s?\d[\d,.]*(?:\s?/\s?\d+)?(?:th|ths|rd|rds)?\s?\))?")
UNIT = r"(?:american\s+deposit[ao]ry\s+(?:shares?|receipts?)|global\s+deposit[ao]ry\s+(?:shares?|receipts?)|deposit[ao]ry\s+shares?|ads?s|adrs?|gdss?|gdrs?)"
DEPOSITARY = re.compile(r"\b(?:american|global)\s+deposit[ao]ry\b|\bads?s\b|\badrs?\b", re.I)
FOREIGN = re.compile(r"\b(?:plc|n\.?\s?v\.?|s\.?\s?a\.?|a\.?g\.?|s\.p\.a\.?|a/s|ltd|limited)(?=\W|$)", re.I)      # in SEC names
VERB = r"(?:represent(?:s|ing|ed)?|evidenc(?:es|ing)|equal(?:s)? to|equivalent to|corresponds? to)"
LINK = r"[\s,;:(]*(?:the\s+)?(?:right\s+to\s+receive\s+|ownership\s+(?:of|interests?\s+in)\s+|beneficial\s+ownership\s+of\s+|an?\s+interest\s+in\s+)?"
# "each representing five", "(each two representing three", "every five of which represent two",
# "ten (10) ADSs representing one", "each ADS represents 13"
PHRASE = re.compile(
    r"(?:\b(?P<each>each|every)\s+(?P<n>" + NUM + r")?|\b(?P<m>" + NUM + r")\s*(?=(?:of\s+which|" + UNIT + r")))"
    r"[\s,(]*(?:of\s+(?:which|the)\s*)?(?:such\s+)?(?:" + UNIT + r")?[\s,)(]*(?:\(?\s*[\"“”']*(?:the\s+)?[\"“”']*" + UNIT + r"[\"“”']*\s*\)?)?[\s,]*(?:currently\s+)?"
    + VERB + LINK + r"(?P<x>" + NUM + r")(?=(?P<after>.{0,90}))", re.I)
# "... Depositary Shares representing 5 common shares", without "each"
LOOSE = re.compile(UNIT + r"[\s,)(\"“”]*" + VERB + LINK + r"(?P<x>" + NUM + r")(?=(?P<after>.{0,90}))", re.I)


def number(text: str) -> float | None:
    """'five' 5, 'sixty-thousand (60,000)' 60000, 'one-half of one' .5, '1/4th' .25, '5/9th' .5556"""
    s = text.lower().strip()
    m = re.search(r"\(\s?([\d,.]+)(?:\s?/\s?(\d+))?", s)
    m = m or re.match(r"([\d,.]+)(?:\s?/\s?(\d+))?", s)
    if m and re.search(r"\d", m[1]):
        try:
            v = float(m[1].strip(",.").replace(",", "")) / float(m[2] or 1)
        except (ValueError, ZeroDivisionError):
            return None
        return v or None
    total, part, seen = 0, 0, False
    for w in re.findall(r"[a-z]+", s):
        if w in ONES:
            part, seen = part + ONES[w], True
        elif w in TENS:
            part, seen = part + TENS[w], True
        elif w == "hundred":
            part, seen = (part or 1) * 100, True
        elif w in ("thousand", "million"):
            total, part, seen = total + (part or 1) * (1000 if w == "thousand" else 10 ** 6), 0, True
        elif w in PARTS:
            return ((total + part) or 1) / PARTS[w]
    return (total + part) or None if seen else None


def plain(raw: str) -> str:
    """The text of an EDGAR filing's start, without its header, hidden XBRL facts and tags."""
    i = raw.find("<TEXT>")
    raw = raw[i + 6:] if i >= 0 else raw
    raw = re.sub(r"<ix:header\b.*?(?:</ix:header>|\Z)|<style\b.*?(?:</style>|\Z)|<head\b.*?(?:</head>|\Z)", " ", raw, flags=re.S | re.I)
    raw = re.sub(r"<!--.*?-->|<[^>]*(?:>|\Z)", " ", raw, flags=re.S)
    raw = re.sub("[\u2010-\u2015\u2212]", "-", html.unescape(raw))
    return re.sub(r"\s+", " ", raw.replace("½", " 1/2").replace("¼", " 1/4").replace("⅓", " 1/3")).strip()


def ratios(text: str) -> list[tuple[float, str]]:
    """Every (ordinary shares per ADS, wording) stated in ``text``; ADSs of preference shares only
    if there is nothing else (a Brazilian bank's), and warrants never."""
    good, preferred = [], []
    for rx in (PHRASE, LOOSE):
        for m in rx.finditer(text):
            g = m.groupdict()
            near = text[max(0, m.start() - 160):m.end("x")]
            before = re.search(r"(\d[\d,.]*)\s*$", near[:len(near) - (m.end("x") - m.start())])
            if rx is LOOSE and before and (number(before[1]) or 0) > 100:
                continue                # "18,700,000 ADSs representing ...": somebody's holding
            if not DEPOSITARY.search(near):
                continue
            x = number(g["x"])
            per = g.get("n") or g.get("m")
            n = number(per) if per else 1
            after = g["after"]          # (over 100 ADSs: somebody's holding, not the ratio)
            if not x or not n or n > 100 or not 1e-3 <= x / n <= 1e6 or re.match(r"\s*%|\s*per\s?cent|\s*warrant", after, re.I):
                continue
            one = re.match(r"[\s,]*(?:of\s+(?:an?|one)\s+)?(?:\(1\)\s*)?(.{0,60})", after)[1]
            if not re.search(r"share|stock|ordinary|common|class|unit|CPO|certificat|interest", one, re.I):
                continue
            wording = text[m.start():m.end("x") + 40].strip()
            (preferred if re.search(r"\bprefer", one, re.I) and not re.search(r"common|ordinary", one, re.I) else good).append((x / n, wording))
        if good:
            return good
    return good or preferred


def read_cover(session, url: str, ua: str) -> tuple[bool, float | None, str]:
    """(the cover names depositary shares, ordinary shares per ADS, wording) of a filing."""
    with session.get(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}, stream=True, timeout=60) as r:
        r.raise_for_status()
        raw, step, cover = b"", 1 << 18, ""
        chunks = r.iter_content(1 << 16)
        for chunk in chunks:
            raw += chunk
            if len(raw) < step:
                continue
            step *= 2
            cover = plain(raw.decode("utf-8", "replace"))
            if len(cover) >= COVER or len(raw) >= MAX_BYTES:
                break
        else:
            cover = plain(raw.decode("utf-8", "replace"))
        found = ratios(cover[:COVER])
        if found:
            return True, found[0][0], found[0][1]
        if not DEPOSITARY.search(cover[:COVER]):
            return False, None, ""
        # named without the ratio: the one stated most often in the report
        for chunk in chunks:
            raw += chunk
            if len(raw) >= MAX_BYTES:
                break
    found = ratios(plain(raw.decode("utf-8", "replace")))
    if not found:
        return True, None, ""
    best = collections.Counter(round(x, 9) for x, _ in found).most_common(1)[0][0]
    return True, best, next(t for x, t in found if round(x, 9) == best)


def path(root: Path) -> Path:
    return root / "raw" / "sec" / "ads.csv.gz"


def load(root: Path) -> list[dict]:
    p = path(root)
    if not p.exists():
        return []
    with gzip.open(p, "rt", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _save(root: Path, rows: list[dict]) -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(sorted(rows, key=lambda r: (int(r["cik"]), r["filed"], r["accn"])))
    tmp = path(root).with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        f.write(buf.getvalue())
    tmp.replace(path(root))


def annual_reports(root: Path, names: dict[str, str]) -> dict[str, list[tuple[str, str, str]]]:
    """cik -> [(filed, accn, form)] of the annual reports to read: of companies that file 20-F, and
    of those that file 10-K with a security name (``names``: ticker -> name) that says it is a
    depositary share, or with a foreign company's name (Shire plc)."""
    from usa_lean import sec
    d = root / "raw" / "sec"
    ads_tickers = {sec.norm_ticker(t) for t, n in names.items() if DEPOSITARY.search(n)}
    named = {r["cik"] for r in sec._read_gz(d / "companies.csv.gz") if FOREIGN.search(r["name"])
             or ads_tickers & {sec.norm_ticker(t) for t in r["tickers"].split(";") if t}}
    out: dict[str, set] = {}
    foreign = set()
    for r in sec._read_gz(d / "shares.csv.gz"):
        if r["form"] in ("20-F", "10-K") and r["filed"] >= "2015":
            out.setdefault(r["cik"], set()).add((r["filed"], r["accn"], r["form"]))
            if r["form"] == "20-F":
                foreign.add(r["cik"])
    return {c: sorted(v) for c, v in out.items() if c in foreign or c in named}


def scrape(root: Path, ua: str, names: dict[str, str], url: str = FILING_URL, per_second: float = PER_SECOND) -> dict:
    """Read the annual reports not read yet. A report that can't be read is tried again next time."""
    reports = annual_reports(root, names)
    rows = {r["accn"]: r for r in load(root)}
    lock, slot = threading.Lock(), [0.0]
    local = threading.local()
    stats = collections.Counter()

    def fetch(cik, filed, accn, form):
        s = getattr(local, "s", None)
        if s is None:
            s = local.s = requests.Session()
        for attempt in range(4):
            with lock:
                at = slot[0] = max(slot[0] + 1 / per_second, time.monotonic())
            time.sleep(max(0.0, at - time.monotonic()))
            try:
                is_ads, ratio, text = read_cover(s, url.format(cik=cik, accn=accn), ua)
            except requests.RequestException as e:
                code = getattr(e.response, "status_code", None)
                if code == 404:
                    break
                if attempt == 3:
                    log.debug("ads: %s %s: %s", cik, accn, e)
                time.sleep(2 * (attempt + 1) if code != 429 else 30)
                continue
            row = {"cik": cik, "accn": accn, "filed": filed, "form": form, "ads": int(is_ads),
                   "ratio": f"{ratio:.10g}" if ratio else "", "text": text[:200]}
            with lock:
                rows[accn] = row
                stats["read"] += 1
                if stats["read"] % 500 == 0:
                    _save(root, list(rows.values()))
                    log.info("ads: %d annual reports read", stats["read"])
            return row
        with lock:
            stats["failed"] += 1
        return None

    def company(cik, todo):
        """Read the ends of a run of reports; the ones between only if the ends differ."""
        got: dict[int, dict | None] = {}

        def get(i):
            if i not in got:
                filed, accn, form = todo[i]
                got[i] = rows.get(accn) or fetch(cik, filed, accn, form)
            return got[i]

        def between(i, j):
            a, b = get(i), get(j)
            if j - i < 2 or a and b and (a["ads"], a["ratio"]) == (b["ads"], b["ratio"]):
                return
            k = (i + j) // 2
            between(i, k)
            between(k, j)
        between(0, len(todo) - 1)

    with concurrent.futures.ThreadPoolExecutor(THREADS) as ex:
        for f in [ex.submit(company, c, v) for c, v in reports.items()]:
            f.result()
    if stats["read"]:
        _save(root, list(rows.values()))
    out = {"companies": len(reports), "reports": len(rows), **stats,
           "ads_companies": len({r["cik"] for r in rows.values() if str(r["ads"]) == "1"})}
    log.info("ads: %s", out)
    return out


class Ratios:
    """Ordinary shares per listed share, by company and date."""

    def __init__(self, root: Path):
        self.by: dict[str, list[tuple[str, bool, float | None]]] = {}
        for r in load(root):
            ratio = float(r["ratio"] or 0)
            self.by.setdefault(r["cik"], []).append((r["filed"].replace("-", ""), r["ads"] == "1",
                                                     ratio if ratio >= 1e-3 else None))
        for v in self.by.values():
            v.sort()

    def of(self, cik: str, name: str):
        """A function of a count's publication day (YYYYMMDD) for a security of this Alpaca name:
        ordinary shares per listed share, or None if it is an ADS with an unknown ratio (no market
        cap is better than one that is many times too large)."""
        rows = self.by.get(cik, [])
        known = [(d, r) for d, _, r in rows if r]
        is_ads = bool(DEPOSITARY.search(name))
        said = next((x for x, _ in ratios(name + " Ordinary Shares")), None) if is_ads else None

        def ratio(day: str) -> float | None:
            row = next((x for x in reversed(rows) if x[0] <= day), rows[0] if rows else None)
            if row and row[2]:
                return row[2]
            if not is_ads and not (row and row[1]):
                return 1.0
            if known:           # not found in this report: the nearest one that states it
                return min(known, key=lambda x: abs(int(x[0]) - int(day)))[1]
            return said if said else (None if is_ads else 1.0)
        return ratio
