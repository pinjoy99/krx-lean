import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from krx_lean import cli, krx_api, krx_archive

DAYS = ["20191227", "20191230", "20200102", "20200103"]


class FakeClient:
    def __init__(self, empty=(), refused=(), broken=()):
        self.calls, self.empty, self.refused, self.broken = [], empty, refused, broken

    def get_day(self, name, date, endpoints):
        self.calls.append((name, date))
        assert endpoints[name] == krx_archive.DATASETS[name].endpoint
        if name in self.refused:
            raise krx_api.KrxApiError("401 Unauthorized API Call", not_approved=True)
        if (name, date) in self.broken:
            raise krx_api.KrxApiError("500")
        return [] if (name, date) in self.empty else [{"BAS_DD": date, "ISU_CD": "X", "종목": "코스피200 선물"}]


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for d in DAYS:
            krx_api.write_day(krx_api.day_path(self.root, "KOSPI", d), [{"BAS_DD": d}])
        krx_api.write_day(krx_api.day_path(self.root, "KOSPI", "20191231"), [])        # not a trading day

    def path(self, name, date):
        return krx_api.day_path(self.root, name, date, "krx_archive")

    def run_cli(self, *argv, client=None):
        with mock.patch.object(krx_archive, "client_from_env", return_value=client) as make, self.assertLogs(level="INFO") as log:
            code = cli.main(["--root", str(self.root), "krx-archive", *argv])
        return code, make, "\n".join(log.output)

    def test_wanted_days(self):
        days = krx_archive.wanted(self.root, ["futures", "master_kospi"])
        self.assertEqual(days["futures"], ["20191227", "20191230"])                 # trading days until 2019
        self.assertEqual(days["master_kospi"], ["20191227", "20200102"])            # one a month, until today
        self.assertEqual(krx_archive.wanted(self.root, ["futures"], "20200102")["futures"], DAYS[:3])
        with self.assertRaises(SystemExit):
            krx_archive.wanted(self.root / "none", ["futures"])

    def test_nothing_without_krx_permission(self):
        code, make, out = self.run_cli()
        self.assertEqual(code, 2)
        make.assert_not_called()
        self.assertIn("article 11(3)", out)
        self.assertFalse((self.root / "raw" / "krx_archive").exists())

    def test_download_resumes_and_asks_empty_days_again(self):
        client = FakeClient(empty=[("gold", "20191230")])
        argv = ("--datasets", "futures,gold", "--krx-allows-later-use")
        code, _, _ = self.run_cli(*argv, client=client)
        self.assertEqual((code, len(client.calls)), (1, 4))
        self.assertEqual(krx_api.read_day(self.path("futures", "20191227"))[0]["종목"], "코스피200 선물")
        self.assertFalse(self.path("gold", "20191230").exists())
        client = FakeClient()
        self.assertEqual(self.run_cli(*argv, client=client)[0], 0)
        self.assertEqual(client.calls, [("gold", "20191230")])

    def test_errors(self):
        days = krx_archive.wanted(self.root, ["futures", "gold"])
        client = FakeClient(refused=["futures"])
        with self.assertLogs(level="INFO") as log:
            stats = krx_archive.scrape(client, self.root, days)
        self.assertEqual((stats["not_approved"], stats["fetched"], stats["left"]), (["futures"], 2, 2))
        self.assertIn("선물 일별매매정보", "\n".join(log.output))
        code, _, _ = self.run_cli("--datasets", "futures", "--krx-allows-later-use",
                                  client=FakeClient(broken=[("futures", "20191230")]))
        self.assertEqual(code, 1)
        self.assertTrue(self.path("futures", "20191227").exists())

    def test_check_saves_nothing(self):
        code, _, out = self.run_cli("--check", client=FakeClient(refused=["options"]))
        self.assertEqual(code, 1)
        self.assertIn("options: not approved", out)
        self.assertFalse((self.root / "raw" / "krx_archive").exists())

    def test_daily_limit_is_shared_between_runs(self):
        with mock.patch.dict(os.environ, {"KRX_API_KEY": "k"}):
            client = krx_archive.client_from_env(self.root, limit=3, min_interval=0)
            answer = mock.Mock()
            answer.json.return_value = {"OutBlock_1": [{"BAS_DD": "x"}]}
            client.session.get = mock.Mock(return_value=answer)
            days = krx_archive.wanted(self.root, ["futures", "gold"])
            with self.assertLogs(level="INFO"):
                stats = krx_archive.scrape(client, self.root, days)
            self.assertEqual((stats["fetched"], stats["left"], stats["limit"]), (3, 1, True))
            again = krx_archive.client_from_env(self.root, limit=3, min_interval=0)
            with self.assertRaises(krx_archive.LimitReached):
                again.get_day("gold", "20191230", krx_archive.ENDPOINTS)
        self.assertNotIn("k\"", (self.root / "raw" / "krx_archive" / "requests.json").read_text())


if __name__ == "__main__":
    unittest.main()
