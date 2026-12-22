"""usa-lean compare-quotemedia against a QuoteMedia-style file made from the demo build."""

import contextlib
import csv
import io
import logging
import tempfile
import unittest
import zipfile
from pathlib import Path

from usa_lean import build, cli, demo, quotemedia


def fake_quotemedia(root: Path, path: Path, drop_split_of: str = "", extra: str = "QMONLY") -> None:
    """QUOTEMEDIA_PRICES.csv from the build: each security's history under its latest ticker
    (QuoteMedia's way), adj_close from LEAN's factors, optionally missing one ticker's split."""
    lean = root / "lean" / "equity" / "usa"
    rows = {}
    for mp in sorted((lean / "map_files").glob("*.csv")):
        maps = quotemedia.read_map(mp)
        name = maps[-1][1]
        fp = lean / "factor_files" / mp.name
        factor = build.factors_on([r.split(",") for r in fp.read_text().splitlines()] if fp.exists() else [])
        for t in sorted({t for _, t in maps}):
            with zipfile.ZipFile(lean / "daily" / f"{build.file_name(t)}.zip") as z:
                for line in z.read(z.namelist()[0]).decode().splitlines():
                    d = line[:8]
                    if quotemedia.ticker_on(maps, d) != t:
                        continue
                    close = int(line.split(",")[4]) / 10000
                    pf, sf = factor(d)
                    adj = close * float(pf) * (1 if name == drop_split_of else float(sf))
                    rows[(name, d)] = (close, adj)
    days = sorted({d for _, d in rows})
    for d in days[: len(days) // 2]:
        rows[(extra, d)] = (5.0, 5.0)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "date", "open", "high", "low", "close", "volume", "dividend", "split",
                    "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"])
        for (t, d), (c, a) in sorted(rows.items()):
            w.writerow([t, f"{d[:4]}-{d[4:6]}-{d[6:]}", c, c, c, c, 100, 0, 1, a, a, a, a, 100])


class CompareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        logging.disable(logging.INFO)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "usa"
        demo.generate(cls.root)
        build.build(cls.root)

    @classmethod
    def tearDownClass(cls):
        logging.disable(logging.NOTSET)
        cls.tmp.cleanup()

    def test_agreeing_sources(self):
        prices = self.root / "qm.csv"
        fake_quotemedia(self.root, prices)
        stats = quotemedia.compare(self.root, prices)
        self.assertGreater(stats["pairs"], 500)
        self.assertEqual(stats["within"]["0.5%"], stats["pairs"])     # renamed DEMO3 -> DEMO4 included
        self.assertEqual(stats["securities_off_by_2%"], 0)
        self.assertEqual(stats["quotemedia_tickers_missing"], 1)      # QMONLY
        self.assertEqual(stats["missing_sample"][0][0], "QMONLY")
        self.assertTrue((self.root / "reports" / "quotemedia-missing.csv").exists())

    def test_a_missed_split_shows(self):
        prices = self.root / "qm-nosplit.csv"
        fake_quotemedia(self.root, prices, drop_split_of="DEMO2")
        stats = quotemedia.compare(self.root, prices)
        self.assertEqual(stats["securities_off_by_2%"], 1)
        worst = stats["worst"][0]
        self.assertEqual((worst["permtick"], worst["from"][:6]), ("DEMO2", "202008"))
        self.assertIn("split", worst["our_events"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--root", str(self.root), "compare-quotemedia", str(prices)]), 0)
        self.assertIn("DEMO2", out.getvalue())

    def test_ticker_spelling(self):
        self.assertEqual(quotemedia.qm_ticker("BRK.B", {"BRK_B"}), "BRK_B")
        self.assertEqual(quotemedia.qm_ticker("BRK.B", {"BRK.B"}), "BRK.B")


if __name__ == "__main__":
    unittest.main()
