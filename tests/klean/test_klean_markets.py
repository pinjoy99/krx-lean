"""klean in a US workspace (market "usa", 0.0.59): the market setting, US templates and helpers,
data status, doctor, the daily update through usa-lean, the schedule, and what stays KRX-only."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve()
sys.path[:0] = [str(_HERE.parent), str(_HERE.parents[2])]

from klean import backtest, cli, params, projects, research, results, schedule
from klean.workspace import CONFIG_NAME, KleanError, Workspace, check, guess_market


def write_us_data(data: Path, demo: bool = False) -> None:
    usa = data / "equity" / "usa"
    for sub in ("daily", "map_files", "factor_files", "fundamental/coarse", "universe"):
        (usa / sub).mkdir(parents=True, exist_ok=True)
    for t in ("spy", "aapl"):
        with zipfile.ZipFile(usa / "daily" / f"{t}.zip", "w") as z:
            z.writestr(f"{t}.csv", "20240102 00:00,1,1,1,4700000,10\n20240103 00:00,1,1,1,4710000,10\n")
        (usa / "map_files" / f"{t}.csv").write_text(f"19980102,{t},Q\n20501231,{t},Q\n")
        (usa / "factor_files" / f"{t}.csv").write_text("19980102,1,1,0\n20501231,1,1,0\n")
    for d in ("20240102", "20240103"):
        (usa / "fundamental" / "coarse" / f"{d}.csv").write_text("SPY R735QTJ8XC9X,SPY,471,10,4710,True,1,1\n"
                                                                  "AAPL R735QTJ8XC9X,AAPL,185,10,1850,True,1,1\n")
        with zipfile.ZipFile(usa / "universe" / f"{d}.zip", "w") as z:
            z.writestr(f"{d}.csv", "sid,ticker,close,volume,dollar_volume,market_cap,shares,cik\n"
                                   "SPY R735QTJ8XC9X,SPY,471,10,4710,0,0,\nAAPL R735QTJ8XC9X,AAPL,185,10,1850,2.9e12,1.5e10,320193\n")
    (data / "market-hours").mkdir(parents=True, exist_ok=True)
    (data / "market-hours" / "market-hours-database.json").write_text(json.dumps(
        {"entries": {"Equity-usa-[*]": {"holidays": ["1/1/2024", "1/15/2024"]}}}))
    if demo:
        (usa / "SYNTHETIC-DEMO-DATA.txt").write_text("demo")


def run(argv):
    """cli.main's exit code and everything it printed (a KleanError is printed, exit code 1)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.main(argv)
    return code, out.getvalue()


class MarketTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.ws = Workspace(root=root / "ws", lean_root=str(root / "Lean"), market="usa")
        self.ws.data.mkdir(parents=True)
        self.ws.save()
        write_us_data(self.ws.data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_market_saved_loaded_and_guessed(self):
        self.assertEqual(Workspace.load(self.ws.root).market, "usa")
        cfg = json.loads((self.ws.root / CONFIG_NAME).read_text())
        del cfg["market"]                                                  # a klean.json before 0.0.59
        (self.ws.root / CONFIG_NAME).write_text(json.dumps(cfg))
        self.assertEqual(Workspace.load(self.ws.root).market, "usa")       # usa_lean's universe files
        self.assertEqual(guess_market(Path(self.tmp.name) / "nothing"), "krx")
        lean_sample = Path(self.tmp.name) / "sample"                       # LEAN's own US sample data
        (lean_sample / "equity" / "usa" / "daily").mkdir(parents=True)
        (lean_sample / "equity" / "usa" / "daily" / "aapl.zip").write_bytes(b"")
        self.assertEqual(guess_market(lean_sample), "krx")

    def test_config_market(self):
        with mock.patch.object(Path, "cwd", return_value=self.ws.root):
            code, out = run(["config", "set", "market", "nyse"])
            self.assertEqual(code, 1)
            self.assertIn("market is one of", out)
            self.assertIn("can't be unset", run(["config", "unset", "market"])[1])
            self.assertEqual(run(["config", "set", "market", "krx"])[0], 0)
        self.assertEqual(Workspace.load(self.ws.root).market, "krx")

    def test_projects(self):
        for language in ("python", "csharp"):
            for template in projects.USA_TEMPLATES:
                name = f"{language}-{template}"
                p = projects.create(self.ws, name, language, template)
                main = projects.main_file(p).read_text()
                models = "usa_models.py" if language == "python" else "UsaModels.cs"
                self.assertFalse((p / models).exists(), name)       # plain QuantConnect code since 0.0.65
                self.assertFalse((p / "krx_models.py").exists() or (p / "KrxModels.cs").exists(), name)
                self.assertNotRegex(main, r"usa_models|UsaModels|klean\.|krx_lean|usa_lean", name)
                self.assertRegex(main, r'(set_benchmark|SetBenchmark)\("SPY"\)', name)
                self.assertNotIn("Market.KRX", main, name)
                self.assertIn("SPY", main, name)
                self.assertEqual(projects.models_state(p, "usa"), "not needed")
                self.assertEqual(json.loads((p / "config.json").read_text())["algorithm-language"],
                                 {"python": "Python", "csharp": "CSharp"}[language])        # the LEAN CLI's
                self.assertIsNone(projects.update_models(p, "usa"))
                start = "2017-01-01" if template in ("top-market-cap", "value") else "2024-01-02"
                found = {e["name"]: e["default"] for e in params.find(p, "usa")}
                self.assertEqual(found["start_date"], start, name)
                self.assertNotIn("start_date", {e["name"] for e in params.find(p, "krx")}, name)
                nb = json.loads((p / "research.ipynb").read_text())
                self.assertIn("market_cap", "".join(c["source"] for c in nb["cells"]))
        self.assertEqual(projects.models_row(self.ws), ("US models in projects", True, "not needed (plain QuantConnect code)"))
        shutil.copy(projects.USA_PY_MODELS, self.ws.root / "python-value" / "usa_models.py")      # an older project
        self.assertEqual(projects.models_row(self.ws), ("US models in projects", True, "all current"))

    def test_lean_settings_of_the_market(self):
        with mock.patch("klean.live.ensure_plugin") as plugin:
            self.assertEqual(backtest.market_config(self.ws)["fundamental-data-provider"],
                             "QuantConnect.Krx.UsaFundamentalDataProvider")
            plugin.assert_called_once_with(self.ws)
            self.assertEqual(backtest.market_config(mock.Mock(market="krx")), {})
            plugin.assert_called_once()

    def test_value_template_is_for_the_us_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            krx = mock.Mock(root=Path(tmp), market="krx")
            with self.assertRaisesRegex(KleanError, "US workspaces"):
                projects.create(krx, "V", "python", "value")
            self.assertFalse((Path(tmp) / "V").exists())

    def test_demo_projects_use_demo_tickers(self):
        (self.ws.equity / "SYNTHETIC-DEMO-DATA.txt").write_text("demo")
        p = projects.create(self.ws, "D", "python", "buy-hold")
        main = (p / "main.py").read_text()
        self.assertIn('self.set_benchmark("DEMOE")', main)
        self.assertIn('"ticker", "DEMO1"', main)
        p = projects.create(self.ws, "T", "csharp", "top-market-cap")
        self.assertIn('SetBenchmark("DEMOE")', (p / "Main.cs").read_text())

    def test_data_status_and_doctor(self):
        st = results.data_status(self.ws)
        self.assertEqual((st["market"], st["securities"], st["first_date"], st["last_date"], st["active"]),
                         ("usa", 2, "20240102", "20240103", 2))
        self.assertEqual(st["market_caps"], {"day": "20240103", "with_cap": 1, "rows": 2})
        self.assertEqual(results.last_data_date(self.ws), "20240103")
        rows = {item: (ok, detail) for item, ok, detail in check(self.ws)}
        self.assertEqual(rows["market"], (True, "US (usa)"))
        for item in ("US daily data", "US coarse universe", "SPY (benchmark)", "Equity-usa market hours"):
            self.assertTrue(rows[item][0], item)
        self.assertNotIn("KOSPI 200 index (benchmark)", rows)
        out = io.StringIO()
        with mock.patch.object(Path, "cwd", return_value=self.ws.root), contextlib.redirect_stdout(out):
            cli.main(["status", "data"])
        self.assertIn("US data in", out.getvalue())
        self.assertIn("1 of 2 with a market cap", out.getvalue())

    def test_benchmark_name(self):
        code = self.ws.root / "P"
        code.mkdir()
        (code / "main.py").write_text('self.set_benchmark(usa_benchmark("SPY"))\n')
        # the close known at midnight UTC of 2024-01-04 is 01-03's (471.0)
        self.assertEqual(results.benchmark_name(self.ws, code, {}, [(1704326400, 471.0)]), "SPY")

    def test_update_data_runs_usa_lean(self):
        root = Path(self.tmp.name) / "usa-data"
        write_us_data(root / "lean")       # lean/equity/usa as usa-lean build writes it
        calls = []

        def fake_main(argv):
            calls.append(argv)
            return 0
        env = {"ALPACA_PAPER_KEY_ID": "x", "ALPACA_PAPER_SECRET_KEY": "y", "SEC_USER_AGENT": ""}
        with mock.patch.object(Path, "cwd", return_value=self.ws.root), mock.patch.dict(os.environ, env), \
                mock.patch("usa_lean.cli.main", fake_main), contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["update", "data", "--root", str(root), "--env-file", "/nonexistent"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [["--root", str(root), "all"]])
        self.assertIn("SEC_USER_AGENT is not set", out.getvalue())
        self.assertEqual(Workspace.load(self.ws.root).data_root, str(root.resolve()))
        with mock.patch.object(Path, "cwd", return_value=self.ws.root), \
                mock.patch.dict(os.environ, {"ALPACA_PAPER_KEY_ID": ""}):
            self.assertIn("ALPACA_PAPER_KEY_ID", run(["update", "data", "--env-file", "/nonexistent"])[1])
            self.assertIn("KRX data", run(["update", "members", "--env-file", "/nonexistent"])[1])

    def test_krx_only_commands(self):
        with mock.patch.object(Path, "cwd", return_value=self.ws.root):
            code, out = run(["live", "status"])
            self.assertEqual(code, 1)
            self.assertIn("KRX-only", out)
            with self.assertRaisesRegex(KleanError, "usa_lean data root"):
                cli.install_data(self.ws, zip_path=Path("lean.zip"))

    def test_schedule(self):
        self.assertEqual(schedule.jobs_for(self.ws), ("usa-data",))
        self.assertEqual(schedule.jobs_for(Workspace(root=self.ws.root, lean_root="", market="krx")), ("data", "kis"))
        t, days, _, _ = schedule.JOBS["usa-data"]
        with mock.patch.dict(os.environ, {"TZ": "Asia/Seoul"}):
            import time
            time.tzset()
            try:
                # 18:30 New York = 08:30 Seoul the next day in winter, 07:30 in summer
                self.assertEqual(schedule.local_slots(t, days, year=2026, tz=schedule.NEW_YORK), ["30 7,8 * * 2-6"])
            finally:
                os.environ.pop("TZ", None)
                time.tzset()

    def test_research_lib_has_both_models(self):
        nb = research.usa_notebook_template(True)
        self.assertIn("DEMOE", "".join(c["source"] for c in nb["cells"]))


if __name__ == "__main__":
    unittest.main()
