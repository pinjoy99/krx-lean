"""Index members (KOSPI 200, KOSPI 100) for each trading day, from KRX's data site.

The KRX Open API has index levels but no index members. KRX's data site (data.krx.co.kr, the
지수구성종목 screen) has them for any date from 2014-05-02, but since 2026 it answers only
logged-in users: it needs a free KRX member account, read from ``KRX_ID`` / ``KRX_PW``
(klean loads them from ~/.config/krx-lean.env). The login works like pykrx's.

Raw answers are stored losslessly as ``raw/krx_members/{INDEX}/{YYYY}/{YYYYMMDD}.csv.gz``
(ISU_SRT_CD, ISU_ABBRV, MKTCAP, ...). A date with no answer is stored as an empty file so it
isn't asked again (except for the last few days, which KRX may still fill in).

KRX moved the site behind a login because bots overloaded it: requests here are slow (one a
second by default) and only for dates not already on disk. The data belongs to KRX: keep it
for your own research.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import time
from pathlib import Path

import requests

from krx_lean import krx_api
from krx_lean.client import Client

log = logging.getLogger(__name__)

SITE = "https://data.krx.co.kr"
LOGIN_PAGE = "/contents/MDC/COMS/client/MDCCOMS001.cmd"
LOGIN_JSP = "/contents/MDC/COMS/client/view/login.jsp?site=mdc"
LOGIN_URL = "/contents/MDC/COMS/client/MDCCOMS001D1.cmd"
DATA_URL = "/comm/bldAttendant/getJsonData.cmd"
REFERER = "/contents/MDC/MDI/outerLoader/index.cmd"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
MEMBERS_BLD = "dbms/MDC/STAT/standard/MDCSTAT00601"       # [11006] 지수구성종목

# name -> (indIdx, indIdx2) on the 지수구성종목 screen. Checked against the real site on 2026-12-21:
# 200 and 100 members on 2014-05-02, 2018-01-02, 2022-12-02 and 2026-12-18.
INDICES = {"KOSPI200": ("1", "028"), "KOSPI100": ("1", "034")}
FIRST_DATE = "20140502"            # the site has no members before this date
RETRY_WAITS = (10, 30, 90, 270)    # seconds before asking again after a timeout


class KrxLoginError(Exception):
    """The KRX site refused the login, or keeps answering LOGOUT after one."""


def credentials_from_env() -> tuple[str, str]:
    user, password = os.environ.get("KRX_ID", "").strip(), os.environ.get("KRX_PW", "")
    if not user or not password:
        raise SystemExit("KRX_ID / KRX_PW are not set: index members need a (free) member account on "
                         "data.krx.co.kr; put KRX_ID=... and KRX_PW=... in ~/.config/krx-lean.env")
    return user, password


class KrxSiteClient(Client):
    """A logged-in session on data.krx.co.kr. Logs in on the first request, and again once
    when the site answers LOGOUT (its sessions last about an hour)."""

    def __init__(self, user: str, password: str, min_interval: float = 1.0, site: str = SITE):
        super().__init__(base_url=site, min_interval=min_interval)
        self.user, self._password = user, password
        self.session.headers["User-Agent"] = USER_AGENT
        self.logged_in = False

    def _url(self, path: str) -> str:
        return self.base_url + path

    def login(self) -> None:
        self.session.cookies.clear()
        self._throttle()
        self.session.get(self._url(LOGIN_PAGE), timeout=self.timeout)
        self.session.get(self._url(LOGIN_JSP), headers={"Referer": self._url(LOGIN_PAGE)}, timeout=self.timeout)
        form = {"mbrNm": "", "telNo": "", "di": "", "certType": "", "mbrId": self.user, "pw": self._password}
        for _ in range(2):
            self._throttle()
            resp = self.session.post(self._url(LOGIN_URL), data=form, headers={"Referer": self._url(LOGIN_PAGE)},
                                     timeout=self.timeout)
            try:
                answer = resp.json()
            except ValueError:
                raise KrxLoginError(f"KRX login: unexpected answer (HTTP {resp.status_code})") from None
            code = answer.get("_error_code", "")
            if code == "CD011" and "skipDup" not in form:     # logged in elsewhere: take over that session
                form["skipDup"] = "Y"
                continue
            break
        if code == "CD010":
            raise KrxLoginError("KRX login: the site asks you to change your password (log in on "
                                "data.krx.co.kr in a browser, change it, and update KRX_PW)")
        if code != "CD001":
            raise KrxLoginError(f"KRX login refused for {self.user} ({code or 'no code'}: "
                                f"{answer.get('_error_message', '')}): check KRX_ID / KRX_PW")
        self.logged_in = True
        log.info("krx-members: logged in to data.krx.co.kr as %s", self.user)

    def query(self, bld: str, **params) -> list[dict]:
        for attempt in range(2):
            if not self.logged_in:
                self.login()
            resp = self._post_data({"bld": bld, **params})
            if resp.text.strip() == "LOGOUT":
                self.logged_in = False
                if attempt == 0:
                    log.info("krx-members: the KRX session ended, logging in again")
                    continue
                raise KrxLoginError("data.krx.co.kr answers LOGOUT right after a login")
            try:
                data = resp.json()
            except ValueError:
                raise KrxLoginError(f"data.krx.co.kr: unexpected answer {resp.text[:120]!r}") from None
            return data.get("output") or data.get("OutBlock_1") or []
        return []

    def _post_data(self, form: dict):
        """POST a data query, asking again after a timeout or a dropped connection (the site
        sometimes stalls for a while): after 10, 30, 90 and 270 seconds, then give up."""
        for attempt in range(len(RETRY_WAITS) + 1):
            self._throttle()
            try:
                resp = self.session.post(self._url(DATA_URL), data=form,
                                         headers={"Referer": self._url(REFERER), "X-Requested-With": "XMLHttpRequest"},
                                         timeout=self.timeout)
                if resp.status_code not in (500, 502, 503, 504):
                    resp.raise_for_status()
                    return resp
                problem = f"HTTP {resp.status_code}"
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                if attempt == len(RETRY_WAITS):
                    raise
                problem = type(e).__name__
            if attempt == len(RETRY_WAITS):
                resp.raise_for_status()
            log.warning("krx-members: %s from data.krx.co.kr, asking again in %d s", problem, RETRY_WAITS[attempt])
            time.sleep(RETRY_WAITS[attempt])

    def members(self, index: str, date: str) -> list[dict]:
        group, number = INDICES[index]
        return self.query(MEMBERS_BLD, indIdx=group, indIdx2=number, trdDd=date)


def client_from_env(min_interval: float = 1.0) -> KrxSiteClient:
    user, password = credentials_from_env()
    return KrxSiteClient(user, password, min_interval=min_interval)


def members_path(root: Path, index: str, date: str) -> Path:
    return krx_api.day_path(root, index, date, "krx_members")


def trading_days(root: Path, start: str, end: str) -> list[str]:
    """Trading days in [start, end]: the dates of the KOSPI price files (empty files are
    non-trading days), or weekdays when there are none yet."""
    days = sorted(p.name[:8] for p in (root / "raw" / "krx" / "KOSPI").glob("*/*.csv.gz")
                  if start <= p.name[:8] <= end and krx_api.has_rows(p))
    return days or list(krx_api.weekdays(start, end))


def scrape_members(client: KrxSiteClient, root: Path, indices: list[str] | None = None,
                   start: str | None = None, end: str | None = None, force: bool = False) -> dict:
    """Fetch the members of each index for every trading day not already on disk, oldest day first."""
    today = dt.datetime.now(krx_api.KST).date()
    end = end or today.strftime("%Y%m%d")
    recent = (today - dt.timedelta(days=krx_api.RECENT_DAYS)).strftime("%Y%m%d")
    start = max(start or FIRST_DATE, FIRST_DATE)
    stats = {"fetched": 0, "empty": 0, "skipped": 0}
    days = trading_days(root, start, end)
    for date in days:                        # day by day, every index: a partial run is usable for all of them
        for index in indices or list(INDICES):
            path = members_path(root, index, date)
            if path.exists() and not force:
                stats["skipped"] += 1
                continue
            rows = client.members(index, date)
            if rows or date < recent:
                krx_api.write_day(path, rows)
            stats["fetched"] += 1
            if not rows:
                stats["empty"] += 1
            if stats["fetched"] % 100 == 0:
                log.info("krx-members: %s %s (%s)", index, date, stats)
    log.info("krx-members: %s", stats)
    return stats


def load_members(root: Path) -> dict[str, dict[str, set[str]]]:
    """index -> date -> member codes, from the raw files."""
    out: dict[str, dict[str, set[str]]] = {}
    for path in (root / "raw" / "krx_members").glob("*/*/*.csv.gz"):
        rows = krx_api.read_day(path)
        if rows:
            out.setdefault(path.parent.parent.name, {})[path.name[:8]] = {r["ISU_SRT_CD"] for r in rows}
    return out
