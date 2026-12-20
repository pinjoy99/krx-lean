"""Kiwoom (klean/kiwoom.py and the KIWOOM-PAPER side of klean/live.py and the CLI) against the
simulated Kiwoom server in tests/fake_kiwoom.py. The C# plugin's Kiwoom brokerage is checked in
tests/e2e-demo.sh."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_HERE = Path(__file__).resolve()
sys.path[:0] = [str(_HERE.parent), str(_HERE.parents[1]), str(_HERE.parents[2])]

import fake_kiwoom  # noqa: E402  (tests/fake_kiwoom.py)
from klean import cli, kiwoom, live, projects  # noqa: E402
from klean.workspace import KleanError, Workspace  # noqa: E402


class KiwoomTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.ws = Workspace(root=root / "ws", lean_root=str(root / "Lean"))
        daily = self.ws.data / "equity" / "krx" / "daily"
        daily.mkdir(parents=True)
        with zipfile.ZipFile(daily / "005930.zip", "w") as z:
            z.writestr("005930.csv", "20260930 00:00,1000000000,1010000000,990000000,1000000000,10\n")
        index = self.ws.data / "index" / "krx" / "daily"
        index.mkdir(parents=True)
        with zipfile.ZipFile(index / "kospi.zip", "w") as z:
            z.writestr("kospi.csv", "20260929 00:00,1,1,1,1,0\n20260930 00:00,1,1,1,1,0\n")
        hours = self.ws.data / "market-hours"
        hours.mkdir(parents=True)
        (hours / "market-hours-database.json").write_text(json.dumps(
            {"entries": {"Equity-krx-[*]": {"holidays": ["10/5/2026", "10/9/2026"]}}}))
        self.ws.save()
        self.server, self.fake = fake_kiwoom.serve(0, 50_000_000, self.ws.data)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        env = {"KIWOOM_PAPER_APP_KEY": "k", "KIWOOM_PAPER_SECRET_KEY": "s",
               "KIWOOM_PAPER_BASE_URL": f"http://127.0.0.1:{self.server.server_address[1]}", "HOME": str(root)}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("klean.results.is_demo_data", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_numbers(self):
        self.assertEqual(kiwoom.number("000000100000000"), 100_000_000)
        self.assertEqual(kiwoom.number("-177800"), -177_800)
        self.assertEqual(kiwoom.price("-177800"), 177_800)          # the sign is the day's direction
        self.assertEqual(kiwoom.price("+70100"), 70_100)
        self.assertEqual(kiwoom.number(""), 0)
        self.assertEqual(kiwoom.code("A005930"), "005930")
        self.assertEqual(kiwoom.code("005930"), "005930")
        self.assertEqual(kiwoom.message_code("입력 값 오류입니다[8020:입력파라미터로 ...]"), "8020")
        self.assertEqual(kiwoom.message_code("[2000](RC4010:모의투자 영업일이 아닙니다.)"), "RC4010")   # seen on 2026-12-20
        self.assertEqual(kiwoom.tick_below(133_349), 133_300)
        self.assertEqual(kiwoom.tick_below(1_999), 1_999)
        self.assertEqual(kiwoom.tick_below(612_345), 612_000)

    def test_client(self):
        k = kiwoom.Kiwoom()
        b = k.balance()
        self.assertEqual((b["cash"], b["total"], b["holdings"]), (50_000_000, 50_000_000, []))
        self.assertEqual(k.daily_bar("005930", "2026-09-30")["close"], 100_000)       # a day in the files
        self.assertEqual(k.daily_bar("005930", "2026-10-01")["close"], 102_000)       # a later day: made up by the fake
        self.assertTrue(k.account_id().startswith("kiwoom 81******11 paper "))          # never the full number
        kiwoom.Kiwoom().balance()
        self.assertEqual(self.fake.tokens, 1)                                          # the token is cached
        self.assertTrue(all(c["api_id"] for c in self.fake.calls))

    def test_user_agent(self):
        # Kiwoom's web firewall refuses Python's default User-Agent with an HTML page; klean sends another
        import urllib.request
        req = urllib.request.Request(os.environ["KIWOOM_PAPER_BASE_URL"] + "/oauth2/token", b"{}",
                                     {"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 400)
        self.assertTrue(kiwoom.Kiwoom().token().startswith("fake-token-"))

    def test_orders_page_and_cancel(self):
        k = kiwoom.Kiwoom()
        numbers = [k.order("005930", 1, 75_000) for _ in range(3)]                    # 3 rows: two pages
        rows = k.orders("2026-10-01")
        self.assertEqual([r["ord_no"] for r in rows], numbers)
        self.assertTrue(any(c["cont_yn"] == "Y" and c["next_key"] for c in self.fake.calls))
        k.cancel(numbers[0], "005930")
        cancels = [r for r in k.orders("2026-10-01") if "취소" in r["mdfy_cncl"]]
        self.assertEqual([r["ori_ord"] for r in cancels], [numbers[0]])
        with self.assertRaisesRegex(KleanError, "RC4027"):
            k.cancel(numbers[0], "005930")                                             # nothing left to cancel

    def test_expired_token_is_renewed_once(self):
        k = kiwoom.Kiwoom()
        k.token()
        k.token_path().write_text(json.dumps({"token": "stale", "expires_utc": "2099-01-01T00:00:00Z"}))
        self.assertEqual(kiwoom.Kiwoom().balance()["cash"], 50_000_000)                # 8005 for "stale", then a new one
        self.assertEqual(self.fake.tokens, 2)

    def test_paper_only(self):
        self.assertEqual(kiwoom.PAPER_URL, "https://mockapi.kiwoom.com")              # Kiwoom 모의투자
        with mock.patch.dict(os.environ, {"KIWOOM_PAPER_BASE_URL": ""}):
            self.assertEqual(kiwoom.Kiwoom().base, kiwoom.PAPER_URL)
        self.assertFalse(hasattr(kiwoom, "REAL_URL"))
        # nothing in klean can reach Kiwoom's real-trading server
        sources = [Path(kiwoom.__file__), *(Path(kiwoom.__file__).parent / "plugin").glob("*.cs")]
        for path in sources:
            text = path.read_text(encoding="utf-8")
            for banned in ("//api.kiwoom.com", "KIWOOM_APP_KEY", "KIWOOM_REAL"):
                self.assertNotIn(banned, text, f"{path.name} contains {banned!r}")

    def test_missing_credentials(self):
        with mock.patch.dict(os.environ, {"KIWOOM_PAPER_SECRET_KEY": ""}), \
                self.assertRaisesRegex(KleanError, "KIWOOM_PAPER_SECRET_KEY"):
            kiwoom.Kiwoom()

    def test_check_command_with_order(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-01T10:00"}), contextlib.redirect_stdout(out), \
                mock.patch("time.sleep"):
            self.assertEqual(cli.cmd_kiwoom_check(SimpleNamespace(code="005930", order=True)), 0)
        text = out.getvalue()
        self.assertIn("account 81******11", text)
        self.assertIn("at ₩75,000 (25% under", text)                                  # 100,000 x 0.75, on a tick
        self.assertIn("listed: A005930 현금매수", text)
        self.assertIn("canceled: yes", text)
        self.assertIn("KIWOOM-PAPER OK", text)
        self.assertEqual([o["status"] for o in self.fake.orders], ["canceled"])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-04T15:11"}), contextlib.redirect_stdout(out):
            cli.cmd_kiwoom_check(SimpleNamespace(code="005930", order=True))                # a Sunday: no order sent
        self.assertIn("test order: not sent", out.getvalue())
        self.assertEqual(len(self.fake.orders), 1)

    def test_deploy_and_sessions(self):
        project = projects.create(self.ws, "P", "python", "buy-hold")
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-01T20:00"}):
            dep = live.deploy(self.ws, project, broker="kiwoom-paper")
            with self.assertRaisesRegex(KleanError, "KIWOOM-PAPER deployment can't be backdated"):
                live.deploy(self.ws, project, broker="kiwoom-paper", start="2026-09-29")
        record = live.load(dep)
        self.assertEqual((record["broker"], record["first_session"], record["cash"]),
                         ("kiwoom-paper", "2026-10-01", 50_000_000))
        self.assertTrue(record["kiwoom_account"].startswith("kiwoom 81******11 paper "))
        other = projects.create(self.ws, "Q", "python", "buy-hold")
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-01T20:00"}), \
                self.assertRaisesRegex(KleanError, "already trades this Kiwoom account"):
            live.deploy(self.ws, other, broker="kiwoom-paper")
        self.assertEqual(live.ledger(dep)["broker"], "kiwoom-paper")
        logs = []
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-02T21:30"}), \
                mock.patch.object(live, "ensure_plugin") as build:
            self.assertEqual(live.run(self.ws, dep, log=logs.append), [])          # outside the pre-open window
        build.assert_not_called()
        self.assertIn("KIWOOM-PAPER", logs[0])
        self.assertIn("skipped", logs[0])
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-02T08:35"}):
            self.assertEqual(live.pending_sessions(self.ws, dep), ["2026-10-01"])  # day T: prices from Kiwoom
            sm = live.summary(self.ws, dep)
        self.assertEqual((sm["broker"], sm["state"]), ("kiwoom-paper", "waiting for the pre-open run"))
        self.assertIn("(KIWOOM-PAPER): next pre-open", cli.kis_note("P/x", sm))
        # the run's LEAN config names the Kiwoom brokerage and price source
        self.ws.launcher_dir.mkdir(parents=True)
        (self.ws.launcher_dir / "config.json").write_text("{}")
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-02T08:35"}), \
                mock.patch("klean.backtest.prepare", return_value=("loc", "cls", {})), \
                mock.patch("klean.backtest.launcher_args", return_value=["true"]), \
                mock.patch("subprocess.Popen") as popen:
            popen.return_value.wait.return_value = 0
            entry = live.run_session(self.ws, dep, "2026-10-01")
        cfg = json.loads((dep / "runs" / "2026-10-01" / "config.json").read_text())
        self.assertEqual((cfg["live-mode-brokerage"], cfg["krx-broker"], cfg["krx-broker-any-time"]),
                         ("KiwoomPaperBrokerage", "kiwoom", False))
        self.assertFalse(entry["ok"])                                               # nothing ran: the day failed
        live.stop(dep)
        with mock.patch.dict(os.environ, {"KLEAN_KIS_NOW": "2026-10-01T20:00"}):
            live.deploy(self.ws, other, broker="kiwoom-paper")                     # the account is free again


if __name__ == "__main__":
    unittest.main()
