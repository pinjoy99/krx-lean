#!/usr/bin/env bash
# End-to-end check on the SYNTHETIC demo data: no API keys, no real market data.
# Builds LEAN and the Python 3.11 environment if they aren't there, then runs every klean
# feature and checks the results. Used by CI (.github/workflows/ci.yml) and runnable by hand:
#
#   tests/e2e-demo.sh                      # everything in a temporary folder (~15 min the first time)
#   LEAN_DIR=~/Lean PY_DIR=~/.klean/py311 tests/e2e-demo.sh     # reuse an existing setup (~5 min)
#
# Needs `klean` (pip install -e .), dotnet 10 and uv on the PATH.
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
WORK=${E2E_DIR:-$(mktemp -d)}
LEAN_DIR=${LEAN_DIR:-$WORK/Lean}
PY_DIR=${PY_DIR:-$WORK/py311}
WS=$WORK/ws-$$
step() { printf '\n=== %s\n' "$*"; }
fail() { echo "E2E FAILED: $*" >&2; exit 1; }

step "LEAN and Python 3.11"
[ -f "$LEAN_DIR/Launcher/bin/Release/QuantConnect.Lean.Launcher.dll" ] || klean install lean --dir "$LEAN_DIR" >"$WORK/lean-build.log" 2>&1 \
  || { tail -40 "$WORK/lean-build.log"; fail "LEAN build"; }
[ -x "$PY_DIR/bin/python" ] || klean install python --dir "$PY_DIR"

step "workspace with synthetic demo data"
klean init "$WS" --lean "$LEAN_DIR" --python-venv "$PY_DIR"
cd "$WS"
klean install data --demo
klean doctor || fail "doctor reports a problem"
klean status data | grep -q "SYNTHETIC DEMO DATA" || fail "data status doesn't say the data is synthetic"
klean status all | grep -q "no projects" || fail "status all"
klean data status >/dev/null || fail 'the 0.0.9 name "klean data status" no longer works'
python - <<'EOF2' || fail "the universe files' index members"
import csv, io, zipfile
with zipfile.ZipFile("data/equity/krx/universe/20200102.zip") as z:
    rows = list(csv.DictReader(io.TextIOWrapper(z.open("20200102.csv"))))
k100 = [r for r in rows if "kospi100" in r["indices"].split(";")]
k200 = [r for r in rows if "kospi200" in r["indices"].split(";")]
assert len(k100) == 10 and len(k200) == 20, (len(k100), len(k200))
print("universe files: 10 synthetic KOSPI 100 and 20 KOSPI 200 members on 2020-01-02")
EOF2

step "backtests: C# and Python must be identical"
klean create-project Cs --language csharp --template top-market-cap
klean create-project Py --template top-market-cap
klean backtest Cs
klean backtest Py
klean compare Py Cs | tee compare.txt
grep -qx "IDENTICAL" compare.txt || fail "the C# and Python results differ"
grep -q '"synthetic_demo_data": true' Cs/backtests/*/manifest.json || fail "manifest lacks the demo flag"
ls Py/backtests/*/code/main.py >/dev/null || fail "no code snapshot"

step "slippage: costs money, and stays identical in both languages"
klean backtest Cs --parameter slippage_ticks 1 --backtest-name slip
klean backtest Py --parameter slippage_ticks 1 --backtest-name slip
SLIP_CS=$(basename "$(ls -d Cs/backtests/*_slip)"); SLIP_PY=$(basename "$(ls -d Py/backtests/*_slip)")
klean compare "Py/$SLIP_PY" "Cs/$SLIP_CS" | tail -1 | grep -qx "IDENTICAL" || fail "slippage differs between C# and Python"
"$PY_DIR/bin/python" - <<'EOF' || fail "one tick of slippage didn't lower the end equity"
import glob, json
def equity(pattern):
    runs = sorted(glob.glob(pattern))
    return float(json.load(open(runs[0]))["statistics"]["End Equity"])
plain = equity("Cs/backtests/*[0-9]/*-summary.json")
slipped = equity("Cs/backtests/*_slip/*-summary.json")
assert slipped < plain, (plain, slipped)
print(f"end equity {plain:,.0f} -> {slipped:,.0f} with 1 tick of slippage")
EOF

step "models check and update"
klean status models | grep -q "current" || fail "models status"
echo "# edited" >> Py/krx_models.py
klean doctor | grep -q "note: Py differ" || fail "doctor doesn't note the edited models"
klean update models Py | grep -q "updated" || fail "models update"
[ -f Py/krx_models.py.bak ] || fail "no backup of the edited models"

step "KOSDAQ: its own taxes and tick sizes, identical in both languages"
klean backtest Cs --parameter market KOSDAQ --parameter holdings 3 --parameter slippage_ticks 1 --backtest-name kosdaq
klean backtest Py --parameter market KOSDAQ --parameter holdings 3 --parameter slippage_ticks 1 --backtest-name kosdaq
KQ_CS=$(basename "$(ls -d Cs/backtests/*_kosdaq)"); KQ_PY=$(basename "$(ls -d Py/backtests/*_kosdaq)")
klean compare "Py/$KQ_PY" "Cs/$KQ_CS" | tail -1 | grep -qx "IDENTICAL" || fail "KOSDAQ run differs between C# and Python"
grep -q '"Total Orders": "[1-9]' "Cs/backtests/$KQ_CS"/*-summary.json || fail "the KOSDAQ run placed no orders"

step "buy-hold template, both languages"
klean create-project HoldPy
klean create-project HoldCs --language csharp
klean backtest HoldPy
klean backtest HoldCs
klean compare HoldPy HoldCs | tail -1 | grep -qx "IDENTICAL" || fail "buy-hold differs between C# and Python"

step "a strategy that raises must be reported as failed"
klean create-project Broken --template empty
"$PY_DIR/bin/python" - <<'EOF'     # (not sed -i: GNU and BSD/macOS sed differ)
import pathlib
p = pathlib.Path("Broken/main.py")
p.write_text(p.read_text().replace('self.set_benchmark(krx_benchmark("kospi200"))',
                                   'raise ValueError("e2e: deliberate failure")'))
EOF
grep -q "deliberate failure" Broken/main.py || fail "couldn't break the template"
if klean backtest Broken >broken.txt 2>&1; then fail "a failing strategy exited 0"; fi
grep -q "backtest FAILED" broken.txt || fail "no 'backtest FAILED' message"
grep -q "deliberate failure" broken.txt || fail "the strategy's error isn't shown"

step "time limit"
if klean backtest Py --timeout 2 >timeout.txt 2>&1; then fail "--timeout 2 didn't stop the run"; fi
grep -q "timed out after 2 s" timeout.txt || fail "no timeout message"

step "live paper trading (klean's LEAN plugin): buy-hold, same fill as a backtest of the same days"
klean live deploy HoldPy --name e2e --start 2026-09-23 | tee live.txt
grep -q "BACKDATED" live.txt || fail "a backdated deployment isn't labeled so"
python - <<'EOF2' || fail "live paper trading"
import glob, json
book = json.load(open(glob.glob("HoldPy/live/*_e2e/ledger.json")[0]))
fills = book["fills"]
assert len(fills) == 1 and fills[0]["session"] == "2026-09-28", fills          # ordered on 09-23, filled at the next open
assert book["open_orders"] == [] and book["last_session"] == "2026-09-30", book
json.dump(fills[0], open("live-fill.json", "w"))
print("live fill", fills[0])
EOF2
klean backtest HoldPy --parameter start_date 2026-09-23 --parameter end_date 2026-09-30 --backtest-name livecheck >/dev/null
python - <<'EOF2' || fail "the live fill differs from the backtest's"
import glob, json
live_fill = json.load(open("live-fill.json"))
run = sorted(glob.glob("HoldPy/backtests/*_livecheck"))[-1]
fills = [e for e in json.load(open(glob.glob(run + "/*-order-events.json")[0])) if e["status"] == "filled"]
assert len(fills) == 1, fills
assert (fills[0]["fillQuantity"], fills[0]["fillPrice"]) == (live_fill["quantity"], live_fill["price"]), (fills[0], live_fill)
print("backtest fill", fills[0]["fillQuantity"], fills[0]["fillPrice"], "= live")
EOF2
klean live status HoldPy | grep -q "running (backdated)" || fail "live status"
klean live run HoldPy | grep -q "nothing new" || fail "a second run should find no new days"

step "live paper trading: the top-market-cap universe, identical in C# and Python"
klean live deploy Py --name uni --start 2026-09-28 --parameter holdings 5 >/dev/null
klean live deploy Cs --name uni --start 2026-09-28 --parameter holdings 5 >/dev/null
python - <<'EOF2' || fail "the universe strategy in live mode"
import glob, json
books = {lang: json.load(open(glob.glob(f"{lang}/live/*_uni/ledger.json")[0])) for lang in ("Py", "Cs")}
fills = {lang: [(f["session"], f["symbol"], f["quantity"], f["price"], f["commission"], f["tax"]) for f in b["fills"]]
         for lang, b in books.items()}
assert len({f[1] for f in fills["Py"] if f[0] == "2026-09-29"}) == 5, fills["Py"]       # 5 stocks bought at the next open
assert fills["Py"] == fills["Cs"], fills
assert books["Py"]["equity"] == books["Cs"]["equity"], (books["Py"]["equity"], books["Cs"]["equity"])
print("universe live: identical in C# and Python,", len(fills["Py"]), "fills")
EOF2
klean live stop Py "$(basename "$(ls -d Py/live/*_uni)")" | grep -q "stopped" || fail "live stop"

step "KIS-PAPER broker (simulated KIS 모의투자 server): pre-open orders, day T's prices from KIS, fills read back"
KIS_PORT=$(python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
python "$REPO/tests/fake_kis.py" --port "$KIS_PORT" --data "$WS/data" > fake-kis.log 2>&1 &
FAKE_KIS=$!
trap 'kill $FAKE_KIS 2>/dev/null || true' EXIT
for _ in $(seq 1 60); do curl -s "http://127.0.0.1:$KIS_PORT/fake/state" >/dev/null && break; sleep 0.5; done
curl -s "http://127.0.0.1:$KIS_PORT/fake/state" >/dev/null || fail "the simulated KIS server didn't start"
export KIS_PAPER_APP_KEY=e2e-key KIS_PAPER_APP_SECRET=e2e-secret KIS_PAPER_ACCOUNT=12345678-01 KIS_PAPER_BASE_URL="http://127.0.0.1:$KIS_PORT"
KLEAN_KIS_NOW=2026-10-01T20:00 klean live deploy Py --broker kis-paper --name kis --parameter holdings 5 > kis-deploy.txt
grep -q "KIS-PAPER" kis-deploy.txt || fail "KIS-PAPER deploy"
if KLEAN_KIS_NOW=2026-10-01T20:00 klean live deploy HoldPy --broker kis-paper --name kis2 > kis-second.txt 2>&1; then
  fail "a second deployment on the same KIS account must be refused"
fi
grep -q "already trades this KIS account" kis-second.txt || fail "no reason given for refusing the second KIS deployment"
KLEAN_KIS_NOW=2026-10-02T21:30 klean live run > kis-skip.txt
grep -q "pre-open auction" kis-skip.txt || fail "a KIS run outside the window should be skipped"
KLEAN_KIS_NOW=2026-10-02T08:35 klean live run >/dev/null            # trading day 10-01: prices from KIS, orders sent
curl -s -X POST -d '{"date": "2026-10-02"}' "http://127.0.0.1:$KIS_PORT/fake/open" >/dev/null
KLEAN_KIS_NOW=2026-10-06T08:35 klean live run >/dev/null            # trading day 10-02 (10-05 is a holiday): fills read
curl -s "http://127.0.0.1:$KIS_PORT/fake/state" > fake-kis-state.json
python - <<'EOF2' || fail "the KIS-PAPER broker"
import glob, json
state = json.load(open("fake-kis-state.json"))
orders = state["orders"]
assert all(o["tr_id"] == "VTTC0012U" and o["body"]["ORD_DVSN"] == "01" and o["body"]["ORD_UNPR"] == "0" for o in orders), orders
first = [o for o in orders if o["status"] == "filled"]
assert len(first) == 5 and len({o["code"] for o in first}) == 5, first      # the 5 picks, bought at the open
assert any(c["tr_id"] == "FHKST03010100" for c in state["calls"]), "no prices from KIS"
assert state["tokens"] == 1, state["tokens"]                           # one token, cached across runs
book = json.load(open(glob.glob("Py/live/*_kis/ledger.json")[0]))
assert book["broker"] == "kis-paper" and book["last_session"] == "2026-10-02", book["last_session"]
fills = {f["symbol"]: f for f in book["fills"]}
assert set(fills) == {o["code"] for o in first} and all(f["session"] == "2026-10-02" for f in fills.values()), book["fills"]
assert all(fills[o["code"]]["quantity"] == o["quantity"] and fills[o["code"]]["price"] == o["fill_price"] for o in first)
assert set(book["holdings"]) == set(fills), book["holdings"]              # the account, as KIS reports it
later = [o for o in orders if o["status"] == "waiting"]                  # day 2: small rebalancing orders only
assert all(o["quantity"] < 10 for o in later), later
print("KIS-PAPER:", len(first), "orders sent at the pre-open, filled at the open and read back;", len(later), "rebalancing")
EOF2
kill $FAKE_KIS; trap - EXIT
unset KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET KIS_PAPER_ACCOUNT KIS_PAPER_BASE_URL

step "KIWOOM-PAPER broker (simulated Kiwoom 모의투자 server): the same, through Kiwoom's REST API"
KW_PORT=$(python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
python "$REPO/tests/fake_kiwoom.py" --port "$KW_PORT" --data "$WS/data" > fake-kiwoom.log 2>&1 &
FAKE_KW=$!
trap 'kill $FAKE_KW 2>/dev/null || true' EXIT
for _ in $(seq 1 60); do curl -s "http://127.0.0.1:$KW_PORT/fake/state" >/dev/null && break; sleep 0.5; done
curl -s "http://127.0.0.1:$KW_PORT/fake/state" >/dev/null || fail "the simulated Kiwoom server didn't start"
export KIWOOM_PAPER_APP_KEY=e2e-key KIWOOM_PAPER_SECRET_KEY=e2e-secret KIWOOM_PAPER_BASE_URL="http://127.0.0.1:$KW_PORT"
klean live kiwoom-check | grep -q "KIWOOM-PAPER OK" || fail "kiwoom-check"
KLEAN_KIS_NOW=2026-10-01T20:00 klean live deploy HoldPy --broker kiwoom-paper --name kiwoom > kw-deploy.txt
grep -q "KIWOOM-PAPER" kw-deploy.txt || fail "KIWOOM-PAPER deploy"
KLEAN_KIS_NOW=2026-10-02T08:35 klean live run HoldPy >/dev/null     # trading day 10-01: prices from Kiwoom, orders sent
curl -s -X POST -d '{"date": "2026-10-02"}' "http://127.0.0.1:$KW_PORT/fake/open" >/dev/null
KLEAN_KIS_NOW=2026-10-06T08:35 klean live run HoldPy >/dev/null     # trading day 10-02: fills read back
curl -s "http://127.0.0.1:$KW_PORT/fake/state" > fake-kiwoom-state.json
python - <<'EOF2' || fail "the KIWOOM-PAPER broker"
import glob, json
state = json.load(open("fake-kiwoom-state.json"))
orders = state["orders"]
assert orders and all(o["tr_id"] == "kt10000" and o["body"]["trde_tp"] == "3" and o["body"]["ord_uv"] == ""
                      and o["body"]["dmst_stex_tp"] == "KRX" for o in orders), orders
filled = [o for o in orders if o["status"] == "filled"]
assert filled, orders                                                     # bought at the open
assert any(c["api_id"] == "ka10081" for c in state["calls"]), "no prices from Kiwoom"
assert any(c["api_id"] == "kt00007" for c in state["calls"]), "the fills weren't read from Kiwoom"
assert state["tokens"] == 1, state["tokens"]                              # one token, shared by Python and C#
book = json.load(open(glob.glob("HoldPy/live/*_kiwoom/ledger.json")[0]))
assert book["broker"] == "kiwoom-paper" and book["last_session"] == "2026-10-02", book["last_session"]
fills = {f["symbol"]: f for f in book["fills"]}
assert set(fills) == {o["code"] for o in filled} and all(f["session"] == "2026-10-02" for f in fills.values()), book["fills"]
assert all(fills[o["code"]]["quantity"] == o["quantity"] and fills[o["code"]]["price"] == o["fill_price"] for o in filled)
assert set(book["holdings"]) == set(fills), book["holdings"]              # the account, as Kiwoom reports it ("A" prefix gone)
print("KIWOOM-PAPER:", len(filled), "orders sent at the pre-open, filled at the open and read back")
EOF2
kill $FAKE_KW; trap - EXIT
unset KIWOOM_PAPER_APP_KEY KIWOOM_PAPER_SECRET_KEY KIWOOM_PAPER_BASE_URL

step "optimize"
klean optimize Cs --parameter holdings 10 20 10 --max-concurrent-backtests 2 --name e2e
grep -q '"best": "00' Cs/optimizations/*_e2e/optimization.json || fail "the optimization has no best run"

step "report"
klean report Cs
RUN=$(ls -d Cs/backtests/*/ | tail -1)
[ -s "$RUN/report.html" ] || fail "no report.html"
grep -q "SYNTHETIC DEMO DATA" "$RUN/report.html" || fail "the report doesn't say the data is synthetic"

step "research notebook"
klean research Py --execute
"$PY_DIR/bin/python" - <<'EOF' || fail "the executed notebook lacks its outputs"
import json
nb = json.load(open("Py/research.executed.ipynb"))
outputs = [o for c in nb["cells"] if c["cell_type"] == "code" for o in c["outputs"]]
errors = [o for o in outputs if o["output_type"] == "error"]
charts = [o for o in outputs if "image/png" in o.get("data", {})]
assert not errors and len(charts) == 2, (len(errors), len(charts))
EOF

step "US data (usa_lean): plain LEAN on the synthetic US demo: a rename, a split, dividends, a delisting, coarse universe"
usa-lean --root "$WORK/usa-data" demo
usa-lean --root "$WORK/usa-data" lean-install --lean-data "$WS/data"
klean create-project UsPy --template empty
cat > UsPy/main.py <<'EOF'
from AlgorithmImports import *


class UsPy(QCAlgorithm):
    """LEAN's own US equity classes only (no klean models) on usa_lean's synthetic demo data."""

    def initialize(self):
        self.set_start_date(2019, 5, 1)
        self.set_end_date(2023, 6, 30)
        self.set_cash(100000)
        self.set_benchmark("DEMOE")
        self.universe_settings.resolution = Resolution.DAILY
        self.add_universe(self.select)
        self.demo4 = self.add_equity("DEMO4", Resolution.DAILY).symbol    # DEMO3 until 2021-05-28
        self.demo2 = self.add_equity("DEMO2", Resolution.DAILY).symbol    # 4-for-1 split 2020-08-31
        self.seen = {"coarse": 0, "renames": [], "splits": [], "dividends": 0, "delisted": [], "old_demo5": None}

    def select(self, coarse):
        coarse = list(coarse)
        self.seen["coarse"] += 1
        assert all(c.symbol.value != "DEMOW" for c in coarse), "the warrant is in the coarse universe"
        return [c.symbol for c in coarse]

    def on_data(self, data):
        for sym, ev in data.symbol_changed_events.items():
            self.seen["renames"].append((ev.old_symbol, ev.new_symbol, str(self.time.date())))
        self.seen["splits"] += [(k.value, v.split_factor) for k, v in data.splits.items() if v.type == SplitType.SPLIT_OCCURRED]
        self.seen["dividends"] += len(data.dividends)
        for sym, ev in data.delistings.items():
            if ev.type == DelistingType.DELISTED:
                self.seen["delisted"].append((sym.value, str(self.time.date())))
        if self.seen["old_demo5"] is None:
            for s in self.active_securities.keys():
                if s.value == "DEMO5":
                    self.seen["old_demo5"] = s
                    self.set_holdings(s, 0.2)

    def on_end_of_algorithm(self):
        s = self.seen
        adjusted = list(self.history(self.demo2, datetime(2020, 8, 25), datetime(2020, 9, 5), Resolution.DAILY)["close"])
        raw = list(self.history(self.demo2, datetime(2020, 8, 25), datetime(2020, 9, 5), Resolution.DAILY,
                                data_normalization_mode=DataNormalizationMode.RAW)["close"])
        self.log(f"US checks: {s}; DEMO2 adjusted {adjusted}; raw {raw}")
        assert s["coarse"] > 1000, s["coarse"]
        assert s["renames"] == [("DEMO3", "DEMO4", "2021-06-01")], s["renames"]
        assert sorted(s["splits"]) == [("DEMO2", 0.25), ("DEMO6", 10)], s["splits"]   # 4:1, and 1:10 reverse
        assert s["dividends"] > 20, s["dividends"]
        assert ("DEMO5", "2019-06-29") in s["delisted"], s["delisted"]
        assert not self.portfolio[s["old_demo5"]].invested, "the delisted stock is still held"
        assert max(adjusted) / min(adjusted) < 1.2 and max(raw) / min(raw) > 3, (adjusted, raw)
        self.log("US OK")
EOF
klean backtest UsPy >us.txt 2>&1 || { tail -30 us.txt; tail -30 UsPy/backtests/*/log.txt; fail "the US demo backtest"; }
grep -q "US OK" UsPy/backtests/*/log.txt || fail "the US demo backtest didn't reach its checks"
grep -q '\$' us.txt || fail "no US dollar amounts in the US backtest"
echo "US demo: rename, split, dividends, delisting and coarse universe all seen by plain LEAN"

step "US market caps (usa_models.UsaUniverseData, older projects): SEC shares x close, split-adjusted, the old DEMO5 by name"
mkdir -p UsCap
cp "$REPO/examples/python/usa_models.py" UsCap/
cat > UsCap/main.py <<'PY'
from AlgorithmImports import *
from usa_models import UsaUniverseData


class UsCap(QCAlgorithm):
    def initialize(self):
        self.set_start_date(2019, 6, 20)
        self.set_end_date(2020, 9, 10)
        self.set_cash(100_000)
        self.universe_settings.resolution = Resolution.DAILY
        self.seen = {}
        self.picks = []
        self.add_universe(UsaUniverseData, "us-cap", Resolution.DAILY, self.select)

    def select(self, data):
        rows = [d for d in data if d["market_cap"] > 0]
        for d in rows:
            self.seen.setdefault(d.symbol.value, []).append((self.time.date(), d["market_cap"], d["shares"]))
        top = sorted(rows, key=lambda d: d["market_cap"], reverse=True)[:2]
        self.picks.append([d.symbol.value for d in top])
        return [d.symbol for d in top]

    def on_data(self, slice):
        for s in list(self.active_securities.keys()):
            if not self.portfolio[s].invested and self.securities[s].price > 0:
                self.set_holdings(s, 0.4)

    def on_end_of_algorithm(self):
        d2 = self.seen["DEMO2"]
        before = [s for t, c, s in d2 if t <= date(2020, 8, 28)][-1]
        after = [s for t, c, s in d2 if t >= date(2020, 9, 1)][0]
        assert (before, after) == (50e6, 200e6), (before, after)
        caps = [c for t, c, s in d2 if date(2020, 8, 25) <= t <= date(2020, 9, 5)]
        assert max(caps) / min(caps) < 1.3, caps
        assert "DEMO5" in self.seen and min(t for t, *_ in self.seen["DEMO5"]) < date(2019, 7, 1)
        assert "DEMOE" not in self.seen
        assert self.picks[-1] == ["DEMO2", "DEMO1"], self.picks[-1]
        held = sorted(h.symbol.value for h in self.portfolio.values() if h.invested)
        assert held == ["DEMO1", "DEMO2"], held
        self.log("US CAP OK")
PY
klean backtest UsCap >uscap.txt 2>&1 || { tail -30 uscap.txt; tail -30 UsCap/backtests/*/log.txt; fail "the US market cap backtest"; }
grep -q "US CAP OK" UsCap/backtests/*/log.txt || fail "the US market cap backtest didn't reach its checks"
echo "US market caps: split-adjusted SEC shares, selected and traded by plain LEAN"

step "klean in a US workspace (--market usa): demo data, doctor, status, US templates in Python and C#"
UWS=$WORK/usws-$$
klean init "$UWS" --market usa --lean "$LEAN_DIR" --python-venv "$PY_DIR" >/dev/null
cd "$UWS"
klean install data --demo >usdemo.txt 2>&1 || { cat usdemo.txt; fail "klean install data --demo (US)"; }
grep -q "synthetic US demo data installed" usdemo.txt || fail "no US demo summary"
klean doctor >doctor.txt || { cat doctor.txt; fail "klean doctor in a US workspace"; }
grep -q "OK  DEMOE hourly" doctor.txt || fail "no hourly benchmark data"
grep -q "DEMOE (benchmark)" doctor.txt || fail "doctor doesn't check the US benchmark"
! grep -q "KOSPI" doctor.txt || fail "doctor checks KRX data in a US workspace"
klean status data | grep -q "with a market cap" || fail "US data status"
klean create-project TopPy --template top-market-cap >/dev/null
klean create-project TopCs --template top-market-cap --language csharp >/dev/null
klean create-project ValuePy --template value >/dev/null
klean create-project ValueCs --template value --language csharp >/dev/null
klean create-project HoldCs --template buy-hold --language csharp >/dev/null
klean create-project HoldPy >/dev/null
for p in TopPy TopCs ValuePy ValueCs HoldCs HoldPy; do
  klean backtest $p --parameter holdings 3 >$p.txt 2>&1 || { tail -30 $p.txt; tail -30 $p/backtests/*/log.txt; fail "US template $p"; }
  beta=$(awk '$1 == "Beta" {print $2}' $p.txt)
  [ -n "$beta" ] && [ "$beta" != "0" ] || { cat $p.txt; fail "$p: Beta $beta (benchmark not loaded)"; }
done
for t in Value Top; do
  py_end=$(grep -ho "END value=[0-9,]*" ${t}Py/backtests/*/log.txt)
  cs_end=$(grep -ho "END value=[0-9,]*" ${t}Cs/backtests/*/log.txt)
  [ -n "$py_end" ] && [ "$py_end" = "$cs_end" ] || fail "US $t template: Python '$py_end' and C# '$cs_end' differ"
  [ "$py_end" != "END value=100,000" ] || fail "US $t template: no trades"
done
[ ! -e ValuePy/usa_models.py ] && [ ! -e ValueCs/UsaModels.cs ] || fail "a US project has a helper file"
for p in ValuePy ValueCs; do                # the period of a plain set_start_date, changed by parameters
  klean backtest $p --parameter start_date 2020-01-01 --parameter end_date 2020-12-31 >$p.period.txt 2>&1 || { tail -30 $p.period.txt; fail "$p with a period"; }
  grep -rqh "2021-01-01 00:00:00 END value" $p/backtests || fail "$p: end_date didn't end the backtest"
done
klean backtest TopPy --parameter holdings 5 --parameter country all >all.txt 2>&1 || { tail -30 all.txt; fail "TopPy with every country"; }
klean backtest TopPy --parameter holdings 5 >usa.txt 2>&1 || { tail -30 usa.txt; fail "TopPy with US companies"; }
python3 - TopPy <<'PY' || fail "the country filter: DEMO6 is an Irish company"
import glob, re, sys
runs = sorted(glob.glob(sys.argv[1] + "/backtests/*/log.txt"))[-2:]
held = [re.findall(r"holdings=(\[.*?\])", open(r).read())[-1] for r in runs]
print("country filter: all", held[0], "USA", held[1])
sys.exit(not ("DEMO6" in held[0] and "DEMO6" not in held[1]))
PY
grep -q "OK  US company countries" doctor.txt || fail "doctor doesn't check the countries"
mkdir Probe
cat > Probe/main.py <<'PY'
from AlgorithmImports import *
import csv, io, zipfile
class Probe(QCAlgorithm):
    """LEAN's fundamentals must be exactly the universe file of the trading day before, never later."""
    def initialize(self):
        self.set_start_date(2018, 12, 20); self.set_end_date(2019, 3, 1)
        self.universe_settings.resolution = Resolution.DAILY
        self.checked = self.bad = 0
        self.add_universe(self.select)
        self.add_equity("DEMO1", Resolution.DAILY)
    def rows(self, day):
        z = zipfile.ZipFile(f"{Globals.data_folder}/equity/usa/universe/{day:%Y%m%d}.zip")
        return {r["sid"]: r for r in csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode()))}
    def select(self, fundamental):
        fundamental = list(fundamental)
        day = fundamental[0].time
        if not day < self.time: self.bad += 1
        rows = self.rows(day)
        for f in fundamental:
            r = rows[str(f.symbol.id)]
            num = lambda k: float(r[k]) if r[k] else float("nan")
            cap = num("market_cap")
            v, s = f.valuation_ratios, f.financial_statements
            got = [f.market_cap, s.income_statement.total_revenue.twelve_months, s.income_statement.net_income.value,
                   s.balance_sheet.stockholders_equity.value, s.balance_sheet.total_assets.value,
                   s.cash_flow_statement.operating_cash_flow.twelve_months, v.earning_yield * (cap or 1), v.pb_ratio * num("equity"),
                   f.company_profile.shares_outstanding, float(f.price)]
            want = [cap, num("revenue"), num("net_income"), num("equity"), num("assets"), num("operating_cash_flow"),
                    num("net_income"), cap if num("equity") > 0 else float("nan"), num("shares"), num("close")]
            if r["cik"] and f.company_reference.company_id != r["cik"] or f.has_fundamental_data != bool(r["cik"]): self.bad += 1
            if r["cik"] and f.company_reference.country_id != r["country"]: self.bad += 1; self.debug(f"BAD country {f.symbol}")
            for i, (g, w) in enumerate(zip(got, want)):
                self.checked += 1
                same = (g != g and w != w) or abs(g - w) <= 1e-6 * max(1, abs(w)) or (g != g or g == 0) and not r["cik"]
                if not same: self.bad += 1; self.debug(f"BAD {day} {f.symbol} {i} {g} {w}")
        return Universe.UNCHANGED
    def on_data(self, data):
        if self.time.day == 15: self.log(f"AT {self.time} cap {self.securities['DEMO1'].fundamentals.market_cap}")
    def on_end_of_algorithm(self): self.log(f"PROBE checked={self.checked} bad={self.bad}")
PY
klean backtest Probe >probe.txt 2>&1 || { tail -30 probe.txt; fail "the fundamentals probe"; }
grep -rqh "PROBE checked=[1-9][0-9]* bad=0" Probe/backtests || { grep -rh "BAD\|PROBE" Probe/backtests | head; fail "LEAN's fundamentals differ from the universe files"; }
klean research ValuePy --execute >nb.txt 2>&1 || { tail -30 nb.txt; fail "the US research notebook"; }
echo "US fundamentals: LEAN's own objects equal the universe files, never a later day's"
klean live status >live.txt 2>&1 && fail "live trading allowed in a US workspace"
grep -q "KRX-only" live.txt || fail "no KRX-only message from klean live"
echo "US workspace: templates run in Python and C# (same result: $py_end), benchmark loaded"
cd "$WS"

step "E2E OK ($WS)"
