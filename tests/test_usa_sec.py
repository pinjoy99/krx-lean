"""usa-lean sec: SEC EDGAR shares outstanding (download against a fake sec.gov, the extract,
matching securities to companies, counts known only after filing and adjusted for splits)."""

import gzip
import json
import os
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from usa_lean import cli, sec


def fact(end, val, accn, filed, form="10-Q"):
    return {"end": end, "val": val, "accn": accn, "filed": filed, "form": form}


FACTS = {   # CIK -> companyfacts JSON
    "1": {"cik": 1, "entityName": "BIG CO", "facts": {
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            fact("2020-04-20", 600, "a1", "2020-05-01"),            # too small: a tagging error
            fact("2020-04-20", 1_000_000, "a1", "2020-05-01"),     # two share classes in one filing
            fact("2020-04-20", 300_000, "a1", "2020-05-01")]}}},
        "us-gaap": {"CommonStockSharesOutstanding": {"units": {"shares": [
            fact("2020-03-31", 1_200_000, "a1", "2020-05-01"),     # the cover page's wins in a1
            fact("2020-06-30", 1_250_000, "a2", "2020-08-01")]}}}}},
    "2": {"cik": 2, "entityName": "NO SHARES", "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        fact("2020-03-31", 5, "b1", "2020-05-01")]}}}}},
}
SUBMISSIONS = {
    "1": {"name": "Big Co Inc /DE/", "tickers": ["BIG", "BIG-B"], "exchanges": ["NYSE"],
          "formerNames": [{"name": "Small Co", "from": "2000", "to": "2010"}]},
    "2": {"name": "No Shares", "tickers": ["NOS"], "exchanges": []},
}


def zip_bytes(files: dict) -> bytes:
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for cik, body in files.items():
            z.writestr(f"CIK{int(cik):010d}.json", json.dumps(body))
        z.writestr("CIK0000000001-submissions-001.json", "{}")
    return buf.getvalue()


class FakeSec(BaseHTTPRequestHandler):
    agents: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        FakeSec.agents.append(self.headers.get("User-Agent"))
        body = zip_bytes(FACTS if "companyfacts" in self.path else SUBMISSIONS)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SecTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_names(self):
        self.assertEqual(sec.norm_name("The AES Corporation Common Stock"), "aes")
        self.assertEqual(sec.norm_name("AES CORP"), "aes")
        self.assertEqual(sec.norm_name("APPLE INC /CA/"), "apple")
        self.assertEqual(sec.norm_name("Apple Inc. Common Stock"), "apple")
        self.assertEqual(sec.norm_name("AES Corporation (The) Common Stock"), "aes")
        self.assertEqual(sec.norm_name("Alphabet Inc. Class A Common Stock"), "alphabet")
        self.assertEqual(sec.norm_ticker("BRK-B"), "BRK.B")

    def test_user_agent_is_required(self):
        with mock.patch.dict(os.environ, {"SEC_USER_AGENT": ""}):
            with self.assertRaises(sec.SecError):
                sec.user_agent()
            self.assertEqual(cli.main(["--root", str(self.root), "sec"]), 1)

    def test_download_and_extract(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSec)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with mock.patch.multiple(sec, FACTS_URL=f"{url}/companyfacts.zip", SUBMISSIONS_URL=f"{url}/submissions.zip"), \
                    mock.patch.dict(os.environ, {"SEC_USER_AGENT": "Test Person test@example.com"}):
                self.assertTrue(sec.scrape(self.root)["downloaded"])
                self.assertFalse(sec.scrape(self.root)["downloaded"])      # less than 7 days old
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(set(FakeSec.agents), {"Test Person test@example.com"})
        d = sec.sec_dir(self.root)
        self.assertFalse((d / "companyfacts.zip").exists())               # only the extract is kept
        with gzip.open(d / "companies.csv.gz", "rt") as f:
            self.assertEqual(f.read().splitlines()[1], "1,Big Co Inc /DE/,Small Co,BIG;BIG-B,NYSE")
        c = sec.Companies(self.root)
        self.assertEqual(list(c.series), ["1"])                            # NO SHARES has no counts
        self.assertEqual(c.series["1"].points, [("20200502", "20200420", 1_300_000), ("20200802", "20200630", 1_250_000)])
        self.assertEqual(c.series["1"].on("20200501"), None)               # filed that day: known the next
        self.assertEqual(c.series["1"].on("20200502"), ("20200420", 1_300_000))
        self.assertIsNone(c.series["1"].on("20211201"))                    # over 450 days old
        self.assertEqual(c.match(["BIG.B"], "", "20200101", "20201231"), "1")
        self.assertEqual(c.match(["XYZ"], "Small Co. Common Stock", "20200101", "20201231"), "1")   # former name
        self.assertIsNone(c.match(["BIG"], "", "20100101", "20151231"))   # BIG's counts start in 2020

    def test_shares_adjusted_for_a_split(self):
        from usa_lean import build
        s = sec.SharesSeries([("EntityCommonStockSharesOutstanding", "a", "2020-07-31", "2020-08-05", 50)])
        rows = [["20200828", "1", "0.25"], ["20501231", "1", "1"]]     # a 4-for-1 split after 2020-08-28
        factor = build.factors_on(rows)
        self.assertEqual(build.shares_on(s, factor, "20200828"), 50)
        self.assertEqual(build.shares_on(s, factor, "20200901"), 200)


if __name__ == "__main__":
    unittest.main()
