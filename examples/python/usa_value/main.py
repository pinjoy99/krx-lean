# region imports
from AlgorithmImports import *
# endregion


class UsaValueAlgorithm(QCAlgorithm):
    """Every month, among the 500 largest US companies by market cap, hold the 50 cheapest, equal
    weight. Plain QuantConnect code: the same file runs on QuantConnect's cloud and in klean
    (fundamentals there: SEC filings, `usa-lean sec`). Cheap = the highest of the parameter "metric":

        earnings-yield    net income / market cap (default)
        book-to-price     equity / market cap
        cash-flow-yield   operating cash flow / market cap (not meaningful for banks)
        sales-yield       revenue / market cap

    US companies: LEAN's country_id (parameter "country") is USA, so TSMC or Medtronic (Ireland) are not in.
    Delisted companies are part of the universe (no survivorship bias). Companies without a value, or
    with a negative one, are left out; so are those above MOST, where a wrong share count is likelier
    than a real bargain. One security per company (the most traded share class); prices above $1; the
    previous trading day's market cap; market orders at the next daily bar; LEAN's default US fees.
    """

    RATIOS = {"earnings-yield": lambda r: r.earning_yield, "book-to-price": lambda r: r.book_value_yield,
              "cash-flow-yield": lambda r: r.cf_yield, "sales-yield": lambda r: r.sales_yield}
    MOST = {"earnings-yield": 0.5, "book-to-price": 5, "cash-flow-yield": 1, "sales-yield": 20}

    def initialize(self):
        self.set_start_date(2017, 1, 1)
        self.set_end_date(2025, 12, 31)
        self.set_cash(100_000)
        self.set_benchmark("SPY")
        self.holdings = self.get_parameter("holdings", 50)
        self.largest = self.get_parameter("largest", 500)
        self.metric = self.get_parameter("metric", "earnings-yield")
        if self.metric not in self.RATIOS:
            raise ValueError(f"metric {self.metric!r}: use one of {', '.join(self.RATIOS)}")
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
                best[company] = (market_cap, volume, f)
        largest = sorted(best.values(), key=lambda x: (-x[0], str(x[2].symbol.id)))[:self.largest]
        ratio, most = self.RATIOS[self.metric], self.MOST[self.metric]
        ranked = [(ratio(f.valuation_ratios), f.symbol) for _, _, f in largest]
        ranked = [(value, symbol) for value, symbol in ranked if 0 < value <= most]     # (NaN: not known)
        if not ranked:
            return Universe.UNCHANGED
        self.last_month = self.time.month
        ranked.sort(key=lambda x: (-x[0], str(x[1].id)))
        self.targets = [symbol for _, symbol in ranked[:self.holdings]]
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
