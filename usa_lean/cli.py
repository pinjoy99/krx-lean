"""Command line entry point: ``usa-lean <command>`` (or ``python -m usa_lean``)."""

from __future__ import annotations

import argparse
import os
import logging
from pathlib import Path

import requests
import urllib3

from krx_lean.client import redact
from usa_lean import alpaca, build, demo, install, quotemedia, sec


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except sec.SecError as e:
        logging.error("%s", e)
        return 1
    except alpaca.AlpacaError as e:
        logging.error("%s", redact(e, *alpaca.keys_from_env()))
        return 1
    except (requests.exceptions.RequestException, urllib3.exceptions.HTTPError) as e:
        # after the client's own retries: every finished month is on disk and is skipped next time
        logging.error("network error, stopping (re-run the same command to resume): %s: %s",
                      type(e).__name__, redact(e, *alpaca.keys_from_env()))
        return 1


def _main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="usa-lean", description="US stocks and ETFs for QuantConnect LEAN: daily bars "
                                "and corporate actions from Alpaca (a free account), in LEAN's US equity format")
    p.add_argument("--root", type=Path, default=Path("usa-data"), help="data directory (default: usa-data)")
    p.add_argument("--interval", type=float, default=0.35,
                   help="min seconds between requests (default: 0.35, under the free plan's 200 a minute)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("check", help="check what this Alpaca account gets (history, delisted tickers, corporate "
                   "actions, ...) before a long download; places no orders")
    sub.add_parser("assets", help="save Alpaca's list of US equity assets (active and inactive)")
    for name, what in (("actions", "corporate actions (splits, dividends, renames, mergers)"),
                       ("bars", "daily bars of every listed and delisted ticker")):
        c = sub.add_parser(name, help=f"download {what} month by month since 2016")
        c.add_argument("--start", help="first month YYYYMM (default: 201601)")
        c.add_argument("--end", help="last month YYYYMM (default: the month of the last complete trading day)")
        c.add_argument("--force", action="store_true", help="download months already on disk again")
        if name == "bars":
            c.add_argument("--symbols", help="comma-separated tickers (default: every asset and renamed ticker)")
    sub.add_parser("all", help="assets, actions, bars (new months only), SEC shares (every two weeks, when "
                   "SEC_USER_AGENT is set) and build: the daily update")
    sub.add_parser("build", help="turn the raw files into LEAN data under <root>/lean/equity/usa")
    sub.add_parser("demo", help="SYNTHETIC demo data (made-up prices, no account) + build: for trying usa-lean and for tests")
    sc = sub.add_parser("sec", help="shares outstanding from SEC EDGAR, for market caps: downloads SEC's bulk "
                        "company facts and submissions (about 3 GB, kept only as a small extract); needs SEC_USER_AGENT")
    sc.add_argument("--force", action="store_true", help="download again even if the extract is less than 7 days old")
    sc.add_argument("--keep", action="store_true", help="keep the downloaded zips in raw/sec")
    ad = sub.add_parser("add-symbols", help="add tickers Alpaca's asset list lacks (delisted ones) to the download "
                        "list, from a file: one per line, or a CSV with a ticker column; then run `usa-lean bars`")
    ad.add_argument("file", type=Path)
    an = sub.add_parser("add-names", help="company names for delisted tickers, from a CSV with ticker and "
                        "company_name columns (QuoteMedia's QUOTEMEDIA_TICKERS.csv): used to find them at SEC")
    an.add_argument("file", type=Path)
    qm = sub.add_parser("compare-quotemedia", help="compare the build with your QuoteMedia files where both have "
                        "data: month-to-month adjusted returns, and tickers missing here (reads the file once, a few minutes)")
    qm.add_argument("prices", type=Path, help="QUOTEMEDIA_PRICES.csv")
    li = sub.add_parser("lean-install", help="copy lean/equity/usa into a LEAN Data folder (a klean workspace's data/)")
    li.add_argument("--lean-data", type=Path, required=True, help="the LEAN Data folder")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    root = args.root.expanduser()

    if args.cmd == "check":
        results = alpaca.check(alpaca.client_from_env(args.interval))
        for name, ok, detail in results:
            print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
        return 0 if all(ok for _, ok, _ in results) else 1
    if args.cmd == "demo":
        stats = demo.generate(root)
        logging.info("demo: SYNTHETIC data, %s", stats)
        build.build(root)
        return 0
    if args.cmd == "build":
        build.build(root)
        return 0
    if args.cmd == "sec":
        sec.scrape(root, keep=args.keep, max_age_days=0 if args.force else 7)
        return 0
    if args.cmd == "add-symbols":
        n = alpaca.add_symbols(root, args.file.expanduser())
        logging.info("add-symbols: %d new tickers in %s; `usa-lean bars` fetches them for every month",
                     n, alpaca.extra_symbols_path(root))
        return 0
    if args.cmd == "add-names":
        n = alpaca.add_names(root, args.file.expanduser())
        logging.info("add-names: %d names added to %s; run `usa-lean build`", n, alpaca.extra_names_path(root))
        return 0
    if args.cmd == "compare-quotemedia":
        quotemedia.print_summary(quotemedia.compare(root, args.prices.expanduser()))
        return 0
    if args.cmd == "lean-install":
        install.install(root, args.lean_data.expanduser())
        return 0

    client = alpaca.client_from_env(args.interval)
    if args.cmd in ("assets", "all"):
        alpaca.scrape_assets(client, root)
    if args.cmd in ("actions", "all"):
        alpaca.scrape_actions(client, root, getattr(args, "start", None), getattr(args, "end", None),
                              getattr(args, "force", False))
    if args.cmd in ("bars", "all"):
        symbols = args.symbols.split(",") if getattr(args, "symbols", None) else None
        alpaca.scrape_bars(client, root, symbols, getattr(args, "start", None), getattr(args, "end", None),
                           getattr(args, "force", False))
    if args.cmd == "all":
        if os.environ.get("SEC_USER_AGENT"):      # market caps: refreshed every two weeks
            sec.scrape(root, max_age_days=14)
        build.build(root)
    return 0
