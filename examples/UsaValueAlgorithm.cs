using System;
using System.Collections.Generic;
using System.Linq;
using QuantConnect.Algorithm.Framework.Portfolio;
using QuantConnect.Data;
using QuantConnect.Data.UniverseSelection;

namespace QuantConnect.Algorithm.CSharp
{
    /// <summary>
    /// usa_lean example strategy (C#, the same as examples/python/usa_value/main.py): every month,
    /// among the 500 largest US companies by market cap, hold the 50 cheapest, equal weight.
    /// Cheap = the most of the parameter "metric" per dollar of market cap: earnings-yield (net
    /// income, last twelve months; the default), book-to-price (equity), cash-flow-yield (operating
    /// cash flow; not meaningful for banks) or sales-yield (revenue).
    /// Values are those of SEC filings published before the day (no look-ahead), and delisted
    /// companies are part of the universe (no survivorship bias). Needs `usa-lean sec` (0.0.61+)
    /// before the build. Companies without a value, or with a negative one, are left out; so are
    /// those above the metric's maximum, where a wrong share count is likelier than a real bargain,
    /// and those that report neither equity nor revenue: commodity and crypto trusts.
    /// One security per company (the most traded share class); prices above $1; the previous
    /// trading day's market cap; market orders at the next daily bar; LEAN's default US fees.
    /// </summary>
    public class UsaValueAlgorithm : QCAlgorithm
    {
        // metric -> (its value, the largest plausible value / market cap)
        private static readonly Dictionary<string, (Func<UsaFundamentals, decimal?> Value, double Max)> Metrics = new()
        {
            ["earnings-yield"] = (x => x.NetIncome, 0.5),
            ["book-to-price"] = (x => x.Equity, 5),
            ["cash-flow-yield"] = (x => x.OperatingCashFlow, 1),
            ["sales-yield"] = (x => x.Revenue, 20),
        };

        private int _holdings;
        private int _largest;
        private string _metric;
        private int _lastMonth = -1;
        private List<Symbol> _targets = new();
        private bool _rebalance;
        private bool _warned;

        public override void Initialize()
        {
            UsaModels.SetPeriod(this, "2017-01-01", "2025-12-31");
            SetCash(100_000);
            _holdings = GetParameter("holdings", 50);
            _largest = GetParameter("largest", 500);
            _metric = GetParameter("metric", "earnings-yield");
            if (!Metrics.ContainsKey(_metric))
                throw new ArgumentException($"metric '{_metric}': use one of {string.Join(", ", Metrics.Keys)}");
            UniverseSettings.Resolution = Resolution.Daily;
            SetBenchmark(UsaModels.Benchmark(GetParameter("benchmark", "SPY")));
            AddUniverse(Select);
        }

        private IEnumerable<Symbol> Select(IEnumerable<CoarseFundamental> coarse)
        {
            if (Time.Month == _lastMonth) return Universe.Unchanged;
            var rows = coarse.ToList();
            var data = rows.Count > 0 ? UsaModels.Fundamentals(rows[0].Time) : new Dictionary<string, UsaFundamentals>();
            if (data.Count == 0) return Universe.Unchanged;
            _lastMonth = Time.Month;
            var best = new Dictionary<string, (CoarseFundamental Row, UsaFundamentals Data)>();   // cik -> most traded security
            foreach (var c in rows)
            {
                if (!data.TryGetValue(c.Symbol.ID.ToString(), out var f) || f.MarketCap <= 0 || c.Price <= 1) continue;
                if (!best.TryGetValue(f.Cik, out var b) || c.DollarVolume > b.Row.DollarVolume)
                    best[f.Cik] = (c, f);
            }
            var (value, max) = Metrics[_metric];
            var ranked = best.Values
                .OrderByDescending(x => x.Data.MarketCap).ThenBy(x => x.Row.Symbol.ID.ToString(), StringComparer.Ordinal)
                .Take(_largest)
                // neither: gold, silver and bitcoin trusts (GLD, IBIT); their "income" is the price gain
                .Where(x => (x.Data.Equity ?? 0) != 0 || (x.Data.Revenue ?? 0) != 0)
                .Where(x => value(x.Data) != null)
                .Select(x => (x.Row.Symbol, Ratio: (double)value(x.Data).Value / (double)x.Data.MarketCap))
                .Where(x => x.Ratio > 0 && x.Ratio <= max)
                .OrderByDescending(x => x.Ratio).ThenBy(x => x.Symbol.ID.ToString(), StringComparer.Ordinal)
                .ToList();
            if (ranked.Count == 0)
            {
                if (!_warned)
                    Log($"no company has {_metric} on {rows[0].Time:yyyy-MM-dd}: run `usa-lean sec`, then `klean update data`");
                _warned = true;
                return Universe.Unchanged;
            }
            _targets = ranked.Take(_holdings).Select(x => x.Symbol).ToList();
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
