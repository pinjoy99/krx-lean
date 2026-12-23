# region imports
from AlgorithmImports import *
from usa_models import set_period, usa_benchmark, usa_fundamentals
# endregion


class UsaValueAlgorithm(QCAlgorithm):
    """usa_lean example strategy: every month, among the 500 largest US companies by market cap,
    hold the 50 cheapest, equal weight. Cheap = the most of ``metric`` per dollar of market cap:

        earnings-yield    net income, last twelve months (default)
        book-to-price     equity (book value)
        cash-flow-yield   operating cash flow, last twelve months (not meaningful for banks)
        sales-yield       revenue, last twelve months

    Values are those of SEC filings published before the day (no look-ahead), and delisted
    companies are part of the universe (no survivorship bias). Needs `usa-lean sec` (0.0.61+)
    before the build. Companies without a value, or with a negative one, are left out; so are those
    above MAX_RATIO, where a wrong share count is likelier than a real bargain, and
    those that report neither equity nor revenue: commodity and crypto trusts. Assumptions: one
    security per company (the most traded share class); prices above $1; the previous trading day's
    market cap; market orders at the next daily bar; LEAN's default US equity fees.
    """

    HOLDINGS = 50               # parameter "holdings"
    LARGEST = 500               # parameter "largest": the companies to choose from
    METRIC = "earnings-yield"   # parameter "metric"
    FIELDS = {"earnings-yield": "net_income", "book-to-price": "equity",
              "cash-flow-yield": "operating_cash_flow", "sales-yield": "revenue"}
    MAX_RATIO = {"earnings-yield": 0.5, "book-to-price": 5, "cash-flow-yield": 1, "sales-yield": 20}

    def initialize(self):
        set_period(self, "2017-01-01", "2025-12-31")     # start_date / end_date parameters override it
        self.set_cash(100_000)
        self.holdings = int(self.get_parameter("holdings", str(self.HOLDINGS)))
        self.largest = int(self.get_parameter("largest", str(self.LARGEST)))
        self.metric = self.get_parameter("metric", self.METRIC)
        if self.metric not in self.FIELDS:
            raise ValueError(f"metric {self.metric!r}: use one of {', '.join(self.FIELDS)}")
        self.universe_settings.resolution = Resolution.DAILY
        self.set_benchmark(usa_benchmark(self.get_parameter("benchmark", "SPY")))
        self.last_month = -1
        self.targets = []
        self.rebalance = False
        self.warned = False
        self.add_universe(self.select)

    def select(self, coarse):
        if self.time.month == self.last_month:
            return Universe.UNCHANGED
        coarse = list(coarse)
        data = usa_fundamentals(coarse[0].time) if coarse else {}
        if not data:
            return Universe.UNCHANGED
        self.last_month = self.time.month
        best = {}       # cik -> (the company's most traded security, its row)
        for c in coarse:
            row = data.get(str(c.symbol.id))
            if row and row["market_cap"] > 0 and c.price > 1:
                b = best.get(row["cik"])
                if b is None or c.dollar_volume > b[0].dollar_volume:
                    best[row["cik"]] = (c, row)
        large = sorted(best.values(), key=lambda x: (-x[1]["market_cap"], str(x[0].symbol.id)))[:self.largest]
        field, most = self.FIELDS[self.metric], self.MAX_RATIO[self.metric]
        ranked = []
        for c, row in large:
            if not row["equity"] and not row["revenue"]:
                continue        # gold, silver and bitcoin trusts (GLD, IBIT): their "income" is the price gain
            if row[field] is not None and 0 < row[field] / row["market_cap"] <= most:
                ranked.append((-row[field] / row["market_cap"], str(c.symbol.id), c.symbol))
        if not ranked:
            if not self.warned:
                self.log(f"no company has {field} on {coarse[0].time:%Y-%m-%d}: run `usa-lean sec`, then `klean update data`")
                self.warned = True
            return Universe.UNCHANGED
        ranked.sort(key=lambda x: x[:2])
        self.targets = [symbol for _, _, symbol in ranked[:self.holdings]]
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
