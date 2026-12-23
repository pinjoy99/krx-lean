"""usa_lean.ads: ordinary shares per ADS from the annual reports' cover pages."""
import csv
import gzip
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from usa_lean import ads

WORDINGS = {        # as found in filings and in Alpaca's names -> ordinary shares per ADS
    "Common Shares* *Not for trading, but only in connection with the listing of American Depositary Shares, each representing five Common Shares": 5,
    "American Depositary Shares, each representing 5 Ordinary Shares of nominal value US$0.50 each": 5,
    "American Depositary Shares (every five of which represent two Class A Ordinary Shares)": .4,
    "American Depositary Shares every 2 of which representing three Class A ordinary shares": 1.5,
    "American Depositary Shares (each ten (10) ADSs representing one (1) Class A share)": .1,
    "American Depositary Shares, three of which representing two Class A Ordinary Shares": 2 / 3,
    "American Depositary Shares (Each representing 1/4th of a share of Common Stock)": .25,
    "American Depositary Shares, each representing one-half of one ordinary share": .5,
    "American Depositary Shares (each representing two thousand (2,000) shares of Common Stock)": 2000,
    "American Depositary Shares (each representing sixty-thousand (60,000) Ordinary Shares)": 60000,
    "American Depositary Shares, each representing the right to receive one share of capital stock": 1,
    "American Depositary Shares (Each representing 5/9th of a Ordinary Share of SK Telecom)": 5 / 9,
    "American Depositary Shares, each of which represents ten common shares": 10,
    "American Depositary Shares, each representing one-fortieth of a preference share. "
    "American Depositary Shares, each representing two ordinary shares": 2,
    "American Depositary Shares, each representing one preferred share, without par value": 1,
}
COVER = "<html><ix:header><x>American Depositary Shares, each representing 99 shares</x></ix:header><p>Annual report</p>%s</html>"
PAGES = {
    "a18": COVER % "American Depositary Shares, each <b>representing one</b> ordinary share",
    "a19": COVER % "American Depositary Shares, each representing eight ordinary shares",
    "a20": COVER % "American&nbsp;Depositary Shares, each representing&#160;eight ordinary shares",
    "b18": COVER % "Common Shares, no par value", "b19": COVER % "Common Shares, no par value", "b20": COVER % "Common Shares",
    "c20": COVER % ("American Depositary Shares" + " word" * 4000 + " Each ADS represents 13 ordinary shares."),
}


class FakeEdgar(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        accn = self.path.rsplit("/", 1)[1][:-4]
        FakeEdgar.seen.append(accn)
        body = ("<SEC-HEADER>\n<DOCUMENT><TYPE>20-F<TEXT>" + PAGES.get(accn, "")).encode()
        self.send_response(200 if accn in PAGES else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class AdsTest(unittest.TestCase):
    def test_wordings(self):
        for text, want in WORDINGS.items():
            got = ads.ratios(text)
            self.assertTrue(got, text)
            self.assertAlmostEqual(got[0][0], want, 9, text)
        for text in ("18,700,000 American Depositary Shares representing 10,000 common shares", "Each unit represents one share and one warrant", "Depositary Shares, each representing a 1/40th interest in a preferred share"):
            self.assertFalse(ads.ratios(text), text)

    def test_scrape_and_ratios(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "raw" / "sec"
            d.mkdir(parents=True)
            with gzip.open(d / "shares.csv.gz", "wt", newline="") as f:
                w = csv.writer(f)
                w.writerow(["cik", "concept", "accn", "end", "filed", "form", "val"])
                for a in [*PAGES, "d20"]:
                    cik = {"a": 1, "b": 2, "c": 3, "d": 4}[a[0]]
                    w.writerow([cik, "x", a, f"20{a[1:]}-03-31", f"20{a[1:]}-07-01", "10-K" if a[0] == "c" else "20-F", 5000])
                w.writerow([5, "x", "e20", "2020-03-31", "2020-07-01", "10-K", 5000])      # a US company: not read
            with gzip.open(d / "companies.csv.gz", "wt", newline="") as f:
                csv.writer(f).writerows([["cik", "name", "former_names", "tickers", "exchanges"], [3, "C", "", "CCC", ""], [5, "E", "", "EEE", ""]])
            server = ThreadingHTTPServer(("127.0.0.1", 0), FakeEdgar)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{server.server_port}/{{cik}}/{{accn}}.txt"
            names = {"CCC": "C Ltd. American Depositary Shares", "EEE": "E Inc. Common Stock"}
            try:
                out = ads.scrape(root, "Test Person test@example.com", names, url, 1000)
                self.assertEqual((out["companies"], out["read"], out["failed"]), (4, 6, 1))
                self.assertEqual(sorted(FakeEdgar.seen), ["a18", "a19", "a20", "b18", "b20", "c20", "d20"])    # b19: same ends
                FakeEdgar.seen.clear()
                ads.scrape(root, "Test Person test@example.com", names, url, 1000)
                self.assertEqual(FakeEdgar.seen, ["d20"])
            finally:
                server.shutdown()
                server.server_close()
            r = ads.Ratios(root)
            a = r.of("1", "A Ltd American Depositary Shares")
            self.assertEqual([a("20170101"), a("20181231"), a("20190630"), a("20190701"), a("20260101")], [1, 1, 1, 8, 8])
            self.assertEqual(r.of("2", "B Ltd. Common Shares")("20200101"), 1)
            self.assertEqual(r.of("3", "C Ltd. American Depositary Shares")("20200101"), 13)
            self.assertIsNone(r.of("4", "D Ltd. American Depositary Shares")("20200101"))
            self.assertEqual(r.of("4", "D Ltd. American Depositary Shares (each representing two Ordinary Shares)")("20200101"), 2)
            self.assertEqual(r.of("5", "E Inc. Common Stock")("20200101"), 1)


if __name__ == "__main__":
    unittest.main()
