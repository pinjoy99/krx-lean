"""krx-lean krx-members: the data.krx.co.kr login and members request (against a fake site), the raw
files, and the `indices` column of the universe files."""

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from krx_lean import cli, krx_members, lean_extras
from krx_lean.krx_api import write_day

MEMBERS = {("028", "20180102"): ["005930", "000660"], ("034", "20180102"): ["005930"],
           ("028", "20180103"): ["005930", "000660", "035420"]}


class FakeSite(BaseHTTPRequestHandler):
    """data.krx.co.kr's login pages, its login form and the 지수구성종목 screen."""
    state = None

    def log_message(self, *args):
        pass

    def _send(self, body: str, cookie: str | None = None):
        data = body.encode()
        self.send_response(200)
        if cookie:
            self.send_header("Set-Cookie", f"JSESSIONID={cookie}; Path=/")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.state["calls"].append(("GET", self.path))
        self._send("<html>login</html>", cookie="anon")

    def do_POST(self):
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        st = self.state
        st["calls"].append(("POST", self.path, {k: v for k, v in form.items() if k != "pw"}))
        if self.path.endswith("MDCCOMS001D1.cmd"):
            if form.get("mbrId") != "me" or form.get("pw") != "secret":
                return self._send(json.dumps({"_error_code": "CD002", "_error_message": "아이디 또는 비밀번호 오류"}))
            if st["duplicate"] and form.get("skipDup") != "Y":
                return self._send(json.dumps({"_error_code": "CD011", "_error_message": "중복 로그인"}))
            st["logins"] += 1
            st["session"] = f"s{st['logins']}"
            return self._send(json.dumps({"_error_code": "CD001"}), cookie=st["session"])
        cookie = self.headers.get("Cookie", "")
        if st["session"] is None or f"JSESSIONID={st['session']}" not in cookie:
            return self._send("LOGOUT")
        if st["stall"]:                            # a slow answer: longer than the client's timeout
            st["stall"] -= 1
            time.sleep(0.5)
        if st["expire_next"]:                      # the site's session ends between two requests
            st["expire_next"], st["session"] = False, None
            return self._send("LOGOUT")
        assert form["bld"] == krx_members.MEMBERS_BLD and form["indIdx"] == "1", form
        codes = MEMBERS.get((form["indIdx2"], form["trdDd"]), [])
        self._send(json.dumps({"output": [{"ISU_SRT_CD": c, "ISU_ABBRV": "x", "MKTCAP": "1"} for c in codes]}))


class KrxMembersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        FakeSite.state = {"calls": [], "logins": 0, "session": None, "duplicate": False, "expire_next": False,
                           "stall": 0}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSite)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.site = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def client(self, password="secret"):
        return krx_members.KrxSiteClient("me", password, min_interval=0, site=self.site)

    def test_login_query_and_relogin_on_logout(self):
        FakeSite.state["duplicate"] = True             # logged in elsewhere: the login retries with skipDup
        c = self.client()
        self.assertEqual([r["ISU_SRT_CD"] for r in c.members("KOSPI200", "20180102")], ["005930", "000660"])
        self.assertEqual(FakeSite.state["logins"], 1)
        FakeSite.state["expire_next"] = True           # LOGOUT -> one new login, then the answer
        self.assertEqual([r["ISU_SRT_CD"] for r in c.members("KOSPI100", "20180102")], ["005930"])
        self.assertEqual(FakeSite.state["logins"], 2)
        sent = [call for call in FakeSite.state["calls"] if call[0] == "POST" and "bld" in call[2]]
        self.assertEqual(sent[-1][2], {"bld": krx_members.MEMBERS_BLD, "indIdx": "1", "indIdx2": "034",
                                       "trdDd": "20180102"})

    def test_timeouts_are_asked_again(self):
        c = self.client()
        c.timeout = 0.2
        FakeSite.state["stall"] = 2
        with mock.patch.object(krx_members, "RETRY_WAITS", (0, 0)), self.assertLogs(level="WARNING") as logs:
            self.assertEqual(len(c.members("KOSPI200", "20180102")), 2)
        self.assertEqual(sum("asking again" in m for m in logs.output), 2)
        FakeSite.state["stall"] = 3                    # more than the retries: the error goes up
        with mock.patch.object(krx_members, "RETRY_WAITS", (0, 0)), self.assertLogs(level="WARNING"):
            with self.assertRaises(krx_members.requests.exceptions.Timeout):
                c.members("KOSPI200", "20180102")

    def test_wrong_password(self):
        with self.assertRaisesRegex(krx_members.KrxLoginError, "refused for me .*CD002"):
            self.client("nope").members("KOSPI200", "20180102")

    def test_scrape_trading_days_resume_and_universe_column(self):
        for d in ("20180102", "20180103", "20180104"):
            write_day(self.root / "raw" / "krx" / "KOSPI" / "2018" / f"{d}.csv.gz",
                      [{"ISU_CD": c, "TDD_CLSPRC": "100", "ACC_TRDVOL": "1", "ACC_TRDVAL": "100", "MKTCAP": "9",
                        "LIST_SHRS": "1"} for c in ("005930", "000660", "035420")])
        write_day(self.root / "raw" / "krx" / "KOSPI" / "2018" / "20180105.csv.gz", [])     # a holiday
        c = self.client()
        stats = krx_members.scrape_members(c, self.root, start="20180101", end="20180105")
        self.assertEqual(stats, {"fetched": 6, "empty": 3, "skipped": 0})    # 3 trading days x 2 indices
        self.assertTrue(krx_members.members_path(self.root, "KOSPI200", "20180104").exists())   # old, empty: kept
        self.assertEqual(krx_members.scrape_members(c, self.root, start="20180101", end="20180105")["fetched"], 0)
        self.assertEqual(krx_members.load_members(self.root)["KOSPI200"]["20180103"], {"005930", "000660", "035420"})

        lean = self.root / "lean"
        self.assertEqual(lean_extras.build_universe(self.root, lean), 3)

        def rows(day):
            with zipfile.ZipFile(lean / "equity" / "krx" / "universe" / f"{day}.zip") as z:
                return {r.split(",")[0]: r.split(",")[7] for r in z.read(f"{day}.csv").decode().splitlines()[1:]}
        self.assertEqual(rows("20180102"), {"005930": "kospi100;kospi200", "000660": "kospi200", "035420": ""})
        # 01-03 has KOSPI 200 members of its own; KOSPI 100 carries over from 01-02
        self.assertEqual(rows("20180103"), {"005930": "kospi100;kospi200", "000660": "kospi200",
                                            "035420": "kospi200"})
        self.assertEqual(rows("20180104"), rows("20180103"))   # no members that day: the latest before it

        # a newer members file rewrites the days that use it
        self.assertEqual(lean_extras.build_universe(self.root, lean), 0)
        path = krx_members.members_path(self.root, "KOSPI200", "20180103")
        future = time.time() + 10
        os.utime(path, (future, future))
        self.assertEqual(lean_extras.build_universe(self.root, lean), 2)

    def test_members_carry_at_most_ten_days(self):
        write_day(krx_members.members_path(self.root, "KOSPI200", "20180102"), [{"ISU_SRT_CD": "005930"}])
        days = lean_extras._members_by_day(self.root)["kospi200"]
        self.assertIsNotNone(lean_extras._members_on(days, "20180112"))
        self.assertIsNone(lean_extras._members_on(days, "20180113"))
        self.assertIsNone(lean_extras._members_on(days, "20180101"))

    def test_cli_needs_the_login(self):
        env = {k: os.environ.pop(k) for k in ("KRX_ID", "KRX_PW") if k in os.environ}
        try:
            with self.assertRaisesRegex(SystemExit, "KRX_ID / KRX_PW are not set"):
                cli.main(["--root", str(self.root), "krx-members"])
        finally:
            os.environ.update(env)


if __name__ == "__main__":
    unittest.main()
