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
            fact("2020-04-20", 1_300_000, "a1", "2020-05-01")]}}},
        "us-gaap": {"CommonStockSharesOutstanding": {"units": {"shares": [
            fact("2020-03-31", 1_200_000, "a1", "2020-05-01"),     # the cover page's wins in a1
            fact("2020-06-30", 1_250_000, "a2", "2020-08-01")]}}}}},
    "2": {"cik": 2, "entityName": "NO SHARES", "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        fact("2020-03-31", 5, "b1", "2020-05-01")]}}}}},
}
SUBMISSIONS = {
    "1": {"name": "Big Co Inc /DE/", "tickers": ["BIG", "BIG-B"], "exchanges": ["NYSE"], "sic": "3571", "stateOfIncorporation": "DE",
          "addresses": {"business": {"stateOrCountry": "CA"}},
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

    def test_similar_names(self):
        n = lambda s: sec.norm_name(s).split()
        self.assertTrue(sec.similar(n("The Charles Schwab Corporation"), n("SCHWAB CHARLES CORP")))
        self.assertTrue(sec.similar(n("D.R. Horton Inc."), n("HORTON D R INC /DE/")))
        self.assertTrue(sec.similar(n("GE Aerospace"), n("GENERAL ELECTRIC CO")))
        self.assertFalse(sec.similar(n("iPath Series B S&P 500 VIX Short-Term Futures ETN"), n("BARCLAYS BANK PLC")))
        self.assertFalse(sec.similar(n("First Solar Inc"), n("First Horizon Corp")))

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
            self.assertEqual(f.read().splitlines()[1], "1,Big Co Inc /DE/,Small Co,BIG;BIG-B,NYSE,CA,DE,3571")
        c = sec.Companies(self.root)
        self.assertEqual(list(c.series), ["1"])                            # NO SHARES has no counts
        self.assertEqual(c.series["1"].points, [("20200502", "20200420", 1_300_000, False),
                                                ("20200802", "20200630", 1_250_000, False)])
        self.assertEqual(c.series["1"].on("20200501"), None)               # filed that day: known the next
        self.assertEqual(c.series["1"].on("20200502"), ("20200420", 1_300_000, False))
        self.assertIsNone(c.series["1"].on("20210910"))                    # published over 400 days before
        self.assertEqual(c.match(["BIG.B"], "", "20200101", "20201231"), ["1"])
        self.assertEqual(c.match(["XYZ"], "Small Co. Common Stock", "20200101", "20201231"), ["1"])   # former name
        self.assertEqual(c.match(["BIG"], "", "20100101", "20151231"), [])  # BIG's counts start in 2020
        # found by ticker only, with another company's name: an issuer listing its ETNs' tickers
        self.assertEqual(c.match(["BIG"], "iPath Series B S&P 500 VIX ETN", "20200101", "20201231"), [])

    def test_shares_adjusted_for_a_split(self):
        from usa_lean import build
        s = sec.SharesSeries([("EntityCommonStockSharesOutstanding", "a", "2020-07-31", "2020-08-05", 50)])
        rows = [["20200828", "1", "0.25"], ["20501231", "1", "1"]]     # a 4-for-1 split after 2020-08-28
        factor = build.factors_on(rows)
        self.assertEqual(build.shares_on([s], factor, "20200828"), 50)
        self.assertEqual(build.shares_on([s], factor, "20200901"), 200)

    def test_public_float_when_shares_are_only_per_class(self):
        from usa_lean import build
        s = sec.SharesSeries([(sec.FLOAT, "k", "2020-03-31", "2020-11-15", 400_000_000_000)])   # Visa-like
        self.assertTrue(s.points[0][3])
        factor = build.factors_on([])
        self.assertEqual(build.shares_on([s], factor, "20201201", lambda d: 200.0), 2_000_000_000)
        self.assertEqual(build.shares_on([s], factor, "20201201", lambda d: None), 0)
        both = sec.SharesSeries([(sec.FLOAT, "k", "2020-03-31", "2020-11-15", 9), (
            "EntityCommonStockSharesOutstanding", "k", "2020-10-31", "2020-11-15", 1_000_000)])
        self.assertEqual(both.points[0][2:], (1_000_000, False))         # a count in the same filing wins

    def test_a_quarters_and_the_year_to_dates_averages_are_not_added(self):
        name = "WeightedAverageNumberOfSharesOutstandingBasic"
        facts = {"facts": {"us-gaap": {name: {"units": {"shares": [
            {**fact("2021-09-30", 2_819_000_000, "q3", "2021-10-26"), "start": "2021-07-01"},       # Meta-like
            {**fact("2021-09-30", 2_834_000_000, "q3", "2021-10-26"), "start": "2021-01-01"}]}}}}}
        s = sec.SharesSeries([(n, a, e, f, v) for n, a, e, f, _, v in sec.shares_rows(facts)])
        self.assertEqual(s.on("20211101"), ("20210930", 2_819_000_000, False))

    def test_clean(self):
        def series(values, name="EntityCommonStockSharesOutstanding"):
            return sec.SharesSeries([(name, f"a{i}", end, filed, v) for i, (end, filed, v) in enumerate(values)])
        q = [("2016-01-31", "2016-02-10"), ("2016-04-30", "2016-05-10"), ("2016-07-31", "2016-08-10"),
             ("2016-10-31", "2016-11-10"), ("2017-01-31", "2017-02-10")]
        one = lambda day: 1.0
        got = lambda s: [p[2] for p in s.points]
        million = series([(*q[0], 400), (*q[1], 390), (*q[2], 380_000_000), (*q[3], 370), (*q[4], 360)])
        self.assertEqual([round(x, 6) for x in got(million.clean(one))], [400, 390, 380, 370, 360])
        growth = series([(*q[0], 10), (*q[1], 11), (*q[2], 60), (*q[3], 61), (*q[4], 62)])       # a merger: kept
        self.assertEqual(got(growth.clean(one)), [10, 11, 60, 61, 62])
        first = series([(*q[0], 1_000_000), (*q[1], 1)])             # two filings: too large is the usual error
        self.assertEqual(got(first.clean(one)), [1, 1])
        # Chesapeake Utilities: many filings in a row, most of them wrong
        many = series([(*q[0], 17_700_000), (*q[1], 17_800_000_000), (*q[2], 22_200_000), (*q[3], 22_300_000_000),
                       (*q[4], 22_400_000_000), ("2017-04-30", "2017-05-10", 22_800_000_000)])
        self.assertEqual(got(many.clean(one)), [17_700_000, 17_800_000, 22_200_000, 22_300_000, 22_400_000, 22_800_000])
        # Colliers: a count that fits nothing is left out; so is one for a date already known (Alibaba, Lucid)
        odd = series([(*q[0], 50_000_000), (*q[1], 285_000), (*q[2], 50_500_000), ("2016-07-31", "2016-09-10", 404_000_000),
                      ("2015-12-31", "2016-09-11", 29_000_000), (*q[3], 51_000_000)], "CommonStockSharesOutstanding")
        self.assertEqual(got(odd.clean(one)), [50_000_000, 50_500_000, 51_000_000])
        # Berkshire: averages in Class A equivalents, then only the float (dated before the last average)
        berk = sec.SharesSeries([("WeightedAverageNumberOfSharesOutstandingBasic", "b0", "2015-09-30", "2015-11-06", 1_640_000),
                                 (sec.FLOAT, "b1", "2015-06-30", "2016-02-29", 250_000_000_000), (sec.FLOAT, "b2", "2016-06-30", "2017-02-27", 278_000_000_000)])
        self.assertEqual(berk.clean(one, lambda d: 130.0, None, lambda d: 4e8).on("20161230"), ("20150630", 250_000_000_000, True))
        # Hutchmed: a 10-for-1 share split, in two reports before the annual report with the new ratio
        hcm = series([(*q[0], 66), (*q[1], 666), (*q[2], 666), (*q[3], 690), (*q[4], 700)])
        self.assertEqual(got(hcm.clean(one, None, lambda d: 0.5 if d < "20161101" else 5.0)), [132, 133.2, 133.2, 138, 140])
        # SAP: last year's date on the cover page of a new report
        sap = series([("2017-12-31", "2018-02-28", 1229), ("2017-12-31", "2019-02-28", 1230)])
        self.assertEqual(sap.clean(one).on("20191230"), ("20171231", 1230, False))
        # CIT: another number in the count's place, in one filing: its average count is used
        dei, avg = "EntityCommonStockSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"
        cit = sec.SharesSeries([(n, f"a{i}", end, filed, v) for i, ((end, filed), a, b) in enumerate(zip(q, (98, 99, 5131, 99, 99), (98, 98, 97, 98, 98)))
                                for n, v in ((dei, a), (avg, b))])
        self.assertEqual(got(cit.clean(one)), [98, 99, 97, 99, 99])
        # every filing 1000 times too large: only the trading tells ($1m a day of a $1tn company)
        wrong = series([(*x, 10_000_000_000) for x in q])
        self.assertEqual(got(wrong.clean(one, lambda d: 100.0)), [10_000_000_000] * 5)
        self.assertEqual(got(wrong.clean(one, lambda d: 100.0, None, lambda d: 1e6)), [10_000_000] * 5)
        self.assertEqual(got(wrong.clean(one, lambda d: 100.0, None, lambda d: 1e9)), [10_000_000_000] * 5)
        # Alibaba: an 8-for-1 share split and 8 shares per ADS from then on; no ratio known: no count
        ali = series([(*q[0], 2600), (*q[1], 21_000)])
        self.assertEqual(got(ali.clean(one, None, lambda d: 1.0 if d < "20160501" else 8.0)), [2600, 2625])
        self.assertEqual(got(ali.clean(one, None, lambda d: None)), [])
        # a 20-for-1 split on 2016-08-05, between the third count's date and its filing
        split = lambda day: 0.05 if day < "20160805" else 1.0
        shares = lambda s: [round(p[2] / split(p[1])) for p in s.clean(split).points]
        for name, third in (("WeightedAverageNumberOfSharesOutstandingBasic", 2000), ("EntityCommonStockSharesOutstanding", 100),
                            ("EntityCommonStockSharesOutstanding", 2000)):        # restated, not restated, restated cover
            s = series([(*q[0], 100), (*q[1], 100), (*q[2], third), (*q[3], 2000), (*q[4], 2000)], name)
            self.assertEqual(shares(s), [2000] * 5, (name, third))

    def test_country(self):
        from usa_lean import countries as c
        self.assertEqual(c.country("F4", "E9", True), "CHN")         # Alibaba: run from China, a Cayman company
        self.assertEqual(c.country("FL", "R1", False), "USA")        # Carnival
        self.assertEqual(c.country("L2", "L2", False), "IRL")        # Medtronic
        self.assertEqual(c.country("NY", "N0", True), "LBR")         # a foreign issuer's US address
        self.assertEqual((c.country("", "DE", False), c.country("", "", False), c.country("A6", "", True)), ("USA", "", "CAN"))
        self.assertEqual(c.codes({"addresses": {"business": {"stateOrCountry": None, "countryCode": "M0"}}}), ("M0", ""))
        self.assertEqual(c.codes({}), ("", ""))
        self.assertTrue(all(len(v) == 3 for v in c.ISO3.values()))
        self.assertEqual(len(c._CODES) // 2, len(set(c._CODES[::2])))
        # an extract without countries is downloaded again
        d = sec.sec_dir(self.root)
        sec._write_gz(d / "companies.csv.gz", "cik,name,former_names,tickers,exchanges\n")
        self.assertFalse(sec._has_country(d))

    def test_funds_and_notes_are_not_their_issuer(self):
        for n in ("Bank of Montreal ZC SP ETN REDEEM 08/01/2038 USD 50 - Ser D FNGU", "ProShares Ultra Silver", "Some ETF"):
            self.assertTrue(sec.is_fund_or_note(n), n)
        self.assertFalse(sec.is_fund_or_note("UBS Group AG"))

    def test_commodity_funds(self):
        for n in ("SPDR GOLD TRUST", "iShares Bitcoin Trust ETF", "ISHARES SILVER TRUST", "World Gold Trust",
                  "United States Oil Fund, LP", "Grayscale CoinDesk Crypto 5 ETF", "Goldman Sachs Physical Gold ETF",
                  "Invesco CurrencyShares Euro Currency Trust", "United States Commodity Index Funds Trust"):
            self.assertTrue(sec.is_commodity_fund(n), n)
        for n in ("KKR & Co. Inc.", "BUCKEYE PARTNERS, L.P.", "ROYAL GOLD INC", "EXXON MOBIL CORP", "Camden Property Trust",
                  "North European Oil Royalty Trust", "NORTHERN TRUST CORP", "NATIONAL FUEL GAS CO", "Marathon Oil Corp"):
            self.assertFalse(sec.is_commodity_fund(n), n)

    def test_a_new_holding_company_and_its_predecessor(self):
        d = sec.sec_dir(self.root)
        shares = ("cik,concept,accn,end,filed,form,val\n"
                  "34088,EntityCommonStockSharesOutstanding,o1,2025-01-31,2025-02-20,10-K,4300000000\n"
                  "2115436,EntityCommonStockSharesOutstanding,n1,2026-07-31,2026-08-03,10-Q,4200000000\n")
        companies = ("cik,name,former_names,tickers,exchanges\n34088,EXXON MOBIL CORP /NJ/,,,\n"
                     "2115436,ExxonMobil Holdings Corp,,XOM,NYSE\n")
        sec._write_gz(d / "shares.csv.gz", shares)
        sec._write_gz(d / "companies.csv.gz", companies)
        c = sec.Companies(self.root)
        ciks = c.match(["XOM"], "Exxon Mobil Corporation Common Stock", "20160104", "20261221")
        self.assertEqual(ciks, ["2115436", "34088"])
        from usa_lean import build
        series = [c.series[x] for x in ciks]
        self.assertEqual(build.shares_on(series, build.factors_on([]), "20250301"), 4_300_000_000)
        self.assertEqual(build.shares_on(series, build.factors_on([]), "20260901"), 4_200_000_000)

    def test_names_for_delisted_tickers(self):
        from usa_lean import alpaca
        qm = self.root / "QUOTEMEDIA_TICKERS.csv"
        qm.write_text("ticker,exchange,company_name\nTWTR,NYSE,Twitter Inc\nBAC_P_E,NYSE,Pref\nBRK_B,NYSE,Berkshire\n")
        self.assertEqual(alpaca.add_names(self.root, qm), 2)
        self.assertEqual(alpaca.add_names(self.root, qm), 0)
        alpaca.write_json(alpaca.assets_path(self.root, "202612"),
                          {"active": [{"symbol": "BRK.B", "name": "Berkshire Hathaway Class B"}], "inactive": []})
        self.assertEqual(alpaca.known_names(self.root), {"TWTR": "Twitter Inc", "BRK.B": "Berkshire Hathaway Class B"})


if __name__ == "__main__":
    unittest.main()
