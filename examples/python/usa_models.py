"""US data types for QuantConnect LEAN, in Python (krx-lean's usa_lean).

Copy this file next to your algorithm's main.py (in a klean workspace: into the project
folder). It reads the data `usa-lean lean-install` puts in <workspace>/data:

    data/equity/usa/universe/yyyyMMdd.zip   one row per security that traded that day: sid, ticker,
                                            close, volume, dollar_volume, market_cap, shares, cik

market_cap = close x shares outstanding from SEC filings (`usa-lean sec`), known from the day after
each filing and adjusted for later splits; 0 when no SEC count is known (ETFs, funds, some
foreign companies, or before `usa-lean sec`). Delisted securities are included, each with its
own security identifier, so renames and reused tickers resolve as in LEAN's coarse universe.

    from usa_models import UsaUniverseData
    self.add_universe(UsaUniverseData, "usa-universe", Resolution.DAILY, self.select)
"""

from AlgorithmImports import *

import os
from datetime import timedelta


def _data_folder() -> str:
    return str(Globals.data_folder)


class UsaUniverseData(PythonData):
    """One row of data/equity/usa/universe/yyyyMMdd.zip. Properties: close, volume,
    dollar_volume, market_cap, shares (raw USD and shares) and cik (the SEC company, "" if none)."""

    def get_source(self, config, date, is_live):
        path = os.path.join(_data_folder(), "equity", "usa", "universe", f"{date:%Y%m%d}.zip")
        return SubscriptionDataSource(path, SubscriptionTransportMedium.LOCAL_FILE, FileFormat.CSV)

    def reader(self, config, line, date, is_live):
        if not line or line.startswith("sid"):
            return None
        c = line.split(",")

        def num(s):
            try:
                return float(s)
            except ValueError:
                return 0.0
        row = UsaUniverseData()
        row.symbol = Symbol(SecurityIdentifier.parse(c[0]), c[1])
        row.time = date
        row.end_time = date + timedelta(days=1)
        row.value = num(c[2])
        row["close"] = num(c[2])
        row["volume"] = num(c[3])
        row["dollar_volume"] = num(c[4])
        row["market_cap"] = num(c[5])
        row["shares"] = num(c[6])
        row["cik"] = c[7].strip() if len(c) > 7 else ""
        return row
