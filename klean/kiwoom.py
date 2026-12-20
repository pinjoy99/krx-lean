"""Kiwoom Securities REST API for klean's KIWOOM-PAPER broker: 모의투자 (paper) accounts only;
klean never connects to Kiwoom's real-trading server. The parts the Python side needs: checking
credentials (`klean live kiwoom-check`), the account and a day's prices. Orders are sent by the C#
plugin (klean/plugin/KiwoomClient.cs), which shares this token cache.

Credentials come from the environment (klean loads ~/.config/krx-lean.env): KIWOOM_PAPER_APP_KEY,
KIWOOM_PAPER_SECRET_KEY, KIWOOM_PAPER_BASE_URL (tests). The key identifies the account: no account
number is needed. They are never written to klean's files or logs.

Every call is a POST with an "api-id" header; long lists page with the "cont-yn" / "next-key"
headers. Numbers come as zero-padded text, prices with a +/- sign for the day's direction.
Kiwoom's web firewall refuses Python's default User-Agent, so a browser-like one is sent.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from klean import kis
from klean.kis import KST, _parse_utc
from klean.workspace import KleanError

now_kst, in_pre_open = kis.now_kst, kis.in_pre_open     # the same KRX clock as KIS-PAPER

PAPER_URL = "https://mockapi.kiwoom.com"            # Kiwoom 모의투자: the only server klean uses
USER_AGENT = "Mozilla/5.0 (compatible; klean)"
KEYS = ("KIWOOM_PAPER_APP_KEY", "KIWOOM_PAPER_SECRET_KEY")


def configured() -> bool:
    return bool(os.environ.get("KIWOOM_PAPER_APP_KEY"))


def number(value) -> float:
    """Kiwoom's numbers: "000000100000000" -> 100000000, "+70100" -> 70100, "-177800" -> -177800."""
    text = str(value if value is not None else "").strip().replace(",", "").lstrip("+")
    try:
        return float(text) if text else 0.0
    except ValueError:
        return 0.0


def price(value) -> float:
    """A price, without the sign that says whether it went up or down."""
    return abs(number(value))


def code(value: str) -> str:
    """"A005930" -> "005930"."""
    value = (value or "").strip()
    return value[1:] if len(value) == 7 and value[0].isalpha() else value


def message_code(message: str) -> str:
    """Kiwoom's message code: "...[8005:Token이 유효하지 않습니다]" -> "8005",
    "[2000](RC4010:모의투자 영업일이 아닙니다.)" -> "RC4010"."""
    m = re.search(r"[\[(]([A-Z]{0,3}\d{3,})\s*:", message or "")
    return m.group(1) if m else ""


def trading_hours(t: dt.datetime) -> bool:
    """Kiwoom 모의투자 takes orders on weekdays, 08:00-15:30 KST (KRX holidays aside)."""
    return t.weekday() < 5 and dt.time(8, 0) <= t.time() < dt.time(15, 30)


class Kiwoom:
    def __init__(self):
        missing = [n for n in KEYS if not os.environ.get(n)]
        if missing:
            raise KleanError(f"{', '.join(missing)} not set: put the Kiwoom 모의투자 (paper) account's "
                             "KIWOOM_PAPER_APP_KEY=... and KIWOOM_PAPER_SECRET_KEY=... in ~/.config/krx-lean.env")
        self.key, self.secret = os.environ["KIWOOM_PAPER_APP_KEY"], os.environ["KIWOOM_PAPER_SECRET_KEY"]
        self.base = (os.environ.get("KIWOOM_PAPER_BASE_URL") or PAPER_URL).rstrip("/")
        self.gap = 0.35                                      # Kiwoom limits calls per second
        self._last = 0.0
        self._token = ""
        self._account = ""

    # ------------------------------------------------------------ plumbing

    def token_path(self) -> Path:
        digest = hashlib.sha256((self.base + self.key).encode()).hexdigest()[:12]
        folder = Path.home() / ".klean"
        folder.mkdir(exist_ok=True)
        return folder / f"kiwoom-token-paper-{digest}.json"

    def _post(self, path: str, body: dict, headers: dict | None = None) -> tuple[int, dict, dict]:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST", headers={
            "Content-Type": "application/json;charset=UTF-8", "Accept": "application/json",
            "User-Agent": USER_AGENT, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                status, raw, got = r.status, r.read(), dict(r.headers.items())
        except urllib.error.HTTPError as e:
            status, raw, got = e.code, e.read(), dict(e.headers.items()) if e.headers else {}
        except OSError as e:
            raise KleanError(f"Kiwoom: can't reach {self.base}: {e}") from None
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise KleanError(f"Kiwoom: HTTP {status} from {path}, not an API answer (refused by Kiwoom's web "
                             "firewall?)") from None
        return status, data, {k.lower(): v for k, v in got.items()}

    def token(self) -> str:
        if self._token:
            return self._token
        path = self.token_path()
        if path.exists():
            cached = json.loads(path.read_text())
            if _parse_utc(cached["expires_utc"]) > dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30):
                self._token = cached["token"]
                return self._token
        status, data, _ = self._post("/oauth2/token", {"grant_type": "client_credentials", "appkey": self.key,
                                                       "secretkey": self.secret})
        if not data.get("token"):
            msg = data.get("return_msg") or f"HTTP {status}"
            raise KleanError(f"Kiwoom {message_code(msg) or data.get('return_code', '')}: token: {msg}")
        self._token = data["token"]
        try:                                                 # expires_dt: yyyyMMddHHmmss, Korean time
            expires = dt.datetime.strptime(data.get("expires_dt", ""), "%Y%m%d%H%M%S").replace(tzinfo=KST)
        except ValueError:
            expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=23)
        path.write_text(json.dumps({"token": self._token, "expires_utc": expires.astimezone(dt.timezone.utc).isoformat()}))
        path.chmod(0o600)
        return self._token

    def call(self, path: str, api_id: str, body: dict, next_key: str = "") -> tuple[dict, str]:
        """(answer, next page's key or "")."""
        for attempt in range(6):
            wait = self.gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            status, data, headers = self._post(path, body, {
                "authorization": f"Bearer {self.token()}", "api-id": api_id,
                "cont-yn": "Y" if next_key else "N", "next-key": next_key})
            rc = data.get("return_code", 0)
            if rc == 0 and status < 400:
                more = headers.get("cont-yn") == "Y"
                return data, (headers.get("next-key", "") if more else "")
            msg = str(data.get("return_msg", data)).strip()
            mc = message_code(msg)
            if mc == "1700" and attempt < 5:                # too many calls per second
                time.sleep(attempt + 1)
                continue
            if mc in ("8005", "8001") and attempt == 0:      # token expired or invalid: a new one, once
                self._token = ""
                self.token_path().unlink(missing_ok=True)
                continue
            raise KleanError(f"Kiwoom {mc or rc}: {msg}")
        raise KleanError("Kiwoom: too many calls per second")

    # ------------------------------------------------------------ account and prices

    def account_number(self) -> str:
        """The 모의투자 account the key trades (ka00001), "" if Kiwoom doesn't say."""
        if not self._account:
            try:
                data, _ = self.call("/api/dostk/acnt", "ka00001", {})
                self._account = str(data.get("acctNo") or data.get("acct_no") or "").strip()
            except KleanError:
                self._account = ""
        return self._account

    def account_id(self) -> str:
        """Which account, without its number: masked, plus a short hash (server, account or key)."""
        number_ = self.account_number()
        digest = hashlib.sha256(f"{self.base}|{number_ or self.key}".encode()).hexdigest()[:10]
        shown = f"{number_[:2]}******{number_[-2:]}" if len(number_) >= 6 else "key"
        return f"kiwoom {shown} paper {digest}"

    def balance(self) -> dict:
        """{"cash": D+2 deposit, "total": cash + holdings, "holdings": [{code, name, quantity, average_price, price}]}"""
        deposit, _ = self.call("/api/dostk/acnt", "kt00001", {"qry_tp": "3"})
        cash = number(deposit.get("d2_entra")) or number(deposit.get("entr"))
        holdings, next_key = [], ""
        for _ in range(20):
            data, next_key = self.call("/api/dostk/acnt", "kt00018", {"qry_tp": "1", "dmst_stex_tp": "KRX"}, next_key)
            for h in data.get("acnt_evlt_remn_indv_tot") or []:
                if number(h.get("rmnd_qty")):
                    holdings.append({"code": code(h.get("stk_cd", "")), "name": str(h.get("stk_nm", "")).strip(),
                                     "quantity": number(h["rmnd_qty"]), "average_price": price(h.get("pur_pric")),
                                     "price": price(h.get("cur_prc"))})
            if not next_key:
                break
        return {"cash": cash, "total": cash + sum(h["quantity"] * h["price"] for h in holdings), "holdings": holdings}

    def daily_bar(self, stock: str, day: str) -> dict | None:
        """A day's raw prices (day: YYYY-MM-DD), or None if the stock didn't trade."""
        key = day.replace("-", "")
        data, _ = self.call("/api/dostk/chart", "ka10081", {"stk_cd": stock, "base_dt": key, "upd_stkpc_tp": "0"})
        for r in data.get("stk_dt_pole_chart_qry") or []:
            if r.get("dt") == key and price(r.get("cur_prc")):
                return {"open": price(r.get("open_pric")), "high": price(r.get("high_pric")), "low": price(r.get("low_pric")),
                        "close": price(r.get("cur_prc")), "volume": number(r.get("trde_qty"))}
        return None

    def orders(self, day: str) -> list[dict]:
        """A day's orders and fills (kt00007; day: YYYY-MM-DD), as Kiwoom lists them."""
        rows, next_key = [], ""
        for _ in range(50):
            data, next_key = self.call("/api/dostk/acnt", "kt00007", {
                "ord_dt": day.replace("-", ""), "qry_tp": "1", "stk_bond_tp": "1", "sell_tp": "0", "stk_cd": "",
                "fr_ord_no": "", "dmst_stex_tp": "%"}, next_key)
            rows += data.get("acnt_ord_cntr_prps_dtl") or []
            if not next_key:
                break
        return rows

    def order(self, stock: str, quantity: int, limit: float | None) -> str:
        """Used only by `klean live kiwoom-check --order` (strategies' orders go through the plugin)."""
        data, _ = self.call("/api/dostk/ordr", "kt10000" if quantity > 0 else "kt10001", {
            "dmst_stex_tp": "KRX", "stk_cd": stock, "ord_qty": str(abs(int(quantity))),
            "ord_uv": f"{limit:.0f}" if limit is not None else "", "trde_tp": "0" if limit is not None else "3", "cond_uv": ""})
        return str(data.get("ord_no", ""))

    def cancel(self, order_no: str, stock: str) -> None:
        self.call("/api/dostk/ordr", "kt10003", {"dmst_stex_tp": "KRX", "orig_ord_no": order_no, "stk_cd": stock,
                                                 "cncl_qty": "0"})


def tick_below(value: float) -> float:
    """The KRX price tick at or below ``value`` (the 2023 table), for a limit price."""
    for limit, tick in ((2_000, 1), (5_000, 5), (20_000, 10), (50_000, 50), (200_000, 100), (500_000, 500)):
        if value < limit:
            return float(int(value // tick) * tick)
    return float(int(value // 1_000) * 1_000)
