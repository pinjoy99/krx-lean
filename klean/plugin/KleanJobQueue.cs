using System;
using System.Globalization;
using QuantConnect.Interfaces;
using QuantConnect.Packets;
using QuantConnect.Queues;

namespace QuantConnect.Krx
{
    /// <summary>
    /// LEAN's local job queue, with the backtest period taken from the parameters start_date and
    /// end_date (yyyy-MM-dd) when a run passes them. LEAN then uses them in place of the strategy's
    /// own SetStartDate / SetEndDate, so <c>klean backtest P --parameter start_date 2020-01-01</c>
    /// needs no code in the strategy.
    /// </summary>
    public class KleanJobQueue : IJobQueueHandler
    {
        private readonly JobQueue _queue = new();

        public void Initialize(IApi api, IMessagingHandler messaging) => _queue.Initialize(api, messaging);

        public AlgorithmNodePacket NextJob(out string algorithmPath)
        {
            var job = _queue.NextJob(out algorithmPath);
            if (job is BacktestNodePacket backtest)
            {
                backtest.PeriodStart = Date(job, "start_date") ?? backtest.PeriodStart;
                backtest.PeriodFinish = Date(job, "end_date") ?? backtest.PeriodFinish;
            }
            return job;
        }

        public void AcknowledgeJob(AlgorithmNodePacket job) => _queue.AcknowledgeJob(job);

        private static DateTime? Date(AlgorithmNodePacket job, string name)
        {
            if (job.Parameters == null || !job.Parameters.TryGetValue(name, out var text) || string.IsNullOrWhiteSpace(text))
            {
                return null;
            }
            if (!DateTime.TryParseExact(text.Trim(), "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out var date))
            {
                throw new ArgumentException($"parameter {name}: '{text}' isn't a date like 2020-01-31");
            }
            return date;
        }
    }
}
