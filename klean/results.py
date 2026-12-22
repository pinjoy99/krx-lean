"""Backtest results: finding runs, run manifests, `klean compare`, `klean logs`, `klean status data`."""

from __future__ import annotations

import csv
import hashlib
import os
import json
import shutil
import zipfile
from pathlib import Path

from klean.workspace import KleanError, Workspace

MAIN_KEYS = ("Total Orders", "Compounding Annual Return", "Drawdown", "Sharpe Ratio", "Net Profit",
             "Alpha", "Beta", "Total Fees", "End Equity")


# ---------------------------------------------------------------- runs

def runs(project: Path) -> list[Path]:
    """Results folders of a project, oldest first (folder names start with a timestamp)."""
    d = project / "backtests"
    return sorted(p for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


def resolve_run(ws: Workspace, ref: str) -> Path:
    """A results folder from: a results folder path, a project (its latest run), or
    ``PROJECT/RUN`` / ``PROJECT@RUN`` where RUN is a folder name or a unique prefix."""
    p = Path(ref).expanduser()
    for base in (p, ws.root / ref):
        if base.is_dir() and summary_file(base, required=False):
            return base.resolve()
        if base.is_dir() and (base / "backtests").is_dir():
            found = runs(base)
            if not found:
                raise KleanError(f"{base} has no backtests yet")
            return found[-1].resolve()
    project, _, name = ref.replace("@", "/").rpartition("/")
    if project and name:
        proj = ws.root / project
        matches = [r for r in runs(proj) if r.name == name or r.name.startswith(name)]
        if len(matches) == 1:
            return matches[0].resolve()
        if len(matches) > 1:
            raise KleanError(f"{ref} matches several runs: {', '.join(m.name for m in matches)}")
    raise KleanError(f"no run found for {ref!r} (give a results folder, a project, or PROJECT/RUN)")


RUNNING = "klean-running.pid"      # in a run folder while LEAN runs (the pid of the klean process)


def is_running(run: Path) -> bool:
    """True while a backtest is writing into ``run`` (its klean process is alive)."""
    marker = run / RUNNING
    try:
        pid = int(marker.read_text().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def run_error(run: Path) -> str:
    """Why a run failed ("" if it completed). LEAN writes a summary even when the algorithm throws
    (e.g. in initialize): its ``state`` then has Status "RuntimeError" and the error text."""
    manifest = run / "manifest.json"
    if manifest.exists():       # klean's own verdict, e.g. a run stopped by --timeout
        m = json.loads(manifest.read_text(encoding="utf-8"))
        if m.get("ok") is False and m.get("error"):
            return m["error"]
    summary = summary_file(run, required=False)
    if summary is None:
        return "no *-summary.json (LEAN stopped before writing results)"
    state = json.loads(summary.read_text(encoding="utf-8")).get("state") or {}
    error, status = (state.get("RuntimeError") or "").strip(), state.get("Status") or ""
    if error:
        stack = (state.get("StackTrace") or "").strip()
        return error + (f"\n{stack}" if stack and stack not in error else "")
    if status and status != "Completed":
        return f"LEAN reports status {status}"
    return ""


# Synthetic demo data (krx_lean/demo.py) is marked with this file in every folder it fills.
DEMO_MARKER = "SYNTHETIC-DEMO-DATA.txt"
DEMO_BANNER = "SYNTHETIC DEMO DATA - not real market data; results say nothing about any real market"


def is_demo_data(ws: Workspace) -> bool:
    return (ws.equity / DEMO_MARKER).exists()


def run_is_demo(run: Path) -> bool:
    p = run / "manifest.json"
    return p.exists() and bool(json.loads(p.read_text(encoding="utf-8")).get("synthetic_demo_data"))


def summary_file(run: Path, required: bool = True) -> Path | None:
    found = sorted(run.glob("*-summary.json"))
    if not found and required:
        raise KleanError(f"no *-summary.json in {run}")
    return found[0] if found else None


def statistics(run: Path) -> dict[str, str]:
    return json.loads(summary_file(run).read_text(encoding="utf-8")).get("statistics", {})


def equity_curve(run: Path) -> list[tuple[int, float]]:
    """(unix time, close) of the 'Strategy Equity' chart in <Algorithm>.json."""
    summary = summary_file(run)
    full = run / summary.name.replace("-summary.json", ".json")
    if not full.exists():
        return []
    charts = json.loads(full.read_text(encoding="utf-8")).get("charts", {})
    series = charts.get("Strategy Equity", {}).get("series", {}).get("Equity", {})
    return [(int(v[0]), float(v[4] if len(v) > 4 else v[1])) for v in series.get("values", [])]


# ---------------------------------------------------------------- compare

def compare(run_paths: list[Path], all_keys: bool = False) -> tuple[list[str], list[list[str]], dict]:
    """(header, rows, verdict) comparing the statistics of several runs."""
    stats = [statistics(r) for r in run_paths]
    keys = list(MAIN_KEYS)
    if all_keys:
        keys += sorted({k for s in stats for k in s} - set(MAIN_KEYS))
    rows = []
    differing = []
    for k in keys:
        values = [s.get(k, "") for s in stats]
        same = len(set(values)) == 1
        if not same:
            differing.append(k)
        rows.append([k, *values, "" if same else "≠"])
    curves = [equity_curve(r) for r in run_paths]
    curves_same = all(c == curves[0] for c in curves[1:]) if all(curves) else None
    header = ["statistic", *[label(r) for r in run_paths], ""]
    verdict = {"differing": differing, "equity_curves_identical": curves_same,
               "identical": not differing and curves_same is not False}
    return header, rows, verdict


def label(run: Path) -> str:
    if run.parent.parent.name == "optimizations":       # <project>/optimizations/<opt>/<run>
        return f"{run.parents[2].name}/{run.parent.name}/{run.name}"
    return f"{run.parent.parent.name}/{run.name}"


def format_table(header: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    line = lambda r: "  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip()
    return "\n".join([line(header), line(["-" * w for w in widths]), *[line(r) for r in rows]])


# ---------------------------------------------------------------- manifest

def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Folders inside a project that hold outputs, not source code.
OUTPUT_DIRS = ("backtests", "optimizations", "live", "bin", "obj", "__pycache__", "storage")


# Files bigger than this are listed in the manifest but not copied into the code snapshot.
MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024


def source_files(project: Path) -> list[Path]:
    """The project's own files: everything except outputs (backtests/, bin/, …), hidden folders
    (.git, .vscode, …) and .ipynb_checkpoints — what `lean backtest` copies into <run>/code."""
    out = []
    for p in sorted(project.rglob("*")):
        rel = p.relative_to(project)
        if p.is_file() and rel.parts[0] not in OUTPUT_DIRS and not any(
                part.startswith(".") or part in ("__pycache__", ".ipynb_checkpoints") for part in rel.parts[:-1]):
            out.append(p)
    return out


def project_files(project: Path) -> dict[str, str]:
    """sha256 of the project's source files (what the run was built from)."""
    return {p.relative_to(project).as_posix(): sha256(p) for p in source_files(project)}


def snapshot_code(project: Path, dest: Path) -> list[str]:
    """Copy the project's source files into ``dest`` (like the LEAN CLI's <run>/code/).
    Returns the files left out for being larger than MAX_SNAPSHOT_BYTES."""
    skipped = []
    for p in source_files(project):
        rel = p.relative_to(project)
        if p.stat().st_size > MAX_SNAPSHOT_BYTES:
            skipped.append(rel.as_posix())
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest / rel)
    return skipped


# ---------------------------------------------------------------- logs

def log_text(run: Path, console: bool = False) -> str:
    if console:
        path = run / "console.txt"
    else:
        found = sorted(run.glob("*-log.txt"))
        path = found[0] if found else run / "console.txt"
    if not path.exists() and (run / "klean-detached.log").exists():
        path = run / "klean-detached.log"       # a --detach run that is still building, or failed to
    if not path.exists():
        raise KleanError(f"no log in {run}")
    return path.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- data status

def data_status(ws: Workspace) -> dict:
    """What data the workspace has (its market's)."""
    if ws.market == "usa":
        return usa_data_status(ws)
    krx = ws.data / "equity" / "krx"
    out: dict = {"folder": str(krx), "securities": len(list((krx / "daily").glob("*.zip"))),
                 "synthetic_demo_data": is_demo_data(ws)}
    sec = krx / "securities.csv"
    if sec.exists():
        with open(sec, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        firsts = [r["krx_first_date"] for r in rows if r.get("krx_first_date")]
        lasts = [r["krx_last_date"] for r in rows if r.get("krx_last_date")]
        if lasts:
            last = max(lasts)
            out.update(first_date=min(firsts), last_date=last,
                       active=sum(1 for d in lasts if d == last), delisted_or_suspended=sum(1 for d in lasts if d < last))
            markets: dict[str, int] = {}
            for r in rows:
                if r.get("krx_last_date") == last:
                    markets[r.get("market", "")] = markets.get(r.get("market", ""), 0) + 1
            out["active_by_market"] = markets
    uni = sorted(p.stem for p in (krx / "universe").glob("*.zip"))
    if uni:
        out["universe_files"] = {"count": len(uni), "first": uni[0], "last": uni[-1]}
    out["factor_files"] = len(list((krx / "factor_files").glob("*.csv")))
    indices = {}
    for z in sorted((ws.data / "index" / "krx" / "daily").glob("*.zip")):
        with zipfile.ZipFile(z) as f:
            lines = f.read(f.namelist()[0]).decode().strip().splitlines()
        if lines:
            indices[z.stem] = {"first": lines[0][:8], "last": lines[-1][:8]}
    out["indices"] = indices
    mhdb = ws.data / "market-hours" / "market-hours-database.json"
    if mhdb.exists():
        entry = json.loads(mhdb.read_text(encoding="utf-8"))["entries"].get("Equity-krx-[*]")
        out["market_hours"] = {"installed": entry is not None,
                               "holidays": len(entry["holidays"]) if entry else 0}
    return out


def usa_data_status(ws: Workspace) -> dict:
    """What US data (usa_lean) the workspace has: dates and active securities from the coarse
    universe files (one a trading day), market caps from the universe files."""
    usa = ws.equity
    out: dict = {"market": "usa", "folder": str(usa), "securities": len(list((usa / "daily").glob("*.zip"))),
                 "synthetic_demo_data": is_demo_data(ws),
                 "map_files": len(list((usa / "map_files").glob("*.csv"))),
                 "factor_files": len(list((usa / "factor_files").glob("*.csv"))), "indices": {}}
    coarse = sorted(p.stem for p in (usa / "fundamental" / "coarse").glob("*.csv"))
    if coarse:
        out.update(first_date=coarse[0], last_date=coarse[-1], coarse_days=len(coarse))
        with open(usa / "fundamental" / "coarse" / f"{coarse[-1]}.csv", encoding="utf-8") as f:
            out["active"] = sum(1 for line in f if line.strip())
    uni = sorted((usa / "universe").glob("*.zip"))
    if uni:
        out["universe_files"] = {"count": len(uni), "first": uni[0].stem, "last": uni[-1].stem}
        with zipfile.ZipFile(uni[-1]) as z:
            rows = z.read(z.namelist()[0]).decode().splitlines()[1:]
        with_cap = sum(1 for r in rows if len(r.split(",")) > 5 and float(r.split(",")[5] or 0) > 0)
        out["market_caps"] = {"day": uni[-1].stem, "with_cap": with_cap, "rows": len(rows)}
    mhdb = ws.data / "market-hours" / "market-hours-database.json"
    if mhdb.exists():
        entry = json.loads(mhdb.read_text(encoding="utf-8"))["entries"].get("Equity-usa-[*]")
        out["market_hours"] = {"installed": entry is not None, "holidays": len(entry["holidays"]) if entry else 0}
    return out


def last_data_date(ws: Workspace) -> str:
    try:
        return data_status(ws).get("last_date", "")
    except Exception:  # noqa: BLE001 - the manifest shouldn't fail on odd data
        return ""


# ---------------------------------------------------------------- the benchmark a run used

INDEX_NAMES = {"kospi": "KOSPI", "kospi200": "KOSPI 200", "kosdaq": "KOSDAQ", "kosdaq150": "KOSDAQ 150",
               "konex": "KONEX"}


def _daily_closes(path: Path, scale: float = 1.0, factors: Path | None = None) -> list[tuple[str, float]]:
    """(yyyymmdd, close) from a LEAN daily zip, adjusted with a factor file as LEAN adjusts prices
    (the factor of the first row dated on or after the day)."""
    rows = []
    if factors is not None and factors.exists():
        for line in factors.read_text(encoding="utf-8").splitlines():
            c = line.strip().split(",")
            if len(c) >= 3 and c[0].isdigit():
                rows.append((c[0], float(c[1]) * float(c[2])))
        rows.sort()
    out = []
    with zipfile.ZipFile(path) as z:
        for line in z.read(z.namelist()[0]).decode().splitlines():
            c = line.split(",")
            if len(c) >= 5:
                day = c[0][:8]
                f = next((v for d, v in rows if d >= day), 1.0)
                out.append((day, float(c[4]) * scale * f))
    return out


def benchmark_name(ws: Workspace, code: Path, parameters: dict, bench: list) -> str:
    """Which benchmark a run used, found from its values (the result doesn't name it, and a strategy
    can choose it at run time): the raw benchmark series equals the daily closes of one KRX index,
    or of a stock or ETF whose code is in the run's code or parameters. "" when none matches."""
    import bisect
    import datetime as dt
    import re
    points = [(t, v) for t, v in bench if v]
    if not points:
        return ""
    sample = points[:: max(1, len(points) // 12)][:12] + points[-1:]
    candidates: list[tuple[str, Path, float, Path | None]] = []
    index_dir = ws.data / "index" / "krx" / "daily"
    for f in sorted(index_dir.glob("*.zip")) if index_dir.is_dir() else []:
        candidates.append((INDEX_NAMES.get(f.stem, f.stem.upper()), f, 1.0, None))
    text = " ".join(p.read_text(encoding="utf-8", errors="replace") for p in code.rglob("*")
                    if p.is_file() and p.suffix in (".py", ".cs") and p.name not in ("krx_models.py", "KrxModels.cs", "usa_models.py", "UsaModels.cs")
                    ) if code.is_dir() else ""
    text += " " + json.dumps(parameters or {})
    names = {}
    if ws.market == "usa":                   # tickers in quotes in the code, or parameter values
        for t in dict.fromkeys(re.findall(r"""["']([A-Za-z][A-Za-z.]{0,6})["']""", text)):
            daily = ws.equity / "daily" / f"{t.lower()}.zip"
            if daily.exists():
                candidates.append((t.upper(), daily, 1 / 10000, ws.equity / "factor_files" / f"{t.lower()}.csv"))
    securities = ws.data / "equity" / "krx" / "securities.csv"
    if securities.exists():
        with open(securities, encoding="utf-8", newline="") as f:
            names = {row["code"].upper(): row.get("name", "") for row in csv.DictReader(f)}
    for code in dict.fromkeys(m.upper() for m in re.findall(r"\b(?=\w*\d)[A-Za-z0-9]{6}\b", text)
                              if ws.market == "krx"):
        daily = ws.data / "equity" / "krx" / "daily" / f"{code.lower()}.zip"
        if daily.exists():
            label = f"{code} {names.get(code, '')}".strip()
            candidates.append((label, daily, 1 / 10000, ws.data / "equity" / "krx" / "factor_files" / f"{code.lower()}.csv"))
    for label, path, scale, factors in candidates:
        closes = _daily_closes(path, scale, factors)
        days = [d for d, _ in closes]

        def close_on(day: str):                   # the last close on or before it (krx_benchmark: the first before)
            i = bisect.bisect_right(days, day) - 1
            return closes[max(i, 0)][1] if closes else None

        ok = True
        for t, v in sample:
            day = dt.datetime.fromtimestamp(t, dt.timezone.utc)
            # sampled around midnight in Korea (the day before in UTC): a day either side
            options = {close_on((day + dt.timedelta(days=k)).strftime("%Y%m%d")) for k in (-1, 0, 1)}
            if not any(c is not None and abs(c - v) <= 1e-6 * max(abs(v), 1) for c in options):
                ok = False
                break
        if ok:
            return label
    return ""
