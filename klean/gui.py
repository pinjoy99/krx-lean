"""`klean gui`: a local web page for the workspace: projects, runs, results charts, comparisons,
optimizations, LEAN reports, and starting backtests. Standard library only; the page draws its charts itself (no CDN).

Safety: listens on 127.0.0.1 only (from another computer: the SSH tunnel it prints), every request needs the random token in the URL printed at
start-up (so other web pages in the browser can't call it), and every project or run it touches
must be inside the workspace.
"""

from __future__ import annotations

import getpass
import json
import os
import socket
import zipfile
import platform
import re
import secrets
import shutil
import signal
import socketserver
import subprocess
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.request
from urllib.parse import parse_qs, urlparse

from klean import __version__, live, projects, results
from klean.backtest import backtest, results_folder
from klean.report import report
from klean.workspace import KleanError, Workspace, check

STATIC = Path(__file__).with_name("static")
# The page's own files: scripts and styles from klean/static only (no CDN), inline style
# attributes for layout, no inline scripts.
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-src 'self' http://127.0.0.1:*; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}


def static_file(path: str) -> Path | None:
    """A file under klean/static for a /static/... URL, or None (also for anything outside it)."""
    target = (STATIC / path.removeprefix("/static/")).resolve()
    if STATIC.resolve() in target.parents and target.suffix in STATIC_TYPES and target.is_file():
        return target
    return None
# LEAN's report: inline styles and data: images, plus its stylesheets, fonts and logo from CDNs; no scripts.
REPORT_CSP = ("default-src 'none'; img-src data: https://cdn.quantconnect.com; style-src 'unsafe-inline' "
              "https://fonts.googleapis.com https://cdnjs.cloudflare.com; font-src https://fonts.gstatic.com "
              "https://cdnjs.cloudflare.com")
MAX_POINTS = 1500
ORDER_TYPES = {0: "Market", 1: "Limit", 2: "StopMarket", 3: "StopLimit", 4: "MarketOnOpen", 5: "MarketOnClose",
               6: "OptionExercise", 7: "LimitIfTouched", 8: "ComboMarket", 9: "ComboLimit", 10: "ComboLegLimit",
               11: "TrailingStop"}
ORDER_STATUS = {0: "New", 1: "Submitted", 2: "PartiallyFilled", 3: "Filled", 5: "Canceled", 6: "None",
                7: "Invalid", 8: "CancelPending", 9: "UpdateSubmitted"}


# ---------------------------------------------------------------- helpers

def inside(ws: Workspace, path: Path) -> Path:
    path = path.resolve()
    if path != ws.root and ws.root not in path.parents:
        raise KleanError(f"{path} is outside the workspace")
    return path


def run_ref(ws: Workspace, ref: str) -> Path:
    return inside(ws, results.resolve_run(ws, ref))


def downsample(points: list, n: int = MAX_POINTS) -> list:
    if len(points) <= n:
        return points
    step = len(points) / n
    out = [points[int(i * step)] for i in range(n)]
    out[-1] = points[-1]
    return out


def series(chart: dict, name: str, close: bool = False) -> list[list[float]]:
    values = chart.get("series", {}).get(name, {}).get("values", [])
    return [[int(v[0]), float(v[4] if close and len(v) > 4 else v[1])] for v in values if v[1] is not None]


def full_result(run: Path) -> dict:
    summary = results.summary_file(run)
    path = run / summary.name.replace("-summary.json", ".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def manifest(run: Path) -> dict:
    p = run / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def code_dir(run: Path) -> Path:
    """The run's code snapshot: <run>/code, or the optimization's shared one (../code)."""
    return (run / manifest(run).get("code", "code/")).resolve()


def project_list(ws: Workspace) -> list[Path]:
    out = projects.list_projects(ws)
    return out


def run_row(run: Path) -> dict:
    try:
        stats = results.statistics(run)
    except KleanError:
        stats = {}
    m = manifest(run)
    error = results.run_error(run)
    running = results.is_running(run)
    if running:
        error = ""
    return {"ref": f"{run.parent.parent.name}/{run.name}", "name": run.name, "running": running,
            "ok": running or (bool(stats) and not error),
            "error": error.splitlines()[0] if error else "", "demo": bool(m.get("synthetic_demo_data")),
            "stats": {k: stats.get(k, "") for k in ("Compounding Annual Return", "Drawdown", "Sharpe Ratio",
                                                     "Total Orders", "End Equity")},
            "parameters": m.get("parameters", {}), "seconds": m.get("seconds")}


# ---------------------------------------------------------------- API

def api_workspace(ws: Workspace, _q: dict) -> dict:
    rows = []
    for p in project_list(ws):
        runs = results.runs(p)
        deps = live.deployments(p)
        last_live = live.summary(ws, deps[-1]) if deps else None
        rows.append({"name": p.name, "language": projects.language_of(p), "runs": len(runs),
                     "last": run_row(runs[-1]) if runs else None, "live_runs": len(deps),
                     "last_live": {"id": last_live["id"], "name": last_live["name"], "state": last_live["state"],
                                   "status": last_live["state"], "net_profit": last_live["net_profit"]}
                     if last_live else None})
    try:
        data = results.data_status(ws)
    except Exception as e:  # noqa: BLE001
        data = {"error": str(e)}
    return {"root": str(ws.root), "version": __version__, "lean_root": ws.lean_root, "market": ws.market,
            "python_venv": ws.python_venv, "lean_config": ws.lean_config, "projects": rows, "data": data,
            "doctor": [{"item": i, "ok": ok, "detail": d} for i, ok, d in [*check(ws), projects.models_row(ws)]],
            "templates": list(projects.MARKET_TEMPLATES[ws.market])}


def api_projects(ws: Workspace, _q: dict) -> dict:
    """What the top bar needs on every page: quick (no setup check, no run lists)."""
    return {"root": str(ws.root), "projects": [p.name for p in project_list(ws)],
            "demo": results.is_demo_data(ws), "market": ws.market}


def api_project(ws: Workspace, q: dict) -> dict:
    p = inside(ws, ws.root / q["name"][0])
    lang = projects.language_of(p)
    files = sorted(f.relative_to(p).as_posix() for f in p.rglob("*") if f.is_file()
                   and f.relative_to(p).parts[0] not in results.OUTPUT_DIRS
                   and not any(part.startswith(".") for part in f.relative_to(p).parts[:-1]))
    from klean import params
    return {"name": p.name, "language": lang, "files": files, "parameters": params.find(p, ws.market),
            "runs": [run_row(r) for r in reversed(results.runs(p))],
            "optimizations": [opt_row(o) for o in reversed(optimizations(p))]}


def api_create_project(ws: Workspace, body: dict) -> dict:
    """`klean create-project` from the Workspace dashboard."""
    name = str(body.get("name") or "").strip()
    language = str(body.get("language") or "python")
    template = str(body.get("template") or "buy-hold")
    if not name:
        raise KleanError("give the project a name")
    if "/" in name or "\\" in name:
        raise KleanError("a project name is one folder name (no / or \\): the dashboard lists the workspace's top folders")
    project = projects.create(ws, name, language, template)
    rel = project.relative_to(ws.root.resolve()).as_posix()
    return {"name": rel, "language": language, "template": template,
            "files": [projects.main_file(project).name, "research.ipynb"]}


def optimizations(project: Path) -> list[Path]:
    d = project / "optimizations"
    return sorted(o for o in d.iterdir() if (o / "optimization.json").exists()) if d.is_dir() else []


def opt_row(opt: Path) -> dict:
    o = json.loads((opt / "optimization.json").read_text(encoding="utf-8"))
    best = next((r for r in o["runs"] if r["folder"] == o.get("best")), None)
    return {"name": opt.name, "target": o["target"], "direction": o["direction"], "runs": len(o["runs"]),
            "parameters": [p["name"] for p in o["parameters"]], "seconds": o.get("seconds"),
            "best": {"parameters": best["parameters"], "target": best["stats"].get(o["target"]) or best["target_value"]}
            if best else None}


def api_live(ws: Workspace, q: dict) -> dict:
    """A project's live paper deployments, and its backtests to copy parameters from."""
    p = inside(ws, ws.root / q["project"][0])
    lang = projects.language_of(p)
    try:
        days = live.trading_days(ws)
    except KleanError:
        days = []
    from klean import kis, kiwoom
    brokers = {"kis-paper": {"configured": kis.configured() or _env_has("KIS_PAPER_APP_KEY")},
               "kiwoom-paper": {"configured": kiwoom.configured() or _env_has("KIWOOM_PAPER_APP_KEY")}}
    return {"name": p.name, "language": lang, "data_last_date": days[-1] if days else "",
            "kis": brokers["kis-paper"], "brokers": brokers,
            "deployments": [live.summary(ws, d) for d in reversed(live.deployments(p))],
            "runs": [{"ref": r["ref"], "name": r["name"], "parameters": r["parameters"]}
                     for r in (run_row(x) for x in reversed(results.runs(p))) if r["ok"]][:50]}


def _env_has(name: str) -> bool:
    path = Path("~/.config/krx-lean.env").expanduser()
    try:
        return path.is_file() and f"{name}=" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def api_live_deployment(ws: Workspace, q: dict) -> dict:
    dep = live.find(inside(ws, ws.root / q["project"][0]), q["id"][0])
    d = live.detail(ws, dep)
    if d.get("broker") in live.BROKER_INFO and d.get("status") == "running":
        from klean import schedule
        d["schedule_warning"] = schedule.kis_hint(ws)        # no pre-open run scheduled: it never trades
    return d


def api_live_console(ws: Workspace, q: dict) -> dict:
    dep = live.find(inside(ws, ws.root / q["project"][0]), q["id"][0])
    return {"lines": live.console_tail(dep, q["session"][0])}


def api_live_stop(ws: Workspace, body: dict) -> dict:
    dep = live.find(inside(ws, ws.root / str(body.get("project", ""))), str(body.get("id", "")))
    return live.stop(dep)


def api_optimization(ws: Workspace, q: dict) -> dict:
    from klean.optimize import ranked, ranking
    project = inside(ws, ws.root / q["project"][0])
    name = q["name"][0]
    opt = inside(ws, project / "optimizations" / name)
    if "/" in name or name.startswith(".") or not (opt / "optimization.json").exists():
        raise KleanError(f"no optimization {name!r} in {project.name}")
    o = json.loads((opt / "optimization.json").read_text(encoding="utf-8"))
    header, rows = ranking(o)
    by_index = sorted(o["runs"], key=lambda r: r["index"])
    refs = {r["folder"]: f"{project.name}/optimizations/{opt.name}/{r['folder']}" for r in o["runs"]}
    order = [r["folder"] for r in ranked(o)]   # table rows are in ranking order
    return {**o, "name": opt.name, "header": header, "rows": rows, "row_refs": [refs[f] for f in order],
            "refs": refs, "points": [[r["parameters"], r["target_value"], r["ok"] and r["passes"]] for r in by_index]}


def max_drawdown(drawdown: list) -> dict | None:
    """The deepest point of LEAN's drawdown series (percent, 0 or negative), from the full series
    (the chart's is thinned out): value, its time, the peak before it and the recovery after it
    (None if it never got back to the peak)."""
    if not drawdown:
        return None
    i = min(range(len(drawdown)), key=lambda k: drawdown[k][1])
    value = drawdown[i][1]
    if value >= 0:
        return {"value": 0.0, "time": None, "peak": None, "recovered": None}
    peak = next((drawdown[k][0] for k in range(i, -1, -1) if drawdown[k][1] >= 0), drawdown[0][0])
    recovered = next((drawdown[k][0] for k in range(i, len(drawdown)) if drawdown[k][1] >= 0), None)
    return {"value": value, "time": drawdown[i][0], "peak": peak, "recovered": recovered}


def api_run(ws: Workspace, q: dict) -> dict:
    run = run_ref(ws, q["ref"][0])
    full = full_result(run)
    charts = full.get("charts", {})
    equity = series(charts.get("Strategy Equity", {}), "Equity", close=True)
    bench = series(charts.get("Benchmark", {}), "Benchmark")
    try:
        bench_name = results.benchmark_name(ws, code_dir(run), manifest(run).get("parameters", {}), bench)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        bench_name = ""
    if equity and bench:                  # benchmark rescaled to the starting equity
        b0 = next((v for _, v in bench if v), 0)
        bench = [[t, v / b0 * equity[0][1]] for t, v in bench] if b0 else []
    drawdown = series(charts.get("Drawdown", {}), "Equity Drawdown")
    worst = max_drawdown(drawdown)
    orders = []
    for o in sorted(full.get("orders", {}).values(), key=lambda o: o.get("id", 0)):
        orders.append({"id": o.get("id"), "time": o.get("time"), "symbol": o.get("symbol", {}).get("value"),
                       "type": ORDER_TYPES.get(o.get("type"), o.get("type")),
                       "status": ORDER_STATUS.get(o.get("status"), o.get("status")),
                       "quantity": o.get("quantity"), "price": o.get("price"), "value": o.get("value"),
                       "tag": o.get("tag", "")})
    try:
        log = results.log_text(run).splitlines()[-200:]
    except KleanError:
        log = []
    return {"ref": run.relative_to(ws.root).as_posix(), "folder": str(run),
            "statistics": results.statistics(run), "runtime": full.get("runtimeStatistics", {}),
            "equity": downsample(equity), "benchmark": downsample(bench), "drawdown": downsample(drawdown),
            "benchmark_name": bench_name, "max_drawdown": worst,
            "orders": orders, "manifest": manifest(run), "log": log, "report": (run / "report.html").exists(),
            "error": "" if results.is_running(run) else results.run_error(run),
            "running": results.is_running(run), "demo": results.run_is_demo(run),
            "code": [p.relative_to(code_dir(run)).as_posix() for p in sorted(code_dir(run).rglob("*")) if p.is_file()]
            if code_dir(run).is_dir() else []}


def api_code_file(ws: Workspace, q: dict) -> dict:
    root = code_dir(run_ref(ws, q["ref"][0]))
    path = inside(ws, root / q["path"][0])
    if root not in path.parents or not path.is_file():
        raise KleanError("no such file in the code snapshot")
    data = path.read_bytes()
    if len(data) > 2_000_000 or b"\0" in data[:8000]:
        return {"path": q["path"][0], "text": None, "bytes": len(data)}
    return {"path": q["path"][0], "text": data.decode("utf-8", errors="replace"), "bytes": len(data)}


def api_compare(ws: Workspace, q: dict) -> dict:
    refs = q.get("ref", [])
    if len(refs) < 2:
        raise KleanError("choose at least two runs")
    runs = [run_ref(ws, r) for r in refs]
    header, rows, verdict = results.compare(runs, all_keys="all" in q)
    curves = [{"label": results.label(r), "points": downsample([list(p) for p in results.equity_curve(r)])}
              for r in runs]
    return {"header": header, "rows": rows, "verdict": verdict, "curves": curves,
            "refs": [r.relative_to(ws.root).as_posix() for r in runs]}


def api_log(ws: Workspace, q: dict) -> dict:
    run = run_ref(ws, q["ref"][0])
    return {"lines": results.log_text(run, console="console" in q).splitlines()[-int(q.get("tail", ["500"])[0]):]}


def stored_run(ws: Workspace, ref: str) -> Path:
    """A run folder that may be renamed or deleted: directly under a project's backtests/."""
    run = inside(ws, ws.root / ref)
    if not run.is_dir() or run.parent.name != "backtests" or run.parent.parent.parent != ws.root:
        raise KleanError("only runs in a project's backtests/ folder can be renamed or deleted")
    if results.is_running(run):
        raise KleanError("this run is still running")
    return run


def api_run_delete(ws: Workspace, body: dict) -> dict:
    run = stored_run(ws, str(body.get("ref", "")))
    shutil.rmtree(run)
    return {"deleted": run.name}


def api_run_rename(ws: Workspace, body: dict) -> dict:
    """Change the name part of a run folder (``<timestamp>[_<name>]``); the timestamp stays."""
    run = stored_run(ws, str(body.get("ref", "")))
    stamp = re.match(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", run.name)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", str(body.get("name", ""))).strip("-")
    if not stamp:
        raise KleanError("this run's folder doesn't start with a timestamp; rename it by hand")
    target = run.with_name(f"{stamp.group(0)}_{safe}" if safe else stamp.group(0))
    if target == run:
        return {"ref": run.relative_to(ws.root).as_posix()}
    if target.exists():
        raise KleanError(f"{target.name} already exists")
    run.rename(target)
    return {"ref": target.relative_to(ws.root).as_posix()}


class Jobs:
    """Backtests and reports started from the page, each in a thread (LEAN runs as a separate process)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.notebook: dict = {}            # the workspace's JupyterLab (Research tab)

    def start(self, ws: Workspace, body: dict) -> dict:
        project = inside(ws, ws.root / str(body.get("project", "")))
        projects.language_of(project)
        params = {str(k): str(v) for k, v in (body.get("parameters") or {}).items() if str(k)}
        extra = {str(k): str(v) for k, v in (body.get("extraConfig") or {}).items() if str(k)}
        name = str(body.get("backtestName") or "")
        out = results_folder(project, None, name)
        job = {"id": secrets.token_hex(4), "project": project.name, "folder": str(out),
               "ref": f"{project.name}/{out.name}", "status": "building", "error": "", "started": time.time()}
        with self.lock:
            self.jobs[job["id"]] = job

        def work():
            try:
                job["status"] = "running"
                backtest(ws, project, params, extra_config=extra, output=out, backtest_name=name)
                job["status"] = "done"
            except Exception as e:  # noqa: BLE001 - reported to the page
                job["status"], job["error"] = "failed", str(e)
                if out.is_dir() and not any(out.iterdir()):     # e.g. the build failed: no run to keep
                    out.rmdir()
            job["finished"] = time.time()
        threading.Thread(target=work, daemon=True).start()
        return job

    def start_report(self, ws: Workspace, body: dict) -> dict:
        run = run_ref(ws, str(body.get("ref", "")))
        results.summary_file(run)
        job = {"id": secrets.token_hex(4), "kind": "report", "ref": run.relative_to(ws.root).as_posix(),
               "folder": str(run), "console_file": "report-console.txt", "status": "running", "error": "",
               "started": time.time()}
        with self.lock:
            if any(j.get("kind") == "report" and j["ref"] == job["ref"] and j["status"] == "running"
                   for j in self.jobs.values()):
                raise KleanError("a report for this run is already being made")
            self.jobs[job["id"]] = job

        def work():
            try:
                report(ws, run, overwrite=True, log=lambda *a: None)
                job["status"] = "done"
            except Exception as e:  # noqa: BLE001 - reported to the page
                job["status"], job["error"] = "failed", str(e)
            job["finished"] = time.time()
        threading.Thread(target=work, daemon=True).start()
        return job

    def start_live(self, ws: Workspace, body: dict) -> dict:
        """POST /api/live-deploy opens a paper deployment and runs the days it can; /api/live-run
        runs an existing one up to the latest data. Both are jobs (LEAN runs once per day)."""
        project = inside(ws, ws.root / str(body.get("project", "")))
        if body.get("id"):
            dep = live.find(project, str(body["id"]))
        else:
            params = {str(k): str(v) for k, v in (body.get("parameters") or {}).items() if str(k)}
            source = str(body.get("run") or "")
            if source:
                params = {**manifest(run_ref(ws, source)).get("parameters", {}), **params}
            try:
                cash = float(str(body.get("cash") or "100000000").replace(",", ""))
            except ValueError:
                raise KleanError("cash must be a number of won") from None
            broker = str(body.get("broker") or "paper")
            if broker in live.BROKER_INFO:
                cli_env = Path("~/.config/krx-lean.env").expanduser()
                if cli_env.is_file():
                    from klean.cli import load_env_file
                    load_env_file(cli_env)
            dep = live.deploy(ws, project, str(body.get("name") or ""), params, cash=cash,
                              start=str(body.get("start") or ""), source_run=source, broker=broker)
        job = {"id": secrets.token_hex(4), "kind": "live", "project": project.name, "deployment": dep.name,
               "folder": str(dep), "console_file": "none", "status": "running", "error": "", "started": time.time(),
               "lines": []}
        with self.lock:
            if any(j.get("kind") == "live" and j["deployment"] == dep.name and j["status"] == "running"
                   for j in self.jobs.values()):
                raise KleanError("this deployment is already running")
            self.jobs[job["id"]] = job

        def work():
            try:
                runs = live.run(ws, dep, log=lambda *a: job["lines"].append(" ".join(map(str, a))))
                failed = [r for r in runs if not r["ok"]]
                if failed:
                    job["status"], job["error"] = "failed", f"{failed[0]['session']}: {failed[0].get('error', '')}"
                else:
                    job["status"] = "done"
                    job["note"] = f"{len(runs)} trading day(s) processed" if runs else "nothing new to run"
            except Exception as e:  # noqa: BLE001 - reported to the page
                job["status"], job["error"] = "failed", str(e)
            job["finished"] = time.time()
        threading.Thread(target=work, daemon=True).start()
        return {k: v for k, v in job.items() if k != "lines"}

    def start_optimize(self, ws: Workspace, body: dict) -> dict:
        from klean import optimize
        project = inside(ws, ws.root / str(body.get("project", "")))
        projects.language_of(project)
        specs = [(str(p.get("name", "")).strip(), str(p.get("min", "")), str(p.get("max", "")), str(p.get("step", "")))
                 for p in (body.get("parameters") or []) if str(p.get("name", "")).strip()]
        constraints = [str(c) for c in (body.get("constraints") or []) if str(c).strip()]
        options = dict(target=str(body.get("target") or "Sharpe Ratio"), direction=str(body.get("direction") or "max"),
                       constraints=constraints, max_concurrent=int(body.get("maxConcurrent") or 0),
                       name=str(body.get("name") or ""))
        estimate = optimize.optimize(ws, project, specs, estimate=True, **options)     # validates the input
        if estimate["backtests"] > optimize.MAX_BACKTESTS:
            raise KleanError(f"{estimate['backtests']} combinations; the limit is {optimize.MAX_BACKTESTS}")
        lines: list[str] = []
        job = {"id": secrets.token_hex(4), "kind": "optimize", "project": project.name, "folder": "", "ref": "",
               "status": "running", "error": "", "started": time.time(), "lines": lines,
               "backtests": estimate["backtests"]}
        with self.lock:
            self.jobs[job["id"]] = job

        def work():
            try:
                s = optimize.optimize(ws, project, specs, log=lambda *a: lines.append(" ".join(map(str, a))), **options)
                job["folder"], job["ref"] = s["folder"], Path(s["folder"]).name
                job["status"] = "done"
            except Exception as e:  # noqa: BLE001 - reported to the page
                job["status"], job["error"] = "failed", str(e)
            job["finished"] = time.time()
        threading.Thread(target=work, daemon=True).start()
        return {k: v for k, v in job.items() if k != "lines"}

    def research(self, ws: Workspace, body: dict | None, gui_port: int) -> dict:
        """The workspace's JupyterLab, shown in the page's Research tab: started on the first POST
        (installing JupyterLab into the Python env the first time), stopped with the GUI. GET
        (body None) only reports its state. With a project, the address of the project's own
        layout (kept in <project>/.jupyter/layout.json; the strategy file and research.ipynb side by
        side the first time), loaded into JupyterLab the first time the project opens, and how many
        of its notebooks have a kernel running."""
        from klean import research
        project = None
        if body and body.get("project"):
            project = inside(ws, ws.root / str(body["project"]))
            projects.language_of(project)
        with self.lock:
            nb = self.notebook
            alive = nb.get("proc") is not None and nb["proc"].poll() is None
            if nb.get("status") == "ready" and not alive:          # JupyterLab exited
                nb.clear()
                nb.update(status="stopped", error="JupyterLab stopped (see .klean/research/jupyter.log)")
            if body is not None and nb.get("status") not in ("installing", "starting", "ready"):
                nb.clear()
                nb.update(status="starting", error="", started=time.time())
                threading.Thread(target=self._start_notebook, args=(ws, gui_port), daemon=True).start()
            state = {k: v for k, v in nb.items() if k in ("status", "error", "started")}
        if not state:
            state = {"status": "off"}
        if state["status"] == "ready":
            base = f"http://127.0.0.1:{nb['port']}"
            state["url"] = f"{base}/lab?token={nb['token']}"
            if project is not None:
                research.ensure_notebook(ws, project)
                rel = project.relative_to(ws.root.resolve()).as_posix()
                opened = nb.setdefault("opened", {})
                if rel not in opened:
                    research.open_layout(nb["port"], nb["token"], rel, project)
                    opened[rel] = project
                state["url"] = f"{base}/lab/workspaces/{research.space_id(rel)}?token={nb['token']}"
                try:
                    state["kernels"] = len(research.project_kernels(nb["port"], nb["token"], rel))
                except OSError:
                    state["kernels"] = None
        return state

    def research_layout(self, ws: Workspace, body: dict) -> dict:
        """A project's layout and kernels: "save" (into the project), "reset" (back to the
        strategy file and research.ipynb), "shutdown" (stop the kernels of its notebooks)."""
        from klean import research
        project = inside(ws, ws.root / str(body.get("project", "")))
        projects.language_of(project)
        action = str(body.get("action", ""))
        nb = self.notebook
        if nb.get("status") != "ready":
            raise KleanError("JupyterLab isn't running")
        rel = project.relative_to(ws.root.resolve()).as_posix()
        port, token = nb["port"], nb["token"]
        if action == "save":
            return {"saved": research.save_layout(port, token, rel, project) if rel in nb.get("opened", {}) else False}
        if action == "reset":
            research.open_layout(port, token, rel, project, reset=True)
            nb.setdefault("opened", {})[rel] = project
            return {"url": f"http://127.0.0.1:{port}/lab/workspaces/{research.space_id(rel)}?token={token}"}
        if action == "shutdown":
            return {"stopped": research.shutdown_kernels(port, token, rel)}
        raise KleanError(f"unknown action {action!r} (save, reset, shutdown)")

    def save_layouts(self) -> None:
        """Every opened project's layout back into the project (every minute, and when stopping)."""
        from klean import research
        nb = self.notebook
        if nb.get("status") != "ready":
            return
        for rel, project in list(nb.get("opened", {}).items()):
            try:
                research.save_layout(nb["port"], nb["token"], rel, project)
            except (OSError, ValueError):
                pass

    def _start_notebook(self, ws: Workspace, gui_port: int) -> None:
        from klean import research
        nb = self.notebook
        try:
            if not research.packages_installed(ws):
                nb["status"] = "installing"
                research.ensure_packages(ws, log=lambda *a: None)
            nb["status"] = "starting"
            folder = research.research_dir(ws)
            folder.mkdir(parents=True, exist_ok=True)
            log = open(folder / "jupyter.log", "w")
            origins = f"http://127.0.0.1:{gui_port} http://localhost:{gui_port}"
            proc, port, token = research.start_workspace_server(ws, origins, output=log,
                                                                prefer_port=research_port(gui_port))
            nb.update(proc=proc, port=port, token=token)
            if port != research_port(gui_port):
                print(f"Research is on port {port} ({research_port(gui_port)} was taken); over SSH also forward it:"
                      f" -L {port}:127.0.0.1:{port}", flush=True)
            deadline = time.time() + 120
            while time.time() < deadline:
                if proc.poll() is not None:
                    raise KleanError(f"JupyterLab exited ({proc.returncode}); see {folder / 'jupyter.log'}")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status?token={token}", timeout=2):
                        nb["status"] = "ready"

                    def autosave():                    # each opened project's layout, every minute
                        while proc.poll() is None:
                            time.sleep(60)
                            if nb.get("proc") is proc:
                                self.save_layouts()
                    threading.Thread(target=autosave, daemon=True).start()
                    return
                except OSError:
                    time.sleep(0.5)
            raise KleanError(f"JupyterLab didn't answer in 2 minutes; see {folder / 'jupyter.log'}")
        except Exception as e:  # noqa: BLE001 - shown on the page
            nb.update(status="failed", error=str(e))

    def stop_all(self) -> None:
        proc = self.notebook.get("proc")
        if proc is not None and proc.poll() is None:
            self.save_layouts()
            proc.terminate()                  # JupyterLab shuts its kernels down first
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def status(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if job is None:
            raise KleanError("unknown job")
        if job.get("kind") in ("optimize", "live"):
            return {**{k: v for k, v in job.items() if k != "lines"}, "console": job["lines"][-40:]}
        console = Path(job["folder"]) / job.get("console_file", "console.txt")
        tail = console.read_text(encoding="utf-8", errors="replace").splitlines()[-40:] if console.exists() else []
        return {**job, "console": tail}

    def all(self) -> list[dict]:
        return sorted(({k: v for k, v in j.items() if k != "lines"} for j in self.jobs.values()),
                      key=lambda j: -j["started"])


# ---------------------------------------------------------------- server

def make_handler(ws: Workspace, token: str, jobs: Jobs):
    gets = {"/api/workspace": api_workspace, "/api/projects": api_projects, "/api/project": api_project, "/api/run": api_run,
            "/api/compare": api_compare, "/api/log": api_log, "/api/optimization": api_optimization,
            "/api/code-file": api_code_file, "/api/live": api_live, "/api/live-deployment": api_live_deployment,
            "/api/live-console": api_live_console}

    class Handler(BaseHTTPRequestHandler):
        server_version = f"klean-gui/{__version__}"

        def log_message(self, fmt, *args):   # quiet; errors are returned to the page
            pass

        def _authorized(self, q: dict) -> bool:
            given = self.headers.get("X-Klean-Token") or (q.get("token") or [""])[0]
            return secrets.compare_digest(given, token)

        def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None) -> None:
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):   # the page moved on before the answer
                pass

        def _json(self, obj, status: int = 200) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if url.path.startswith("/static/"):     # code and styles, no data: served without the token
                f = static_file(url.path)
                if f is None:
                    self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                else:
                    self._send(200, f.read_bytes(), STATIC_TYPES[f.suffix])
                return
            if not self._authorized(q):
                self._send(HTTPStatus.FORBIDDEN, b"Open the URL printed by `klean gui` (it includes the access token).",
                           "text/plain; charset=utf-8")
                return
            if url.path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8",
                           {"Content-Security-Policy": PAGE_CSP})
                return
            try:
                if url.path in gets:
                    self._json(gets[url.path](Workspace.load(ws.root), q))
                elif url.path == "/report":
                    page = run_ref(ws, q["ref"][0]) / "report.html"
                    if not page.exists():
                        raise KleanError("no report for this run yet")
                    self._send(200, page.read_bytes(), "text/html; charset=utf-8", {"Content-Security-Policy": REPORT_CSP})
                elif url.path == "/api/research":
                    self._json(jobs.research(Workspace.load(ws.root), None, self.server.server_address[1]))
                elif url.path == "/api/jobs":
                    self._json(jobs.all())
                elif url.path == "/api/job":
                    self._json(jobs.status(q["id"][0]))
                else:
                    self._json({"error": "not found"}, 404)
            except (KleanError, KeyError, ValueError) as e:
                self._json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                self._json({"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}, 500)

        def do_POST(self):  # noqa: N802
            url = urlparse(self.path)
            if not self._authorized(parse_qs(url.query)) or self.headers.get("X-Klean-Token") is None:
                self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if url.path == "/api/backtest":
                    self._json(jobs.start(Workspace.load(ws.root), body))
                elif url.path == "/api/report":
                    self._json(jobs.start_report(Workspace.load(ws.root), body))
                elif url.path == "/api/optimize":
                    self._json(jobs.start_optimize(Workspace.load(ws.root), body))
                elif url.path == "/api/research":
                    self._json(jobs.research(Workspace.load(ws.root), body, self.server.server_address[1]))
                elif url.path in ("/api/live-deploy", "/api/live-run"):
                    self._json(jobs.start_live(Workspace.load(ws.root), body))
                elif url.path == "/api/live-stop":
                    self._json(api_live_stop(Workspace.load(ws.root), body))
                elif url.path == "/api/research-layout":
                    self._json(jobs.research_layout(Workspace.load(ws.root), body))
                elif url.path == "/api/create-project":
                    self._json(api_create_project(Workspace.load(ws.root), body))
                elif url.path == "/api/run-delete":
                    self._json(api_run_delete(Workspace.load(ws.root), body))
                elif url.path == "/api/run-rename":
                    self._json(api_run_rename(Workspace.load(ws.root), body))
                else:
                    self._json({"error": "not found"}, 404)
            except (KleanError, ValueError) as e:
                self._json({"error": str(e)}, 400)

    return Handler


class LocalServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without the reverse DNS lookup of its address (`socket.getfqdn` in
    HTTPServer.server_bind), which can hang for a long time on some systems (seen on macOS)."""

    daemon_threads = True

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def open_page(url: str) -> None:
    """The default browser; under WSL the Windows one (wslview, from wslu) if it's installed."""
    if "microsoft" in platform.release().lower() and shutil.which("wslview"):
        subprocess.Popen(["wslview", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        webbrowser.open(url)


def research_port(gui_port: int) -> int:
    """JupyterLab's port: the GUI's + 1 when free, so one SSH command can forward both."""
    return gui_port + 1 if 0 < gui_port < 65535 else 0


def host_address() -> str:
    """The address another computer reaches this one at: the one this SSH session came in on, else
    the address of the network interface with the default route, else the host name."""
    conn = os.environ.get("SSH_CONNECTION", "").split()     # client_ip client_port server_ip server_port
    if len(conn) == 4:
        return conn[2]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # UDP: picks the route, sends nothing
            ip = s.getsockname()[0]
        if not ip.startswith(("127.", "0.")):
            return ip
    except OSError:                              # no network
        pass
    return socket.gethostname()


def tunnel_hint(gui_port: int, host: str) -> str:
    """The SSH command for opening the page from another computer (klean listens on 127.0.0.1 only)."""
    jp = research_port(gui_port)
    try:
        user = getpass.getuser() + "@"
    except Exception:            # no user name in the environment or the password database
        user = ""
    host = f"[{host}]" if ":" in host else host
    return ("From another computer, start an SSH tunnel and open the URL above in your browser:\n"
            f"  ssh -N -L {gui_port}:127.0.0.1:{gui_port} -L {jp}:127.0.0.1:{jp} {user}{host}")


def serve(ws: Workspace, port: int = 0, open_browser: bool = True, token: str | None = None) -> None:
    token = token or secrets.token_urlsafe(24)
    jobs = Jobs()
    server = LocalServer(("127.0.0.1", port), make_handler(ws, token, jobs))
    url = f"http://127.0.0.1:{server.server_address[1]}/?token={token}"
    host = host_address()
    print(f"klean gui for {ws.root} on {host}\n  {url}\n{tunnel_hint(server.server_address[1], host)}\n"
          "(Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: open_page(url)).start()
    def stop(*_):                 # `kill` should clean up like Ctrl+C does
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, stop)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, stop)     # the terminal was closed
    except ValueError:            # not the main thread (tests)
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        jobs.stop_all()          # notebooks started from the page
        server.server_close()
