using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using QuantConnect.Data.Fundamental;
using QuantConnect.Data.UniverseSelection;
using QuantConnect.Interfaces;
using QuantConnect.Logging;
using QuantConnect.Securities;

namespace QuantConnect.Krx
{
    /// <summary>
    /// LEAN's own fundamentals API (<c>f.market_cap</c>, <c>f.valuation_ratios.earning_yield</c>, ...),
    /// filled from usa_lean's universe files (data/equity/usa/universe/yyyyMMdd.zip: SEC filings as
    /// known that day), so a US strategy written for QuantConnect's cloud runs here unchanged.
    /// klean sets it as LEAN's "fundamental-data-provider" in US workspaces.
    ///
    /// Price, volume and the factors come from the coarse files, by LEAN's default provider. Filled
    /// from SEC: MarketCap, SharesOutstanding, CompanyId and CIK (both the CIK), CountryId, HasFundamentalData,
    /// revenue, net income and operating cash flow (TwelveMonths), equity and total assets (every
    /// period: the latest balance sheet) and the ratios that follow from them. Everything else is
    /// what LEAN gives for a missing value: NaN, 0 or null.
    /// </summary>
    public class UsaFundamentalDataProvider : BaseFundamentalDataProvider
    {
        private sealed class Row
        {
            public string Cik, Country;
            public double MarketCap, Shares;
            public double Revenue, NetIncome, OperatingCashFlow, Equity, Assets;      // NaN: not known
        }

        private readonly CoarseFundamentalDataProvider _coarse = new();
        private readonly Dictionary<SecurityIdentifier, Row> _rows = new();
        private readonly object _lock = new();
        private SecurityExchangeHours _exchangeHours;
        private DateTime _date;         // the day asked for last
        private bool _warned;           // about files without countries
        private DateTime _fileDate;     // the day of the file in _rows

        public override void Initialize(IDataProvider dataProvider, bool liveMode)
        {
            base.Initialize(dataProvider, liveMode);
            _coarse.Initialize(dataProvider, liveMode);
        }

        public override T Get<T>(DateTime time, SecurityIdentifier securityIdentifier, FundamentalProperty name)
        {
            switch (name)
            {
                case FundamentalProperty.Price:
                case FundamentalProperty.Value:
                case FundamentalProperty.Market:
                case FundamentalProperty.Volume:
                case FundamentalProperty.DollarVolume:
                case FundamentalProperty.PriceFactor:
                case FundamentalProperty.SplitFactor:
                    return _coarse.Get<T>(time, securityIdentifier, name);
            }
            Row row;
            lock (_lock)
            {
                Load(time.Date);
                _rows.TryGetValue(securityIdentifier, out row);
            }
            if (row == null)
            {
                return GetDefault<T>();
            }
            object value = Value(row, name);
            return value is T typed ? typed : GetDefault<T>();
        }

        private static object Value(Row r, FundamentalProperty name)
        {
            switch (name)
            {
                case FundamentalProperty.HasFundamentalData:
                    return true;
                case FundamentalProperty.CompanyReference_CompanyId:
                case FundamentalProperty.CompanyReference_CIK:
                    return r.Cik;
                case FundamentalProperty.CompanyReference_CountryId:
                case FundamentalProperty.CompanyReference_BusinessCountryID:
                    return r.Country;
                case FundamentalProperty.CompanyProfile_MarketCap:
                    return (long)r.MarketCap;
                case FundamentalProperty.CompanyProfile_SharesOutstanding:
                    return (long)r.Shares;

                case FundamentalProperty.FinancialStatements_IncomeStatement_TotalRevenue_TwelveMonths:
                    return r.Revenue;
                case FundamentalProperty.FinancialStatements_IncomeStatement_NetIncome_TwelveMonths:
                    return r.NetIncome;
                case FundamentalProperty.FinancialStatements_CashFlowStatement_OperatingCashFlow_TwelveMonths:
                    return r.OperatingCashFlow;
                case FundamentalProperty.FinancialStatements_BalanceSheet_StockholdersEquity_ThreeMonths:
                case FundamentalProperty.FinancialStatements_BalanceSheet_StockholdersEquity_TwelveMonths:
                    return r.Equity;
                case FundamentalProperty.FinancialStatements_BalanceSheet_TotalAssets_ThreeMonths:
                case FundamentalProperty.FinancialStatements_BalanceSheet_TotalAssets_TwelveMonths:
                    return r.Assets;

                case FundamentalProperty.ValuationRatios_EarningYield:
                    return Ratio(r.NetIncome, r.MarketCap);
                case FundamentalProperty.ValuationRatios_BookValueYield:
                    return Ratio(r.Equity, r.MarketCap);
                case FundamentalProperty.ValuationRatios_CFYield:
                    return Ratio(r.OperatingCashFlow, r.MarketCap);
                case FundamentalProperty.ValuationRatios_SalesYield:
                    return Ratio(r.Revenue, r.MarketCap);
                case FundamentalProperty.ValuationRatios_PERatio:       // no ratio for a loss
                    return Ratio(r.MarketCap, r.NetIncome);
                case FundamentalProperty.ValuationRatios_PBRatio:
                    return Ratio(r.MarketCap, r.Equity);
                case FundamentalProperty.ValuationRatios_PCFRatio:
                    return Ratio(r.MarketCap, r.OperatingCashFlow);
                case FundamentalProperty.ValuationRatios_PSRatio:
                    return Ratio(r.MarketCap, r.Revenue);
                case FundamentalProperty.ValuationRatios_BookValuePerShare:
                    return Ratio(r.Equity, r.Shares);
                case FundamentalProperty.ValuationRatios_CFOPerShare:
                    return Ratio(r.OperatingCashFlow, r.Shares);
                case FundamentalProperty.ValuationRatios_SalesPerShare:
                    return Ratio(r.Revenue, r.Shares);
            }
            return null;
        }

        private static double Ratio(double value, double by) => by > 0 ? value / by : double.NaN;

        /// <summary>The rows known on <paramref name="date"/>: the day's file, else (a weekend or a
        /// holiday) the previous trading day's, as LEAN's default provider does.</summary>
        private void Load(DateTime date)
        {
            if (date == _date)
            {
                return;
            }
            _date = date;
            if (TryLoad(date))
            {
                return;
            }
            _exchangeHours ??= MarketHoursDatabase.FromDataFolder().GetExchangeHours(Market.USA, null, SecurityType.Equity);
            if (!TryLoad(_exchangeHours.GetPreviousTradingDay(date)))
            {
                _rows.Clear();
                _fileDate = default;
            }
        }

        private bool TryLoad(DateTime date)
        {
            if (date == _fileDate)
            {
                return true;
            }
            var path = Path.Combine(Globals.DataFolder, "equity", "usa", "universe", $"{date:yyyyMMdd}.zip");
            if (!File.Exists(path))
            {
                return false;
            }
            _rows.Clear();
            _fileDate = date;
            using var zip = ZipFile.OpenRead(path);
            using var reader = new StreamReader(zip.Entries[0].Open());
            var header = new List<string>((reader.ReadLine() ?? "").Split(','));
            int sid = header.IndexOf("sid"), cap = header.IndexOf("market_cap"),
                shares = header.IndexOf("shares"), cik = header.IndexOf("cik"), revenue = header.IndexOf("revenue"),
                income = header.IndexOf("net_income"), cash = header.IndexOf("operating_cash_flow"),
                equity = header.IndexOf("equity"), assets = header.IndexOf("assets"),
                country = header.IndexOf("country");
            if (country < 0 && !_warned)
            {
                _warned = true;
                Log.Error("UsaFundamentalDataProvider: the data has no company countries yet, so nothing passes a country_id filter: run `klean update data`");
            }
            string line;
            while ((line = reader.ReadLine()) != null)
            {
                var c = line.Split(',');
                double Number(int i) => i >= 0 && i < c.Length && c[i].Length > 0
                    ? double.Parse(c[i], NumberStyles.Float, CultureInfo.InvariantCulture) : double.NaN;
                if (cik < 0 || cik >= c.Length || c[cik].Length == 0)
                {
                    continue;                           // an ETF or a fund, or no SEC company found
                }
                var row = new Row
                {
                    Cik = c[cik], Country = country >= 0 && country < c.Length ? c[country] : "", MarketCap = Number(cap), Shares = Number(shares),
                    Revenue = Number(revenue), NetIncome = Number(income), OperatingCashFlow = Number(cash),
                    Equity = Number(equity), Assets = Number(assets),
                };
                _rows[SecurityIdentifier.Parse(c[sid])] = row;
            }
            return true;
        }
    }
}
