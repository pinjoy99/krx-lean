"""usa-lean build: LEAN security identifiers, factor rows, ticker histories into securities (gaps,
renames, reused tickers), the files written from the synthetic demo, and lean-install."""

import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from usa_lean import build, demo, install

ROOT = None


def setUpModule():
    global ROOT, _TMP
    _TMP = tempfile.TemporaryDirectory()
    ROOT = Path(_TMP.name)
    demo.generate(ROOT)
    build.build(ROOT)


def tearDownModule():
    _TMP.cleanup()


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


class UnitsTest(unittest.TestCase):
    def test_sid_matches_lean(self):
        # values from LEAN's own data: AAPL's map file starts 1998-01-02, A's 1999-11-18
        self.assertEqual(build.sid("AAPL", "19980102"), "AAPL R735QTJ8XC9X")
        self.assertEqual(build.sid("A", "19991118"), "A RPTMYV3VC57P")

    def test_kind(self):
        self.assertEqual(build.kind_of("ABCDW", "Abc Acquisition Corp. Warrants"), "warrant")
        self.assertEqual(build.kind_of("ABCDU", "Abc Acquisition Corp. Units"), "unit")
        self.assertEqual(build.kind_of("ABCDR", "Abc Acquisition Corp. Rights"), "right")
        self.assertEqual(build.kind_of("BAC.PRL", "Bank of America 7.25% Non-Cumulative Perpetual Preferred"), "preferred")
        self.assertEqual(build.kind_of("BRK.B", "Berkshire Hathaway Inc. Class B"), "common")
        self.assertEqual(build.kind_of("XAGEW", "LONGEVITY HEALTH HLDGS INC WT EXP 07/12/2028"), "warrant")
        self.assertEqual(build.kind_of("FCNCP", "First Citizens BancShares, Inc. Depositary Shares"), "preferred")
        self.assertEqual(build.kind_of("NTES", "NetEase, Inc. American Depositary Shares"), "common")
        self.assertEqual(build.kind_of("SPY", "SPDR S&P 500 ETF Trust"), "common")

    def test_factor_rows(self):
        bars = [("20200826", 400.0), ("20200827", 404.0), ("20200828", 400.0), ("20200831", 101.0),
                ("20200901", 102.0), ("20200902", 100.0)]
        rows, used = build.factor_rows(bars, [("20200831", 0.25)], [("20200902", 2.0)])
        self.assertEqual(rows, [["20200826", "0.9803921569", "0.25", "0"],
                                ["20200828", "0.9803921569", "0.25", "400"],
                                ["20200901", "0.9803921569", "1", "102"],
                                ["20501231", "1", "1", "0"]])
        self.assertEqual(used[0]["applied"], "yes")
        # an event outside the bars, or a dividend larger than the price, is ignored
        self.assertEqual(build.factor_rows(bars, [("20300101", 0.5)], [("20200827", 500.0)])[0], [])

    def test_split_at_gaps(self):
        days = [f"2020{m:02d}{d:02d}" for m in range(1, 13) for d in range(1, 29)]
        index = {d: i for i, d in enumerate(days)}

        def bar(d, c):
            return (d, c, c, c, c, 100)
        same = [bar(days[0], 10.0), bar(days[1], 10.0), bar(days[40], 11.0)]     # short gap, same price
        self.assertEqual(build.gap_cuts(same, index), set())
        jump = [bar(days[0], 10.0), bar(days[1], 10.0), bar(days[40], 45.0)]     # short gap, a new price level
        self.assertEqual(build.gap_cuts(jump, index), {2})
        self.assertEqual(build.slices(3, {2}), [(0, 2), (2, 3)])

    def test_split_on_the_day_the_price_moves(self):
        bars = [(f"d{i:02d}", c) for i, c in enumerate([40.0, 41.0, 40.5, 40.0, 10.1, 10.2, 10.0])]
        self.assertEqual(build.split_day(bars, 4, 0.25), 4)       # on Alpaca's date
        self.assertEqual(build.split_day(bars, 3, 0.25), 4)       # Alpaca's date a day early
        flat = [(f"d{i:02d}", 0.06) for i in range(10)]
        self.assertIsNone(build.split_day(flat, 5, 5000))         # ASTI: the price never moved
        buru = [(f"d{i:02d}", 0.0727) for i in range(15)] + [(f"d{i:02d}", 1.35) for i in range(15, 20)]
        self.assertEqual(build.split_day(buru, 8, 40), 15)       # a 1-for-40 showing 7 days late
        rows, used = build.factor_rows(flat, [("d05", 5000.0)], [])
        self.assertEqual((rows, used[0]["applied"]), ([], "skipped"))
        moved = build.factor_rows(bars, [("d03", 0.25)], [])
        self.assertEqual((moved[0][1][0], moved[1][0]["applied"]), ("d03", "moved"))   # row on the day before the move
        three_for_two = [(f"d{i}", c) for i, c in enumerate([30.0, 30.0, 30.3, 30.0])]
        self.assertIsNone(build.split_day(three_for_two, 2, 2 / 3))   # a 1% move isn't a 3-for-2 split

    def test_spin_offs(self):
        bars = [("20171201", 102.0), ("20171204", 104.3), ("20171205", 56.5), ("20171206", 55.0)]
        # an Alpaca spin_offs record: the new shares worth 30 per share on the ex date
        rows, used = build.factor_rows(bars, [], [], [("20171205", 30.0)])
        self.assertEqual(rows[1][:2], ["20171204", build._fmt((104.3 - 30.0) / 104.3)])
        self.assertEqual(used[0]["type"], "spin-off")
        # before 2022: a "1-for-3 reverse split" with the price falling 46% is taken as a spin-off
        rows, used = build.factor_rows(bars, [("20171205", 3.0)], [])
        self.assertEqual((rows[1][:3], used[0]["applied"]), (["20171204", build._fmt(56.5 / 104.3), "1"], "as spin-off"))
        # a forward split the price doesn't confirm is still just skipped
        self.assertEqual(build.factor_rows(bars, [("20171205", 0.1)], [])[1][0]["applied"], "skipped")

    def test_spin_off_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage / "fg.csv").write_text("20221201,30,31,29,30.5,1000\n20221202,31,31,30,30.8,900\n")
            actions = {"spin_offs": [{"source_symbol": "FNF", "new_symbol": "FG", "source_rate": 1,
                                      "new_rate": 0.068, "ex_date": "2022-12-01"},
                                     {"source_symbol": "XX", "new_symbol": "NOBARS", "source_rate": 1,
                                      "new_rate": 1, "ex_date": "2022-12-01"}]}
            values = build.spin_off_values(build.spin_off_events(actions), stage, ["20221130", "20221201", "20221202"])
        self.assertEqual(list(values), ["FNF"])
        self.assertAlmostEqual(values["FNF"][0][1], 0.068 * 30.5)

    def test_zip_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "lean" / "x.zip"
            z = build.ZipCache(root)
            self.assertTrue(z.write(path, "x.csv", "a\n"))
            z.save()
            mtime = path.stat().st_mtime_ns
            z = build.ZipCache(root)
            self.assertFalse(z.write(path, "x.csv", "a\n"))                 # unchanged: not compressed again
            z.save()
            self.assertEqual(path.stat().st_mtime_ns, mtime)
            path.write_bytes(b"edited by hand")
            z = build.ZipCache(root)
            self.assertTrue(z.write(path, "x.csv", "a\n"))                  # size differs: written again
            z.save()
            path.unlink()
            z = build.ZipCache(root)
            z.write(path, "x.csv", "a\n")
            z.save()
            with zipfile.ZipFile(path) as f:
                self.assertEqual(f.read("x.csv"), b"a\n")

    def test_raw_bar_fields(self):
        f = io.StringIO('symbol,date,open,high,low,close,volume,trades,vwap\nAAA,20160104,1,2,0.5,1.5,100.0,3,1.2\n'
                        '"B,B",20160104,1,2,0.5,1.5,7,,\nCCC,20160104,1,2,0.5\n')
        self.assertEqual(list(build._bar_fields(f)), [("AAA", "20160104", "1", "2", "0.5", "1.5", "100.0"),
                                                      ("B,B", "20160104", "1", "2", "0.5", "1.5", "7"),
                                                      ("CCC", "20160104", "1", "2", "0.5", "", "")])

    def test_an_older_security_does_not_take_todays_asset(self):
        old = build.Segment("PARA", "20160104", "20250806", 2000)       # Paramount, until 2025
        new = build.Segment("PARA", "20260105", "20261221", 240)        # another company since
        assets = {"active": [{"symbol": "PARA", "name": "Parabolic Technologies", "exchange": "NASDAQ"}], "inactive": []}
        secs = {s.permtick: s for s in build.securities_from({"PARA": [old, new]}, assets, ["20261221"] * 20)}
        self.assertEqual(secs["PARA"].asset["name"], "Parabolic Technologies")
        self.assertEqual(secs["PARA.1"].asset, {})

    def test_event_windows(self):
        old = build.Segment("KTRA", "20160104", "20241017", 10)
        new = build.Segment("HURA", "20241018", "20250401", 10)
        sec = build.Security([old, new])
        self.assertEqual(build.event_windows(sec), [("KTRA", "20160104", "20241018"), ("HURA", "20241017", "20250401")])
        self.assertEqual(build.event_windows(build.Security([old])), [("KTRA", "20160104", "20241017")])

    def test_rename_switches(self):
        from array import array
        r = lambda a, b: array("H", range(a, b))     # trading days a..b-1 as calendar positions
        # a plain rename (BEMO -> ADME), and one Alpaca dated 48 trading days late (CBS -> VIAC)
        cuts, links = build.rename_switches({"BEMO": r(0, 100), "ADME": r(101, 200)}, [(101, "BEMO", "ADME")])
        self.assertEqual(links, [("BEMO", 99, "ADME", 101)])
        cuts, links = build.rename_switches({"CBS": r(0, 100), "VIAC": r(100, 200)}, [(148, "CBS", "VIAC")])
        self.assertEqual(links, [("CBS", 99, "VIAC", 100)])
        # an acquirer taking over the target's ticker (NEWM -> GCI): GCI's earlier bars are cut off
        cuts, links = build.rename_switches({"NEWM": r(0, 100), "GCI": r(0, 200)}, [(100, "NEWM", "GCI")])
        self.assertEqual((links, cuts["GCI"]), ([("NEWM", 99, "GCI", 100)], {100}))
        # a new company taking the old ticker the next day (CECO -> PRDO, then a new CECO)
        cuts, links = build.rename_switches({"CECO": r(0, 300), "PRDO": r(100, 300)}, [(99, "CECO", "PRDO")])
        self.assertEqual((links, cuts["CECO"]), ([("CECO", 99, "PRDO", 100)], {100}))
        # no bars for the new ticker near the date: nothing joined
        self.assertEqual(build.rename_switches({"A": r(0, 100), "B": r(300, 400)}, [(100, "A", "B")])[1], [])


class DemoBuildTest(unittest.TestCase):
    def lean(self, *parts) -> Path:
        return ROOT.joinpath("lean", "equity", "usa", *parts)

    def test_rename_is_one_security(self):
        self.assertEqual(lines(self.lean("map_files", "demo4.csv")),
                         ["20160104,demo3,Q", "20210528,demo3,Q", "20501231,demo4,Q"])
        self.assertFalse(self.lean("map_files", "demo3.csv").exists())
        self.assertTrue(self.lean("daily", "demo3.zip").exists())   # the old ticker's bars stay in its own file

    def test_reused_ticker_and_delisting(self):
        self.assertEqual(lines(self.lean("map_files", "demo5.1.csv")), ["20160104,demo5,N", "20190628,demo5,N"])
        self.assertEqual(lines(self.lean("map_files", "demo5.csv")), ["20220301,demo5,Q", "20501231,demo5,Q"])
        with zipfile.ZipFile(self.lean("daily", "demo5.zip")) as z:
            days = [l[:8] for l in z.read("demo5.csv").decode().splitlines()]
        self.assertEqual((days[0], days[-1]), ("20160104", "20261130"))
        self.assertFalse(any("20190629" <= d < "20220301" for d in days))

    def test_factor_files(self):
        demo2 = lines(self.lean("factor_files", "demo2.csv"))
        before = [r for r in demo2 if r.startswith("20200828,")][0].split(",")
        self.assertEqual(before[2], "0.25")
        self.assertEqual(lines(self.lean("factor_files", "demo6.csv"))[-2:][0].split(",")[:3], ["20230131", "1", "10"])
        self.assertEqual(demo2[-1], "20501231,1,1,0")

    def test_daily_prices_in_deci_cents(self):
        with zipfile.ZipFile(self.lean("daily", "demo1.zip")) as z:
            first = z.read("demo1.csv").decode().splitlines()[0].split(",")
        self.assertEqual(first[0], "20160104 00:00")
        self.assertTrue(all(v.isdigit() for v in first[1:]))

    def test_coarse(self):
        day = lines(self.lean("fundamental", "coarse", "20210601.csv"))
        tickers = [l.split(",")[1] for l in day]
        self.assertEqual(tickers, ["DEMO1", "DEMO2", "DEMO4", "DEMO6", "DEMOE"])   # no warrant
        demo4 = [l for l in day if ",DEMO4," in l][0].split(",")
        self.assertEqual(demo4[0], build.sid("DEMO3", "20160104"))    # LEAN's id: the first ticker
        self.assertAlmostEqual(float(demo4[4]), float(demo4[2]) * int(demo4[3]), delta=1)
        self.assertEqual(demo4[5], "False")

    def test_securities_csv(self):
        rows = {l.split(",")[0]: l.split(",") for l in lines(ROOT / "securities.csv")[1:]}
        self.assertEqual(rows["DEMO4"][2], "DEMO3;DEMO4")
        self.assertEqual(rows["DEMO5.1"][5], "no")
        self.assertEqual(rows["DEMOW"][7], "warrant")
        self.assertTrue(self.lean(demo.MARKER).exists())

    def test_universe_market_caps(self):
        def day(d):
            with zipfile.ZipFile(self.lean("universe", f"{d}.zip")) as z:
                rows = z.read(f"{d}.csv").decode().splitlines()
            self.assertEqual(rows[0], build.UNIVERSE_HEADER.strip())
            return {r.split(",")[1]: r.split(",") for r in rows[1:]}
        before, after = day("20200828"), day("20200901")
        # DEMO2's 4-for-1 split: the count filed before it is adjusted, the market cap doesn't jump
        self.assertEqual((before["DEMO2"][6], after["DEMO2"][6]), ("50000000", "200000000"))
        self.assertLess(abs(int(after["DEMO2"][5]) / int(before["DEMO2"][5]) - 1), 0.2)
        self.assertEqual(int(before["DEMO1"][5]), round(float(before["DEMO1"][2]) * 100_000_000))
        self.assertEqual(before["DEMOE"][5:8], ["0", "0", ""])            # an ETF: no SEC company
        self.assertNotIn("DEMOW", before)                                # no warrants, as in coarse
        rows = {l.split(",")[0]: l.split(",") for l in lines(ROOT / "securities.csv")[1:]}
        # the old DEMO5 by name (SEC has no ticker for it), the new one by ticker
        self.assertEqual((rows["DEMO5.1"][9], rows["DEMO5"][9], rows["DEMO4"][9]), ("9000005", "9000006", "9000003"))
        self.assertEqual(day("20190627")["DEMO5"][7], "9000005")
        # the first quarter: no count published yet (DEMO1's first filing is on 2016-02-10)
        self.assertEqual(day("20160104")["DEMO1"][5], "0")
        self.assertNotEqual(day("20160211")["DEMO1"][5], "0")
        self.assertEqual(before["DEMO6"][-1], "IRL")
        # fundamentals: DEMO1's latest filing (filed 2020-08-10, 100M shares), DEMO2 a loss
        self.assertEqual(before["DEMO1"][8:], ["2000000000", "200000000", "300000000", "1500000000", "4000000000", "USA"])
        self.assertEqual(int(before["DEMO2"][9]), -50_000_000)
        self.assertEqual(before["DEMOE"][8:], [""] * 6)
        self.assertEqual(day("20160104")["DEMO1"][8:], [""] * 5 + ["USA"])          # nothing filed yet

    def test_rebuild_keeps_unchanged_files(self):
        coarse = self.lean("fundamental", "coarse", "20200102.csv")
        daily = self.lean("daily", "demo1.zip")
        before = (coarse.stat().st_mtime_ns, daily.stat().st_mtime_ns)
        stale = self.lean("map_files", "stale.csv")
        stale.write_text("20160104,stale\n")
        build.build(ROOT)
        self.assertEqual((coarse.stat().st_mtime_ns, daily.stat().st_mtime_ns), before)
        self.assertFalse(stale.exists())


class InstallTest(unittest.TestCase):
    def test_install_mirrors_the_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "market-hours").mkdir()
            (data / "market-hours" / "market-hours-database.json").write_text("{}")
            sample = data / "equity" / "usa" / "map_files" / "fb.csv"     # LEAN's sample data
            sample.parent.mkdir(parents=True)
            sample.write_text("20120518,fb,Q\n20501231,fb,Q\n")
            minute = data / "equity" / "usa" / "minute" / "spy" / "x.zip"
            minute.parent.mkdir(parents=True)
            minute.write_text("x")
            stats = install.install(ROOT, data)
            self.assertFalse(sample.exists())
            self.assertTrue(minute.exists())        # other resolutions are left alone
            self.assertEqual(stats["securities"], 8)
            self.assertTrue((data / "equity" / "usa" / "fundamental" / "coarse" / "20210601.csv").exists())
            self.assertTrue((data / "equity" / "usa" / "universe" / "20210601.zip").exists())
            self.assertEqual(install.install(ROOT, data)["copied"], 0)


if __name__ == "__main__":
    unittest.main()
