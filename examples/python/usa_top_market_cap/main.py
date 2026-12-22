# region imports
from AlgorithmImports import *
from usa_models import UsaUniverseData
# endregion


class UsaTopMarketCapAlgorithm(QCAlgorithm):
    """usa_lean example strategy: every month, hold the N largest US companies by market cap
    (close x SEC shares outstanding), equal weight. Delisted companies are part of the universe
    (no survivorship bias). Needs `usa-lean sec` before the build, else every market cap is 0.

    Assumptions: one security per company (the most traded share class, so GOOG and GOOGL don't
    both count); prices above $1; selection on the previous trading day's market cap; market
    orders at the next daily bar; LEAN's default US equity fees.
    """

    HOLDINGS = 20   # parameter "holdings" overrides it

    def initialize(self):
        self.set_start_date(2017, 1, 1)
        self.set_end_date(2025, 12, 31)
        self.set_cash(100_000)
        self.holdings = int(self.get_parameter("holdings", str(self.HOLDINGS)))
        self.universe_settings.resolution = Resolution.DAILY
        self.set_benchmark("SPY")
        self.last_month = -1
        self.targets = []
        self.rebalance = False
        self.add_universe(UsaUniverseData, "usa-top-market-cap", Resolution.DAILY, self.select)

    def select(self, data):
        if self.time.month == self.last_month:
            return Universe.UNCHANGED
        self.last_month = self.time.month
        best = {}       # cik -> the company's most traded security
        for d in data:
            if d["market_cap"] > 0 and d["close"] > 1:
                b = best.get(d["cik"])
                if b is None or d["dollar_volume"] > b["dollar_volume"]:
                    best[d["cik"]] = d
        rows = sorted(best.values(), key=lambda d: d["market_cap"], reverse=True)
        self.targets = [d.symbol for d in rows[:self.holdings]]
        self.rebalance = True
        return self.targets

    def on_data(self, slice):
        if not self.rebalance:
            return
        if any(s not in self.securities or self.securities[s].price == 0 for s in self.targets):
            return
        self.rebalance = False
        weight = 0.99 / len(self.targets)
        self.set_holdings([PortfolioTarget(s, weight) for s in self.targets], liquidate_existing_holdings=True)

    def on_securities_changed(self, changes):
        for removed in changes.removed_securities:
            if removed.invested:
                self.liquidate(removed.symbol)

    def on_end_of_algorithm(self):
        held = sorted(h.symbol.value for h in self.portfolio.values() if h.invested)
        self.log(f"END value={self.portfolio.total_portfolio_value:,.0f} USD, "
                 f"fees={self.portfolio.total_fees:,.0f} USD, holdings={held}")
