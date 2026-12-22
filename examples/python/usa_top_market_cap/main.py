# region imports
from AlgorithmImports import *
from usa_models import set_period, usa_benchmark, usa_market_caps
# endregion


class UsaTopMarketCapAlgorithm(QCAlgorithm):
    """usa_lean example strategy: every month, hold the N largest US companies by market cap
    (close x SEC shares outstanding), equal weight. Delisted companies are part of the universe
    (no survivorship bias). Needs `usa-lean sec` before the build, else every market cap is 0.

    Selection uses LEAN's own coarse universe (fast) and reads the day's market caps only once a
    month. Assumptions: one security per company (the most traded share class, so GOOG and GOOGL
    don't both count); prices above $1; the previous trading day's market cap; market orders at
    the next daily bar; LEAN's default US equity fees.
    """

    HOLDINGS = 20   # parameter "holdings" overrides it

    def initialize(self):
        set_period(self, "2017-01-01", "2025-12-31")     # start_date / end_date parameters override it
        self.set_cash(100_000)
        self.holdings = int(self.get_parameter("holdings", str(self.HOLDINGS)))
        self.universe_settings.resolution = Resolution.DAILY
        self.set_benchmark(usa_benchmark(self.get_parameter("benchmark", "SPY")))
        self.last_month = -1
        self.targets = []
        self.rebalance = False
        self.add_universe(self.select)

    def select(self, coarse):
        if self.time.month == self.last_month:
            return Universe.UNCHANGED
        coarse = list(coarse)
        caps = usa_market_caps(coarse[0].time) if coarse else {}
        if not caps:
            return Universe.UNCHANGED
        self.last_month = self.time.month
        best = {}       # cik -> (market cap, the company's most traded security)
        for c in coarse:
            cap = caps.get(str(c.symbol.id))
            if cap and cap[0] > 0 and c.price > 1:
                b = best.get(cap[2])
                if b is None or c.dollar_volume > b[1].dollar_volume:
                    best[cap[2]] = (cap[0], c)
        rows = sorted(best.values(), key=lambda x: x[0], reverse=True)
        self.targets = [c.symbol for _, c in rows[:self.holdings]]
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
