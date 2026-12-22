using System.Collections.Generic;
using System.Linq;
using QuantConnect.Algorithm.Framework.Portfolio;
using QuantConnect.Data;
using QuantConnect.Data.UniverseSelection;

namespace QuantConnect.Algorithm.CSharp
{
    /// <summary>
    /// usa_lean example strategy (C#, the same as examples/python/usa_top_market_cap/main.py):
    /// every month, hold the N largest US companies by market cap (close x SEC shares
    /// outstanding), equal weight. Delisted companies are part of the universe (no survivorship
    /// bias). Needs `usa-lean sec` before the build, else every market cap is 0.
    /// One security per company (the most traded share class); prices above $1; the previous
    /// trading day's market cap; market orders at the next daily bar; LEAN's default US fees.
    /// </summary>
    public class UsaTopMarketCapAlgorithm : QCAlgorithm
    {
        private int _holdings;
        private int _lastMonth = -1;
        private List<Symbol> _targets = new();
        private bool _rebalance;

        public override void Initialize()
        {
            UsaModels.SetPeriod(this, "2017-01-01", "2025-12-31");
            SetCash(100_000);
            _holdings = GetParameter("holdings", 20);
            UniverseSettings.Resolution = Resolution.Daily;
            SetBenchmark(UsaModels.Benchmark(GetParameter("benchmark", "SPY")));
            AddUniverse(Select);
        }

        private IEnumerable<Symbol> Select(IEnumerable<CoarseFundamental> coarse)
        {
            if (Time.Month == _lastMonth) return Universe.Unchanged;
            var rows = coarse.ToList();
            var caps = rows.Count > 0 ? UsaModels.MarketCaps(rows[0].Time) : new Dictionary<string, UsaMarketCap>();
            if (caps.Count == 0) return Universe.Unchanged;
            _lastMonth = Time.Month;
            var best = new Dictionary<string, (decimal Cap, CoarseFundamental Row)>();   // cik -> most traded security
            foreach (var c in rows)
            {
                if (!caps.TryGetValue(c.Symbol.ID.ToString(), out var cap) || cap.MarketCap <= 0 || c.Price <= 1) continue;
                if (!best.TryGetValue(cap.Cik, out var b) || c.DollarVolume > b.Row.DollarVolume)
                    best[cap.Cik] = (cap.MarketCap, c);
            }
            _targets = best.Values.OrderByDescending(x => x.Cap).Take(_holdings).Select(x => x.Row.Symbol).ToList();
            _rebalance = true;
            return _targets;
        }

        public override void OnData(Slice slice)
        {
            if (!_rebalance || _targets.Any(s => !Securities.ContainsKey(s) || Securities[s].Price == 0)) return;
            _rebalance = false;
            var weight = 0.99m / _targets.Count;
            SetHoldings(_targets.Select(s => new PortfolioTarget(s, weight)).ToList(), liquidateExistingHoldings: true);
        }

        public override void OnSecuritiesChanged(SecurityChanges changes)
        {
            foreach (var removed in changes.RemovedSecurities)
                if (removed.Invested) Liquidate(removed.Symbol);
        }

        public override void OnEndOfAlgorithm()
        {
            var held = Portfolio.Values.Where(h => h.Invested).Select(h => h.Symbol.Value).OrderBy(x => x);
            Log($"END value={Portfolio.TotalPortfolioValue:N0} USD, fees={Portfolio.TotalFees:N0} USD, holdings=[{string.Join(", ", held)}]");
        }
    }
}
