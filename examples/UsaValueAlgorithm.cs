using System;
using System.Collections.Generic;
using System.Linq;
using QuantConnect.Algorithm.Framework.Portfolio;
using QuantConnect.Data;
using QuantConnect.Data.Fundamental;
using QuantConnect.Data.UniverseSelection;

namespace QuantConnect.Algorithm.CSharp
{
    /// <summary>
    /// Every month, among the 500 largest US companies by market cap, hold the 50 cheapest, equal
    /// weight (C#, the same as examples/python/usa_value/main.py). Plain QuantConnect code: the same
    /// file runs on QuantConnect's cloud and in klean (fundamentals there: SEC filings, `usa-lean sec`).
    /// Cheap = the highest of the parameter "metric": earnings-yield (net income / market cap, the
    /// default), book-to-price (equity), cash-flow-yield (operating cash flow; not meaningful for
    /// banks) or sales-yield (revenue). Delisted companies are part of the universe (no survivorship
    /// bias). Companies without a value, or with a negative one, are left out; so are those above the
    /// metric's maximum, where a wrong share count is likelier than a real bargain. One security per
    /// company (the most traded share class); prices above $1; the previous trading day's market
    /// cap; market orders at the next daily bar; LEAN's default US fees.
    /// </summary>
    public class UsaValueAlgorithm : QCAlgorithm
    {
        // metric -> (the ratio, the largest plausible one)
        private static readonly Dictionary<string, (Func<ValuationRatios, double> Ratio, double Most)> Metrics = new()
        {
            ["earnings-yield"] = (r => r.EarningYield, 0.5),
            ["book-to-price"] = (r => r.BookValueYield, 5),
            ["cash-flow-yield"] = (r => r.CFYield, 1),
            ["sales-yield"] = (r => r.SalesYield, 20),
        };

        private int _holdings;
        private string _country;
        private int _largest;
        private string _metric;
        private int _lastMonth = -1;
        private List<Symbol> _targets = new();
        private bool _rebalance;

        public override void Initialize()
        {
            SetStartDate(2017, 1, 1);
            SetEndDate(2025, 12, 31);
            SetCash(100_000);
            SetBenchmark("SPY");
            _holdings = GetParameter("holdings", 50);
            _largest = GetParameter("largest", 500);
            _metric = GetParameter("metric", "earnings-yield");
            if (!Metrics.ContainsKey(_metric))
                throw new ArgumentException($"metric '{_metric}': use one of {string.Join(", ", Metrics.Keys)}");
            _country = GetParameter("country", "USA");      // where companies are run from; "all": no filter
            UniverseSettings.Resolution = Resolution.Daily;
            AddUniverse(Select);
        }

        private IEnumerable<Symbol> Select(IEnumerable<Fundamental> fundamental)
        {
            if (Time.Month == _lastMonth) return Universe.Unchanged;
            var best = new Dictionary<string, Fundamental>();     // company -> its most traded security
            foreach (var f in fundamental)
            {
                if (f.MarketCap <= 0 || f.Price <= 1) continue;
                if (_country != "all" && f.CompanyReference.CountryId != _country) continue;
                var company = f.CompanyReference.CompanyId;
                if (!best.TryGetValue(company, out var b) || f.DollarVolume > b.DollarVolume) best[company] = f;
            }
            var (ratio, most) = Metrics[_metric];
            var targets = best.Values
                .OrderByDescending(f => f.MarketCap).ThenBy(f => f.Symbol.ID.ToString(), StringComparer.Ordinal)
                .Take(_largest)
                .Select(f => (f.Symbol, Value: ratio(f.ValuationRatios)))
                .Where(x => x.Value > 0 && x.Value <= most)             // (NaN: not known)
                .OrderByDescending(x => x.Value).ThenBy(x => x.Symbol.ID.ToString(), StringComparer.Ordinal)
                .Take(_holdings).Select(x => x.Symbol).ToList();
            if (targets.Count == 0) return Universe.Unchanged;
            _lastMonth = Time.Month;
            _targets = targets;
            _rebalance = true;
            return _targets;
        }

        public override void OnData(Slice slice)
        {
            if (!_rebalance) return;
            var ready = _targets.Where(s => slice.Bars.ContainsKey(s)).ToList();
            if (ready.Count == 0) return;       // the new companies' first daily bars aren't here yet
            _rebalance = false;
            var weight = 0.99m / ready.Count;   // (a company that didn't trade today is left out this month)
            SetHoldings(ready.Select(s => new PortfolioTarget(s, weight)).ToList(), liquidateExistingHoldings: true);
        }

        public override void OnEndOfAlgorithm()
        {
            var held = Portfolio.Values.Where(h => h.Invested).Select(h => h.Symbol.Value).OrderBy(x => x);
            Log($"END value={Portfolio.TotalPortfolioValue:N0} USD, fees={Portfolio.TotalFees:N0} USD, holdings=[{string.Join(", ", held)}]");
        }
    }
}
