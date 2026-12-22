/*
 * US helpers for QuantConnect LEAN, in C# (krx-lean's usa_lean): the same as
 * examples/python/usa_models.py. Copy this file next to your algorithm (klean does, for C# projects
 * in a US workspace). It reads the data `usa-lean lean-install` puts in <workspace>/data:
 *
 *   UsaModels.Benchmark("SPY")    for SetBenchmark(...): SetBenchmark("SPY") alone subscribes hourly
 *                                 data, which usa_lean doesn't have (Alpha and Beta come out 0)
 *   UsaModels.MarketCaps(day)     {security id: (market cap, shares, cik)} of
 *                                 data/equity/usa/universe/yyyyMMdd.zip (close x SEC shares
 *                                 outstanding; 0 when none is known: ETFs, funds, before `usa-lean sec`)
 *   UsaModels.Fundamentals(day)   {security id: UsaFundamentals} of the same file: market cap,
 *                                 and from SEC filings as known that day (US dollars, null when
 *                                 not known): revenue, net income, operating cash flow (last
 *                                 twelve months), equity (book value), total assets
 *   UsaModels.SetPeriod(...)      the backtest period, unless the run passes start_date / end_date
 */

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;

namespace QuantConnect.Algorithm.CSharp
{
    /// <summary>One security's row of a US universe file.</summary>
    public record UsaMarketCap(decimal MarketCap, decimal Shares, string Cik);

    /// <summary>One security's fundamentals in a US universe file (null: not known).</summary>
    public record UsaFundamentals(decimal MarketCap, decimal Shares, string Cik, decimal? Revenue, decimal? NetIncome,
                                  decimal? OperatingCashFlow, decimal? Equity, decimal? Assets);

    public static class UsaModels
    {
        /// <summary>The backtest period ("yyyy-MM-dd"; no end: up to the latest data), unless the run
        /// passes the parameters start_date / end_date.</summary>
        public static void SetPeriod(QCAlgorithm algorithm, string start, string end = null)
        {
            var s = algorithm.GetParameter("start_date");
            var e = algorithm.GetParameter("end_date");
            algorithm.SetStartDate(ParseDate(string.IsNullOrEmpty(s) ? start : s));
            var last = string.IsNullOrEmpty(e) ? end : e;
            if (!string.IsNullOrEmpty(last)) algorithm.SetEndDate(ParseDate(last));
        }

        /// <summary>{security id string: market cap row} for a day (the coarse data's date); empty if
        /// there is no file. Keys match <c>symbol.ID.ToString()</c>.</summary>
        public static Dictionary<string, UsaMarketCap> MarketCaps(DateTime day, string dataFolder = null)
        {
            var path = Path.Combine(dataFolder ?? Globals.DataFolder, "equity", "usa", "universe", $"{day:yyyyMMdd}.zip");
            var result = new Dictionary<string, UsaMarketCap>();
            if (!File.Exists(path)) return result;
            foreach (var line in ReadZip(path))
            {
                var c = line.Split(',');
                if (c.Length < 7 || c[0] == "sid") continue;
                result[c[0]] = new UsaMarketCap(Parse(c[5]), Parse(c[6]), c.Length > 7 ? c[7] : "");
            }
            return result;
        }

        public static Dictionary<string, UsaFundamentals> Fundamentals(DateTime day, string dataFolder = null)
        {
            var path = Path.Combine(dataFolder ?? Globals.DataFolder, "equity", "usa", "universe", $"{day:yyyyMMdd}.zip");
            var result = new Dictionary<string, UsaFundamentals>();
            if (!File.Exists(path)) return result;
            int[] at = null;
            foreach (var line in ReadZip(path))
            {
                var c = line.Split(',');
                if (c[0] == "sid")
                {
                    var header = new List<string>(c);
                    at = new[] { "revenue", "net_income", "operating_cash_flow", "equity", "assets" }
                        .Select(k => header.IndexOf(k)).ToArray();
                    continue;
                }
                if (c.Length < 7 || at == null) continue;
                decimal? Get(int k) => at[k] >= 0 && at[k] < c.Length && c[at[k]] != "" ? Parse(c[at[k]]) : null;
                result[c[0]] = new UsaFundamentals(Parse(c[5]), Parse(c[6]), c.Length > 7 ? c[7] : "",
                                                   Get(0), Get(1), Get(2), Get(3), Get(4));
            }
            return result;
        }

        /// <summary>Benchmark function: the security's last daily close known at the time asked
        /// (New York time; a day's close from 16:00), adjusted for splits and dividends with its
        /// factor file, as LEAN's default adjusted prices.</summary>
        public static Func<DateTime, decimal> Benchmark(string ticker = "SPY", string dataFolder = null)
        {
            var folder = Path.Combine(dataFolder ?? Globals.DataFolder, "equity", "usa");
            var path = Path.Combine(folder, "daily", $"{ticker.ToLowerInvariant()}.zip");
            if (!File.Exists(path))
                throw new FileNotFoundException($"no daily file for {ticker}: {path} (usa-lean lean-install)", path);
            var factors = new List<(string Date, decimal Factor)>();
            var factorPath = Path.Combine(folder, "factor_files", $"{ticker.ToLowerInvariant()}.csv");
            if (File.Exists(factorPath))
                foreach (var line in File.ReadAllLines(factorPath))
                {
                    var c = line.Split(',');
                    if (c.Length >= 3) factors.Add((c[0], Parse(c[1]) * Parse(c[2])));
                }
            var dates = new List<DateTime>();
            var closes = new List<decimal>();
            foreach (var line in ReadZip(path))
            {
                var c = line.Split(',');
                if (c.Length < 5) continue;
                var day = c[0].Substring(0, 8);
                var factor = 1m;
                foreach (var f in factors)
                    if (string.CompareOrdinal(f.Date, day) >= 0) { factor = f.Factor; break; }
                dates.Add(ParseDate(day, "yyyyMMdd"));
                closes.Add(Parse(c[4]) / 10000m * factor);
            }
            return time =>
            {
                int lo = 0, hi = dates.Count - 1, found = -1;
                var afterClose = time.TimeOfDay >= new TimeSpan(16, 0, 0);
                while (lo <= hi)
                {
                    var mid = (lo + hi) / 2;
                    var known = afterClose ? dates[mid] <= time.Date : dates[mid] < time.Date;
                    if (known) { found = mid; lo = mid + 1; } else hi = mid - 1;
                }
                return closes[Math.Max(found, 0)];
            };
        }

        private static IEnumerable<string> ReadZip(string path)
        {
            using var zip = ZipFile.OpenRead(path);
            using var reader = new StreamReader(zip.Entries[0].Open());
            string line;
            while ((line = reader.ReadLine()) != null)
                if (line.Length > 0) yield return line;
        }

        private static decimal Parse(string text) =>
            string.IsNullOrEmpty(text) ? 0m : decimal.Parse(text, NumberStyles.Float, CultureInfo.InvariantCulture);

        private static DateTime ParseDate(string text, string format = "yyyy-MM-dd") =>
            DateTime.ParseExact(text, format, CultureInfo.InvariantCulture);
    }
}
