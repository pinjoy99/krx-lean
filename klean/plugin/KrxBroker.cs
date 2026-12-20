/*
 * What klean's broker-backed paper brokerages (KIS-PAPER, KIWOOM-PAPER) need from a broker's
 * 모의투자 (paper) API: the account, cash orders, their fills, and a day's prices. Each client
 * talks only to its broker's paper server; klean never trades real money.
 */
using System;
using System.Collections.Generic;

namespace QuantConnect.Krx
{
    public record BrokerHolding(string Code, decimal Quantity, decimal AveragePrice, decimal Price);
    public record BrokerBalance(decimal Cash, decimal TotalValue, List<BrokerHolding> Holdings);
    public record BrokerOrderResult(string OrderNo, string BranchNo, string Time);
    public record BrokerExecution(string Date, string OrderNo, string Code, bool Buy, decimal OrderQuantity,
        decimal FilledQuantity, decimal AveragePrice, decimal Remaining, bool Canceled, decimal Rejected);

    public interface IKrxBroker : IDisposable
    {
        /// <summary>"KIS" or "Kiwoom", for messages.</summary>
        string Name { get; }

        /// <summary>Cash after T+2 settlement, total value and holdings.</summary>
        BrokerBalance Balance();

        /// <summary>A cash order: market (no limit price) or limit; quantity + buys, - sells.</summary>
        BrokerOrderResult Order(string code, decimal quantity, decimal? limitPrice);

        void Cancel(string orderNo, string branchNo, string code);

        /// <summary>Orders and their fills between two dates (yyyyMMdd, KST).</summary>
        List<BrokerExecution> Executions(string from, string to);

        /// <summary>A day's raw (unadjusted) prices of a stock, or null if it didn't trade that day.</summary>
        DailyBar GetDailyBar(string code, DateTime day);
    }
}
