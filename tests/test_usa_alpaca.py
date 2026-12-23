"""usa-lean downloads: the Alpaca client against a fake server (keys, pagination, a rejected
symbol, the parameters that keep prices raw and tickers as traded), the monthly raw files and
resuming, and the guard that keeps the code off Alpaca's real-money trading host."""

import datetime as dt
import gzip
import json
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from usa_lean import alpaca, cli, hourly

BARS = {  # symbol -> [(YYYY-MM-DD, close)]
    "AAA": [("2016-01-04", 10.0), ("2016-01-05", 10.5), ("2016-02-01", 11.0)],
    "BBB": [("2016-01-04", 20.0), ("2016-02-01", 21.0)],
    "OLD": [("2016-01-05", 5.0)],
    "DLST": [("2016-01-04", 7.0), ("2016-01-05", 7.1)],    # delisted: in no asset list
}
ASSETS = {
    "active": [{"symbol": "AAA", "exchange": "NASDAQ", "name": "AAA Inc"},
               {"symbol": "BBB", "exchange": "NYSE", "name": "BBB Corp"},
               {"symbol": "PINK", "exchange": "OTC", "name": "Pink Sheet Co"}],
    "inactive": [{"symbol": "GONE", "exchange": "NYSE", "name": "Gone Corp"},
                 {"symbol": "003CVR016", "exchange": "OTC", "name": "Contingent Value Right"},
                 {"symbol": "021993365", "exchange": "OTC", "name": "Escrow"},
                 {"symbol": "BRK.B", "exchange": "NYSE", "name": "Class B"}],
}


class FakeAlpaca(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *args):
        pass

    def _send(self, code: int, body) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        st = self.state
        st["calls"].append((url.path, q))
        if self.headers.get("APCA-API-KEY-ID") != "key" or self.headers.get("APCA-API-SECRET-KEY") != "secret":
            return self._send(403, {"message": "forbidden"})
        if url.path == "/v2/assets":
            return self._send(200, ASSETS[q["status"]])
        if url.path == "/v2/account":
            return self._send(200, {"account_number": "PA1234567", "status": "ACTIVE", "currency": "USD"})
        if url.path == "/v1/corporate-actions":
            if q["start"].startswith("2016-01"):
                if "page_token" not in q:
                    return self._send(200, {"corporate_actions": {"cash_dividends": [{"id": "d1", "symbol": "AAA",
                                            "rate": 0.1, "ex_date": "2016-01-05"}]}, "next_page_token": "p2"})
                return self._send(200, {"corporate_actions": {"name_changes": [{"id": "n1", "old_symbol": "OLD",
                                        "new_symbol": "AAA", "process_date": "2016-01-06"}]}, "next_page_token": None})
            return self._send(200, {"corporate_actions": {}, "next_page_token": None})
        if url.path == "/v2/calendar":
            return self._send(200, [{"date": d, "open": "09:30", "close": c, "settlement_date": d}
                                    for d, c in st["calendar"] if q["start"] <= d <= q["end"]])
        if url.path == "/v2/stocks/bars" and q["timeframe"] == "30Min":
            rows = [b for b in st["half_hours"].get(q["symbols"], []) if q["start"] <= b["t"][:10] <= q["end"][:10]]
            return self._send(200, {"bars": {q["symbols"]: rows} if rows else {}, "next_page_token": None})
        if url.path == "/v2/stocks/bars":
            symbols = q["symbols"].split(",")
            if st.get("reject_all") or "BAD SYMBOL" in symbols:
                return self._send(400, {"message": "invalid symbol: BAD SYMBOL"})
            rows = [(s, d, c) for s in symbols for d, c in BARS.get(s, []) if q["start"] <= d <= q["end"]]
            start = int(q.get("page_token", 0))
            page, rest = rows[start:start + 2], rows[start + 2:]   # two bars a page: pagination is used
            bars: dict = {}
            for s, d, c in page:
                bars.setdefault(s, []).append({"t": f"{d}T05:00:00Z", "o": c, "h": c, "l": c, "c": c,
                                               "v": 1000, "n": 10, "vw": c})
            return self._send(200, {"bars": bars, "next_page_token": str(start + 2) if rest else None})
        return self._send(404, {"message": "not found"})


class AlpacaTest(unittest.TestCase):
    def setUp(self):
        FakeAlpaca.state = {"calls": []}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAlpaca)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.client = alpaca.AlpacaClient("key", "secret", min_interval=0, data_url=self.url, paper_url=self.url)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_bars_raw_as_traded_and_paginated(self):
        rows = self.client.bars(["AAA", "BBB"], "2016-01-01", "2016-01-31")
        self.assertEqual([(r["symbol"], r["date"], r["close"]) for r in rows],
                         [("AAA", "20160104", 10.0), ("AAA", "20160105", 10.5), ("BBB", "20160104", 20.0)])
        params = [q for p, q in FakeAlpaca.state["calls"] if p == "/v2/stocks/bars"]
        self.assertEqual(len(params), 2)    # two pages
        for q in params:
            self.assertEqual((q["adjustment"], q["feed"], q["asof"], q["timeframe"]), ("raw", "sip", "-", "1Day"))

    def test_rejected_symbol_is_skipped_not_the_batch(self):
        with self.assertLogs("usa_lean.alpaca", "WARNING") as logs:
            rows = self.client.bars(["AAA", "BAD SYMBOL", "BBB"], "2016-02-01", "2016-02-29")
        self.assertEqual(sorted(r["symbol"] for r in rows), ["AAA", "BBB"])
        self.assertIn("BAD SYMBOL", "".join(logs.output))
        self.client.bars(["AAA", "BAD SYMBOL"], "2016-02-01", "2016-02-29")    # not asked again
        last = [q for p, q in FakeAlpaca.state["calls"] if p == "/v2/stocks/bars"][-1]
        self.assertEqual(last["symbols"], "AAA")

    def test_a_request_alpaca_rejects_stops_the_download(self):
        alpaca.scrape_assets(self.client, self.root, today=dt.date(2016, 2, 20))
        FakeAlpaca.state["reject_all"] = True
        with self.assertRaises(alpaca.AlpacaError) as e:
            alpaca.scrape_bars(self.client, self.root, last_day=dt.date(2016, 2, 20))
        self.assertIn("usa-lean check", str(e.exception))
        self.assertEqual(len([p for p, _ in FakeAlpaca.state["calls"] if p == "/v2/stocks/bars"]), 1)

    def test_hourly(self):
        def bar(t, o, h, l, c, v):
            return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "n": 1, "vw": o}
        FakeAlpaca.state.update(calendar=[("2020-07-02", "16:00"), ("2020-11-27", "13:00")], half_hours={"SPY": [
            bar("2020-07-02T13:00:00Z", 99, 99, 90, 99, 7),          # 09:00, before the open: left out
            bar("2020-07-02T13:30:00Z", 100, 102, 99, 101, 10),      # 09:30 summer time
            bar("2020-07-02T14:00:00Z", 101, 103, 101, 102, 20),     # 10:00
            bar("2020-07-02T14:30:00Z", 102, 104, 100.5, 103, 30),   # 10:30, the same hour
            bar("2020-07-02T19:30:00Z", 103, 105, 103, 104, 40),     # 15:30
            bar("2020-07-02T20:00:00Z", 104, 109, 104, 104, 5),      # 16:00, after the close: left out
            bar("2020-11-27T14:30:00Z", 110, 111, 109, 110, 50),     # 09:30 winter time
            bar("2020-11-27T18:00:00Z", 111, 119, 111, 112, 5)]})    # 13:00 on an early-close day: left out
        with mock.patch.object(hourly, "SYMBOLS", ("SPY", "NONE")):
            stats = hourly.scrape(self.client, self.root, last_day=dt.date(2020, 11, 27))
            self.assertEqual((stats["symbols"], stats["bars"], stats["none"]), (1, 6, ["NONE"]))
            q = [q for p, q in FakeAlpaca.state["calls"] if p == "/v2/stocks/bars"][0]
            self.assertEqual((q["adjustment"], q["feed"], q["asof"]), ("raw", "sip", "-"))
            again = hourly.scrape(self.client, self.root, last_day=dt.date(2020, 11, 29))       # a Sunday
            self.assertEqual((again["symbols"], again["up_to_date"]), (0, 1))
        daily = self.root / "lean" / "equity" / "usa" / "daily"
        daily.mkdir(parents=True)
        with zipfile.ZipFile(daily / "spy.zip", "w") as z:          # official open and close
            z.writestr("spy.csv", "20200702 00:00,1000500,1050000,990000,1041000,105\n"
                                  "20201127 00:00,1100000,1110000,1090000,1105000,50\n")
        self.assertEqual(hourly.build(self.root)["symbols"], 1)
        with zipfile.ZipFile(daily.parent / "hour" / "spy.zip") as z:
            self.assertEqual(z.namelist(), ["spy.csv"])
            self.assertEqual(z.read("spy.csv").decode().splitlines(), [
                "20200702 09:00,1000500,1020000,990000,1010000,10",
                "20200702 10:00,1010000,1040000,1005000,1030000,50",
                "20200702 15:00,1030000,1050000,1030000,1041000,40",
                "20201127 09:00,1100000,1110000,1090000,1105000,50"])
        self.assertEqual(hourly.add(self.root, ["spy", "arkk"]), ["ARKK"])
        self.assertIn("ARKK", hourly.symbols(self.root))

    def test_wrong_keys(self):
        client = alpaca.AlpacaClient("key", "nope", min_interval=0, data_url=self.url, paper_url=self.url)
        with self.assertRaises(alpaca.AlpacaError) as e:
            client.assets("active")
        self.assertIn("ALPACA_PAPER_KEY_ID", str(e.exception))
        self.assertNotIn("nope", str(e.exception))

    def test_download_months_and_resume(self):
        alpaca.scrape_assets(self.client, self.root, today=dt.date(2016, 2, 20))
        last_day = dt.date(2016, 2, 20)
        alpaca.scrape_actions(self.client, self.root, last_day=last_day)
        symbols = alpaca.symbols_to_fetch(self.root)
        # not the active OTC asset nor the CUSIP-like placeholders; OLD from a rename
        self.assertEqual(symbols, ["AAA", "BBB", "BRK.B", "GONE", "OLD"])
        actions = alpaca.read_json(alpaca.actions_path(self.root, "201601"))
        self.assertEqual(sorted(actions), ["cash_dividends", "name_changes"])   # both pages kept
        stats = alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        self.assertEqual((stats["fetched"], stats["bars"]), (2, 6))
        self.client.rejected.add("GONE")      # refused once: remembered on disk for the next run
        alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        self.assertNotIn("GONE", alpaca.symbols_to_fetch(self.root))
        with gzip.open(alpaca.bars_path(self.root, "201601"), "rt") as f:
            text = f.read()
        self.assertEqual(text.splitlines()[0], ",".join(alpaca.BAR_FIELDS))
        self.assertIn("OLD,20160105,5.0", text)
        # a later run fetches only the recent month (February, within RECENT_DAYS of the last day)
        stats = alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        self.assertEqual((stats["fetched"], stats["skipped"]), (1, 1))
        # bars of a month are asked up to the last complete day only
        feb = [q for p, q in FakeAlpaca.state["calls"] if p == "/v2/stocks/bars" and q["start"] == "2016-02-01"]
        self.assertTrue(all(q["end"] == "2016-02-20" for q in feb))

    def test_tickers_added_later_are_fetched_for_months_on_disk(self):
        alpaca.scrape_assets(self.client, self.root, today=dt.date(2016, 2, 20))
        last_day = dt.date(2016, 3, 20)
        alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        jan = alpaca.bars_path(self.root, "201601")
        self.assertNotIn("DLST", {r["symbol"] for r in alpaca.read_bars(jan)})
        # QuoteMedia's ticker list: DLST is new; its preferred share and BRK_B's spelling
        qm = self.root / "QUOTEMEDIA_TICKERS.csv"
        qm.write_text("ticker,exchange,company_name\nDLST,NYSE,Delisted Inc\nDLST_P_A,NYSE,Pref\nBRK_B,NYSE,B\n")
        self.assertEqual(alpaca.add_symbols(self.root, qm), 2)
        self.assertEqual(alpaca.extra_symbols_path(self.root).read_text().split(), ["BRK.B", "DLST"])
        FakeAlpaca.state["calls"].clear()
        alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        sweep = [q for p, q in FakeAlpaca.state["calls"] if p == "/v2/stocks/bars" and "DLST" in q["symbols"]
                 and q["start"] < "2016-03"]                  # (March, the recent month, is fetched whole)
        # one request over January and February (the months on disk), not one per month
        self.assertEqual([(q["start"], q["end"][:10]) for q in sweep], [("2016-01-01", "2016-02-29")])
        alpaca.fetched_path(self.root).unlink()
        for _ in range(2):      # again, as after an interrupted run: no duplicate rows
            alpaca.fetched_path(self.root).unlink(missing_ok=True) if _ else None
            stats = alpaca.scrape_bars(self.client, self.root, last_day=last_day)
            rows = alpaca.read_bars(jan)
            self.assertEqual([r["date"] for r in rows if r["symbol"] == "DLST"], ["20160104", "20160105"])
        self.assertEqual(len([r for r in rows if r["symbol"] == "AAA"]), 2)      # the rest kept
        self.assertIn("DLST", alpaca.fetched_path(self.root).read_text().split())
        alpaca.fetched_path(self.root).unlink()     # as after an interrupted run: January is done
        stats = alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        self.assertEqual(stats["added_to"], 1)      # January only (DLST had no February bars)
        stats = alpaca.scrape_bars(self.client, self.root, last_day=last_day)
        self.assertEqual((stats["new_symbols"], stats["added_to"]), (0, 0))

    def test_bars_end_avoids_the_last_15_minutes(self):
        now = dt.datetime(2026, 12, 22, 3, 41, tzinfo=dt.timezone.utc)    # 22:41 in New York, 12-21
        self.assertEqual(alpaca.bars_end("2026-12-18", now), "2026-12-18")
        self.assertEqual(alpaca.bars_end("2026-12-21", now), "2026-12-22T03:25:00Z")

    def test_tickers_from_corporate_actions(self):
        path = alpaca.actions_path(self.root, "201601")
        alpaca.write_json(path, {"cash_mergers": [{"id": "m1", "acquirer_symbol": "BIG", "acquiree_symbol": "SMOL"}]})
        self.assertEqual(alpaca.action_symbols(self.root), {"BIG", "SMOL"})

    def test_check_reports_each_assumption(self):
        results = alpaca.check(self.client)
        names = [n for n, _, _ in results]
        self.assertIn("tickers as traded (asof=-)", names)
        self.assertEqual(dict((n, ok) for n, ok, _ in results)["paper account"], True)

    def test_cli_without_keys(self):
        with mock.patch.dict("os.environ", {"ALPACA_PAPER_KEY_ID": "", "ALPACA_PAPER_SECRET_KEY": ""}):
            with self.assertRaises(SystemExit) as e:
                cli.main(["--root", str(self.root), "assets"])
        self.assertIn("ALPACA_PAPER_KEY_ID", str(e.exception))

    def test_cli_against_the_fake(self):
        with mock.patch.dict("os.environ", {"ALPACA_PAPER_KEY_ID": "key", "ALPACA_PAPER_SECRET_KEY": "secret"}), \
                mock.patch.object(alpaca, "DATA_URL", self.url), mock.patch.object(alpaca, "PAPER_URL", self.url):
            self.assertEqual(cli.main(["--root", str(self.root), "--interval", "0", "assets"]), 0)
        self.assertTrue(list((self.root / "raw" / "alpaca" / "assets").glob("*.json.gz")))


class TimesTest(unittest.TestCase):
    def test_last_complete_day(self):
        utc = dt.timezone.utc
        self.assertEqual(alpaca.last_complete_day(dt.datetime(2026, 12, 21, 15, 0, tzinfo=utc)), dt.date(2026, 12, 20))
        self.assertEqual(alpaca.last_complete_day(dt.datetime(2026, 12, 22, 2, 0, tzinfo=utc)), dt.date(2026, 12, 21))

    def test_months(self):
        self.assertEqual(list(alpaca.months("201611", "201702")), ["201611", "201612", "201701", "201702"])
        self.assertEqual(alpaca.month_range("201602", dt.date(2030, 1, 1)), ("2016-02-01", "2016-02-29"))
        self.assertEqual(alpaca.bar_date("2016-01-04T05:00:00Z"), "20160104")


class GuardTest(unittest.TestCase):
    def test_no_real_money_trading_host(self):
        """Market data and the paper account only: never Alpaca's live trading API."""
        for path in Path(alpaca.__file__).parent.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for banned in ("//api.alpaca.markets", "ALPACA_LIVE", "ALPACA_KEY_ID"):
                self.assertNotIn(banned, text, f"{path.name} contains {banned!r}")
        self.assertEqual(urllib.parse.urlparse(alpaca.PAPER_URL).hostname, "paper-api.alpaca.markets")
        self.assertEqual(urllib.parse.urlparse(alpaca.DATA_URL).hostname, "data.alpaca.markets")


if __name__ == "__main__":
    unittest.main()
