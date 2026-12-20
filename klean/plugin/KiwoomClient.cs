/*
 * Kiwoom Securities REST API: the calls klean's KIWOOM-PAPER brokerage needs, for 모의투자
 * (paper) accounts only: klean never connects to Kiwoom's real-trading server. Every call is a
 * POST with an "api-id" header; long lists page with the "cont-yn" / "next-key" headers.
 * Credentials come from the environment, never from files klean writes: KIWOOM_PAPER_APP_KEY,
 * KIWOOM_PAPER_SECRET_KEY, KIWOOM_PAPER_BASE_URL (tests only). The key identifies the account.
 * Tokens (24 hours) are cached in ~/.klean/kiwoom-token-*.json, shared with klean/kiwoom.py.
 * Kiwoom's web firewall refuses some clients' default User-Agent, so a browser-like one is sent.
 */
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using QuantConnect.Logging;

namespace QuantConnect.Krx
{
    public class KiwoomException : Exception
    {
        public string Code { get; }
        public KiwoomException(string code, string message) : base($"Kiwoom {code}: {message}") { Code = code; }
    }

    public class KiwoomClient : IKrxBroker
    {
        public const string PaperUrl = "https://mockapi.kiwoom.com";   // 모의투자
        public const string UserAgent = "Mozilla/5.0 (compatible; klean)";

        private readonly HttpClient _http = new() { Timeout = TimeSpan.FromSeconds(20) };
        private readonly string _appKey, _secretKey, _baseUrl;
        private readonly TimeSpan _gap = TimeSpan.FromMilliseconds(350);   // Kiwoom limits calls per second
        private DateTime _lastCall = DateTime.MinValue;
        private string _token;

        public string Name => "Kiwoom";

        public static bool Configured => !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("KIWOOM_PAPER_APP_KEY"));

        public KiwoomClient()
        {
            string Env(string name) => Environment.GetEnvironmentVariable(name)
                ?? throw new InvalidOperationException($"{name} is not set (klean reads it from ~/.config/krx-lean.env)");
            _appKey = Env("KIWOOM_PAPER_APP_KEY");
            _secretKey = Env("KIWOOM_PAPER_SECRET_KEY");
            var custom = Environment.GetEnvironmentVariable("KIWOOM_PAPER_BASE_URL");
            _baseUrl = (string.IsNullOrEmpty(custom) ? PaperUrl : custom).TrimEnd('/');
        }

        // ------------------------------------------------------------------ plumbing

        private string TokenPath()
        {
            var hash = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(_baseUrl + _appKey))).Substring(0, 12).ToLowerInvariant();
            var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".klean");
            Directory.CreateDirectory(dir);
            return Path.Combine(dir, $"kiwoom-token-paper-{hash}.json");
        }

        private HttpResponseMessage Post(string path, string json, Dictionary<string, string> headers)
        {
            using var request = new HttpRequestMessage(HttpMethod.Post, _baseUrl + path);
            request.Headers.TryAddWithoutValidation("User-Agent", UserAgent);
            request.Headers.TryAddWithoutValidation("Accept", "application/json");
            foreach (var kv in headers) request.Headers.TryAddWithoutValidation(kv.Key, kv.Value);
            request.Content = new StringContent(json, Encoding.UTF8, "application/json");
            return _http.SendAsync(request).Result;
        }

        private static JsonElement Parse(HttpResponseMessage response, string text)
        {
            try
            {
                return JsonDocument.Parse(text).RootElement.Clone();
            }
            catch (JsonException)
            {
                throw new KiwoomException(((int)response.StatusCode).ToString(CultureInfo.InvariantCulture),
                    $"HTTP {(int)response.StatusCode} (not a Kiwoom API answer: blocked by its web firewall?)");
            }
        }

        /// <summary>Kiwoom's message code: "...[8005:Token이 유효하지 않습니다]" -> "8005",
        /// "[2000](RC4010:모의투자 영업일이 아닙니다.)" -> "RC4010".</summary>
        public static string MessageCode(string message)
        {
            var m = Regex.Match(message ?? "", @"[\[(]([A-Z]{0,3}\d{3,})\s*:");
            return m.Success ? m.Groups[1].Value : "";
        }

        private string Token()
        {
            if (_token != null) return _token;
            var path = TokenPath();
            if (File.Exists(path))
            {
                using var cached = JsonDocument.Parse(File.ReadAllText(path));
                var expires = DateTime.Parse(cached.RootElement.GetProperty("expires_utc").GetString(), CultureInfo.InvariantCulture,
                    DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal);
                if (expires > DateTime.UtcNow.AddMinutes(30)) return _token = cached.RootElement.GetProperty("token").GetString();
            }
            var body = JsonSerializer.Serialize(new { grant_type = "client_credentials", appkey = _appKey, secretkey = _secretKey });
            using var response = Post("/oauth2/token", body, new());
            var root = Parse(response, response.Content.ReadAsStringAsync().Result);
            var token = S(root, "token");
            if (string.IsNullOrEmpty(token))
            {
                var msg = S(root, "return_msg");
                throw new KiwoomException(MessageCode(msg), "token: " + (msg == "" ? $"HTTP {(int)response.StatusCode}" : msg));
            }
            _token = token;
            // expires_dt: yyyyMMddHHmmss in Korean time
            var expiresUtc = DateTime.TryParseExact(S(root, "expires_dt"), "yyyyMMddHHmmss", CultureInfo.InvariantCulture,
                DateTimeStyles.None, out var kst) ? kst.AddHours(-9) : DateTime.UtcNow.AddHours(23);
            File.WriteAllText(path, JsonSerializer.Serialize(new { token = _token, expires_utc = DateTime.SpecifyKind(expiresUtc, DateTimeKind.Utc).ToString("o") }));
            if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite);
            return _token;
        }

        private (JsonElement Root, string NextKey) Call(string path, string apiId, Dictionary<string, string> body, string nextKey = "")
        {
            for (var attempt = 0; ; attempt++)
            {
                var wait = _gap - (DateTime.UtcNow - _lastCall);
                if (wait > TimeSpan.Zero) Thread.Sleep(wait);
                _lastCall = DateTime.UtcNow;
                var headers = new Dictionary<string, string>
                {
                    ["authorization"] = "Bearer " + Token(), ["api-id"] = apiId,
                    ["cont-yn"] = string.IsNullOrEmpty(nextKey) ? "N" : "Y", ["next-key"] = nextKey ?? "",
                };
                using var response = Post(path, JsonSerializer.Serialize(body), headers);
                var root = Parse(response, response.Content.ReadAsStringAsync().Result);
                var rc = root.TryGetProperty("return_code", out var r) && r.ValueKind == JsonValueKind.Number ? r.GetInt32() : 0;
                if (rc == 0 && response.IsSuccessStatusCode)
                {
                    var more = response.Headers.TryGetValues("cont-yn", out var c) && c.FirstOrDefault() == "Y";
                    var next = more && response.Headers.TryGetValues("next-key", out var n) ? n.FirstOrDefault() ?? "" : "";
                    return (root, next);
                }
                var msg = S(root, "return_msg");
                var code = MessageCode(msg);
                if (code == "1700" && attempt < 5)              // too many calls per second: wait and retry
                {
                    Thread.Sleep(1000 * (attempt + 1));
                    continue;
                }
                if ((code == "8005" || code == "8001") && attempt == 0)   // token expired or invalid: get a new one once
                {
                    _token = null;
                    File.Delete(TokenPath());
                    continue;
                }
                throw new KiwoomException(code == "" ? rc.ToString(CultureInfo.InvariantCulture) : code, msg.Trim());
            }
        }

        /// <summary>Kiwoom's numbers are text, zero-padded, prices with a +/- sign for the day's direction.</summary>
        public static decimal D(JsonElement e, string name)
        {
            if (!e.TryGetProperty(name, out var v)) return 0m;
            var text = (v.ValueKind == JsonValueKind.String ? v.GetString() : v.ToString()) ?? "";
            text = text.Trim().Replace(",", "").TrimStart('+');
            return decimal.TryParse(text, NumberStyles.Any, CultureInfo.InvariantCulture, out var d) ? d : 0m;
        }

        /// <summary>A price: without the sign that says whether it went up or down.</summary>
        public static decimal P(JsonElement e, string name) => Math.Abs(D(e, name));

        private static string S(JsonElement e, string name)
            => e.ValueKind == JsonValueKind.Object && e.TryGetProperty(name, out var v) ? (v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : v.ToString()) : "";

        /// <summary>"A005930" -> "005930".</summary>
        public static string Code(string code)
        {
            code = (code ?? "").Trim();
            return code.Length == 7 && char.IsLetter(code[0]) ? code.Substring(1) : code;
        }

        private static IEnumerable<JsonElement> Rows(JsonElement root, string name)
            => root.TryGetProperty(name, out var rows) && rows.ValueKind == JsonValueKind.Array ? rows.EnumerateArray() : Enumerable.Empty<JsonElement>();

        // ------------------------------------------------------------------ account

        public BrokerBalance Balance()
        {
            // cash available to buy: the deposit after T+2 settlement (D+2 추정예수금)
            var (deposit, _) = Call("/api/dostk/acnt", "kt00001", new() { ["qry_tp"] = "3" });
            var cash = D(deposit, "d2_entra");
            if (cash == 0) cash = D(deposit, "entr");
            var holdings = new List<BrokerHolding>();
            var next = "";
            for (var page = 0; page < 20; page++)
            {
                var (root, n) = Call("/api/dostk/acnt", "kt00018", new() { ["qry_tp"] = "1", ["dmst_stex_tp"] = "KRX" }, next);
                foreach (var h in Rows(root, "acnt_evlt_remn_indv_tot"))
                {
                    var qty = D(h, "rmnd_qty");
                    if (qty != 0) holdings.Add(new BrokerHolding(Code(S(h, "stk_cd")), qty, P(h, "pur_pric"), P(h, "cur_prc")));
                }
                next = n;
                if (string.IsNullOrEmpty(next)) break;
            }
            return new BrokerBalance(cash, cash + holdings.Sum(h => h.Quantity * h.Price), holdings);
        }

        // ------------------------------------------------------------------ orders

        /// <summary>A cash order on KRX: market (trde_tp 3) or limit (trde_tp 0). Returns Kiwoom's order number.</summary>
        public BrokerOrderResult Order(string code, decimal quantity, decimal? limitPrice)
        {
            var buy = quantity > 0;
            var (root, _) = Call("/api/dostk/ordr", buy ? "kt10000" : "kt10001", new()
            {
                ["dmst_stex_tp"] = "KRX", ["stk_cd"] = code,
                ["ord_qty"] = Math.Abs(quantity).ToString("0", CultureInfo.InvariantCulture),
                ["ord_uv"] = limitPrice.HasValue ? limitPrice.Value.ToString("0", CultureInfo.InvariantCulture) : "",
                ["trde_tp"] = limitPrice.HasValue ? "0" : "3", ["cond_uv"] = "",
            });
            return new BrokerOrderResult(S(root, "ord_no"), "", "");
        }

        public void Cancel(string orderNo, string branchNo, string code)
        {
            Call("/api/dostk/ordr", "kt10003", new()
            {
                ["dmst_stex_tp"] = "KRX", ["orig_ord_no"] = orderNo, ["stk_cd"] = code, ["cncl_qty"] = "0",   // 0: all that's left
            });
        }

        /// <summary>Orders and their fills between two dates (yyyyMMdd), one day at a time (kt00007).</summary>
        public List<BrokerExecution> Executions(string from, string to)
        {
            var list = new List<BrokerExecution>();
            var day = DateTime.ParseExact(from, "yyyyMMdd", CultureInfo.InvariantCulture);
            var last = DateTime.ParseExact(to, "yyyyMMdd", CultureInfo.InvariantCulture);
            for (; day <= last; day = day.AddDays(1))
            {
                if (day.DayOfWeek is DayOfWeek.Saturday or DayOfWeek.Sunday) continue;
                var key = day.ToString("yyyyMMdd", CultureInfo.InvariantCulture);
                var rows = new List<JsonElement>();
                var next = "";
                for (var page = 0; page < 50; page++)
                {
                    var (root, n) = Call("/api/dostk/acnt", "kt00007", new()
                    {
                        ["ord_dt"] = key, ["qry_tp"] = "1", ["stk_bond_tp"] = "1", ["sell_tp"] = "0", ["stk_cd"] = "",
                        ["fr_ord_no"] = "", ["dmst_stex_tp"] = "%",
                    }, next);
                    rows.AddRange(Rows(root, "acnt_ord_cntr_prps_dtl"));
                    next = n;
                    if (string.IsNullOrEmpty(next)) break;
                }
                // a cancel is its own row ("취소" in mdfy_cncl) pointing at the order it cancels (ori_ord)
                var canceled = rows.Where(r => S(r, "mdfy_cncl").Contains("취소")).Select(r => S(r, "ori_ord").TrimStart('0')).ToHashSet();
                foreach (var r in rows)
                {
                    var change = S(r, "mdfy_cncl");
                    if (change.Contains("취소") || change.Contains("정정")) continue;
                    var no = S(r, "ord_no");
                    list.Add(new BrokerExecution(key, no, Code(S(r, "stk_cd")), S(r, "io_tp_nm").Contains("매수"),
                        D(r, "ord_qty"), D(r, "cntr_qty"), P(r, "cntr_uv"), D(r, "ord_remnq"), canceled.Contains(no.TrimStart('0')),
                        S(r, "acpt_tp").Contains("거부") ? D(r, "ord_qty") - D(r, "cntr_qty") : 0m));
                }
            }
            return list;
        }

        // ------------------------------------------------------------------ prices

        /// <summary>A day's raw (unadjusted) prices of a stock (ka10081 daily chart), or null if it didn't trade that day.</summary>
        public DailyBar GetDailyBar(string code, DateTime day)
        {
            var key = day.ToString("yyyyMMdd", CultureInfo.InvariantCulture);
            var (root, _) = Call("/api/dostk/chart", "ka10081", new() { ["stk_cd"] = code, ["base_dt"] = key, ["upd_stkpc_tp"] = "0" });
            foreach (var r in Rows(root, "stk_dt_pole_chart_qry"))
            {
                if (S(r, "dt") != key || P(r, "cur_prc") == 0) continue;
                return new DailyBar(day, P(r, "open_pric"), P(r, "high_pric"), P(r, "low_pric"), P(r, "cur_prc"), D(r, "trde_qty"));
            }
            Log.Trace($"KiwoomClient: no {key} bar for {code}");
            return null;
        }

        public void Dispose() => _http.Dispose();
    }
}
