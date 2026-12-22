"""examples/python/usa_models.py helpers that run without LEAN: usa_benchmark (adjusted closes,
known only after the close) and usa_market_caps."""

import ast
import bisect
import os
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

MODELS = Path(__file__).resolve().parents[1] / "examples" / "python" / "usa_models.py"


def functions(*names, data_folder):
    tree = ast.parse(MODELS.read_text())
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {"bisect": bisect, "os": os, "zipfile": zipfile, "_data_folder": lambda: data_folder}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(MODELS), "exec"), ns)
    return ns


class UsaModelsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        usa = Path(self.tmp.name) / "equity" / "usa"
        (usa / "daily").mkdir(parents=True)
        (usa / "factor_files").mkdir()
        (usa / "universe").mkdir()
        bars = {"20200828": 400.0, "20200831": 100.0, "20200901": 102.0}      # a 4-for-1 split on 08-31
        with zipfile.ZipFile(usa / "daily" / "xyz.zip", "w") as z:
            z.writestr("xyz.csv", "".join(f"{d} 00:00,0,0,0,{int(c * 10000)},1\n" for d, c in bars.items()))
        (usa / "factor_files" / "xyz.csv").write_text("20200828,1,0.25,400\n20501231,1,1,0\n")
        with zipfile.ZipFile(usa / "universe" / "20200901.zip", "w") as z:
            z.writestr("20200901.csv", "sid,ticker,close,volume,dollar_volume,market_cap,shares,cik\n"
                                       "XYZ ABC,XYZ,102,10,1020,20400,200,42\nETF DEF,ETF,5,1,5,0,0,\n")
        self.ns = functions("usa_benchmark", "usa_market_caps", data_folder=self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_benchmark(self):
        bench = self.ns["usa_benchmark"]("XYZ")
        self.assertEqual(bench(datetime(2020, 8, 31)), 100.0)            # midnight: 08-28's close, adjusted
        self.assertEqual(bench(datetime(2020, 8, 31, 16)), 100.0)        # after the close: 08-31's
        self.assertEqual(bench(datetime(2020, 9, 2)), 102.0)
        with self.assertRaises(FileNotFoundError):
            self.ns["usa_benchmark"]("NOPE")

    def test_market_caps(self):
        caps = self.ns["usa_market_caps"](datetime(2020, 9, 1))
        self.assertEqual(caps, {"XYZ ABC": (20400.0, 200.0, "42"), "ETF DEF": (0.0, 0.0, "")})
        self.assertEqual(self.ns["usa_market_caps"](datetime(2020, 9, 2)), {})


if __name__ == "__main__":
    unittest.main()
