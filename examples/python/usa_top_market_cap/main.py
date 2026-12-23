# region imports
from AlgorithmImports import *
# endregion


class UsaTopMarketCapAlgorithm(QCAlgorithm):
    """Every month, hold the 20 largest US companies by market cap, equal weight. Plain QuantConnect
    code: the same file runs on QuantConnect's cloud and in klean (market caps there: close x shares
    outstanding from SEC filings, `usa-lean sec`).

    US companies: LEAN's country_id (parameter "country") is USA, so TSMC or Medtronic (Ireland) are not in.
    Delisted companies are part of the universe (no survivorship bias). One security per company (the
    most traded share class, so GOOG and GOOGL don't both count); prices above $1; the previous
    trading day's market cap; market orders at the next daily bar; LEAN's default US equity fees.
    """

    def initialize(self):
        self.set_start_date(2017, 1, 1)
        self.set_end_date(2025, 12, 31)
        self.set_cash(100_000)
        self.set_benchmark("SPY")
        self.holdings = self.get_parameter("holdings", 20)
        self.country = self.get_parameter("country", "USA")     # where companies are run from; "all": no filter
        self.universe_settings.resolution = Resolution.DAILY
        self.last_month = -1
        self.targets = []
        self.rebalance = False
        self.add_universe(self.select)

    def select(self, fundamental):
        if self.time.month == self.last_month:
            return Universe.UNCHANGED
        best = {}       # company -> (market cap, dollar volume, its most traded security)
        for f in fundamental:
            market_cap = f.market_cap
            if market_cap <= 0 or f.price <= 1:
                continue
            if self.country != "all" and f.company_reference.country_id != self.country:
                continue
            company, volume = f.company_reference.company_id, f.dollar_volume
            if company not in best or volume > best[company][1]:
                best[company] = (market_cap, volume, f.symbol)
        if not best:
            return Universe.UNCHANGED
        self.last_month = self.time.month
        largest = sorted(best.values(), key=lambda x: (-x[0], str(x[2].id)))[:self.holdings]
        self.targets = [symbol for _, _, symbol in largest]
        self.rebalance = True
        return self.targets

    def on_data(self, slice):
        if not self.rebalance:
            return
        ready = [s for s in self.targets if slice.bars.contains_key(s)]
        if not ready:
            return      # the new companies' first daily bars aren't here yet
        self.rebalance = False
        weight = 0.99 / len(ready)      # (a company that didn't trade today is left out this month)
        self.set_holdings([PortfolioTarget(s, weight) for s in ready], liquidate_existing_holdings=True)

    def on_end_of_algorithm(self):
        held = sorted(h.symbol.value for h in self.portfolio.values() if h.invested)
        self.log(f"END value={self.portfolio.total_portfolio_value:,.0f} USD, "
                 f"fees={self.portfolio.total_fees:,.0f} USD, holdings={held}")
