"""klean: `klean <command> [<noun>] [args]` (or `python -m klean ...`).

Setup
    klean install lean   [--dir ~/Lean]                 clone LEAN (tested commit) and build it
    klean install python [--dir ~/.klean/py311]         Python 3.11 env with pandas/numpy for LEAN
    klean init [DIR] --lean ~/Lean [--python-venv ...]  workspace: klean.json + data/ (LEAN config files)
    klean install data lean.zip | --root DATA_ROOT | --demo   KRX data (or SYNTHETIC demo data) into data/

Keeping up to date
    klean update data [--root DATA_ROOT]                download new days, rebuild, install into the workspace
    klean update members                                KOSPI 200 / 100 members since 2014 (data.krx.co.kr)
    klean update archive                                other KRX data, before its Open API ends on 2027-01-29
    klean update lean [--commit C]                      rebuild LEAN at the tested (or another) commit
    klean update models NAME... | --all                 refresh projects' copies of the KRX models (.bak kept)
    klean update klean                                  git pull the krx-lean clone
    klean update all                                    klean, then LEAN if needed, then data; checks models
    klean status data | lean | models | all             what's installed
    klean doctor                                        check the setup

Projects and runs
    klean create-project NAME [--language] [--template] project with the KRX models next to it
    klean delete-project NAME [--yes]                   delete a project and its backtests
    klean backtest NAME [--parameter K V] [--backtest-name N] [--timeout S] [--detach]
    klean optimize NAME --parameter P MIN MAX STEP [...] [--target T] [--constraint "Drawdown < 25"]
    klean report [RUN] [--report-destination F] [--pdf]  LEAN's HTML report for a run (default: latest)
    klean research NAME [--port N] [--no-browser]       JupyterLab with LEAN's QuantBook on the workspace's data
    klean logs NAME|RUN [--console] [--tail N]          a run's algorithm log (or LEAN's console output)
    klean compare RUN RUN [...] [--all]                 statistics and equity curves side by side
    klean config list | get KEY | set KEY VALUE | unset KEY

Live paper trading (LEAN live mode on daily KRX data, klean's paper broker; no real money)
    klean live deploy NAME [--from-run RUN] [--parameter K V] [--cash W]   freeze the code, trade from the next day
    klean live run [NAME [ID]]                          trade the new days (update data does this)
    klean live status [NAME]                            deployments: days, equity, profit
    klean live stop NAME ID                             stop one (its account stays)
    klean live deploy NAME --broker kis-paper           KIS-PAPER: a Korea Investment 모의투자 account
    klean live deploy NAME --broker kiwoom-paper        KIWOOM-PAPER: a Kiwoom 모의투자 account
    klean live kis-check | kiwoom-check [--order]       check the broker keys in ~/.config/krx-lean.env
    klean schedule install | status | remove           the daily jobs in your crontab: data update, broker pre-open

Other
    klean gui [--port N] [--no-browser]                 local web page: projects, runs, charts, compare
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from klean import __version__, projects, results
from klean.backtest import backtest
from klean.workspace import (LEAN_COMMIT, LEAN_CONFIG_DIRS, LEAN_OPTIONAL_FILES, LEAN_REPO, PYTHON_PACKAGES,
                             CONFIG_NAME, MARKETS, WORKSPACE_KEYS, KleanError, REPO_ROOT, Workspace, check, dotnet, find_python_dll,
                             git_commit, run, venv_python)


def checkout_and_build_lean(target: Path, commit: str) -> None:
    if not (target / ".git").exists():
        target.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q", str(target)])
        run(["git", "-C", str(target), "remote", "add", "origin", LEAN_REPO])
    run(["git", "-C", str(target), "fetch", "-q", "--depth", "1", "origin", commit])
    run(["git", "-C", str(target), "checkout", "-q", "FETCH_HEAD"])
    run([dotnet(), "build", str(target / "Launcher" / "QuantConnect.Lean.Launcher.csproj"), "-c", "Release",
         "-nologo", "-v", "q"])
    if (target / "Report" / "bin" / "Release" / "QuantConnect.Report.dll").exists():   # built by `klean report`
        run([dotnet(), "build", str(target / "Report" / "QuantConnect.Report.csproj"), "-c", "Release",
             "-nologo", "-v", "q"])


def cmd_install_lean(args) -> None:
    target = Path(args.dir).expanduser().resolve()
    checkout_and_build_lean(target, args.commit)
    print(f"LEAN {args.commit[:7]} built in {target}. Next: klean init --lean {target}")


def base_python311(given: str | None) -> str:
    """The CPython 3.11 to build the environment from: --python, else uv's (installed if needed;
    it has the shared libpython pythonnet needs), else python3.11 on the PATH."""
    if given:
        return given
    if shutil.which("uv"):
        run(["uv", "python", "install", "3.11"])
        found = subprocess.run(["uv", "python", "find", "3.11"], capture_output=True, text=True)
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
    if shutil.which("python3.11"):
        return "python3.11"
    raise KleanError("no Python 3.11: install uv (curl -LsSf https://astral.sh/uv/install.sh | sh) "
                     "and rerun, or give --python /path/to/python3.11")


def has_pip(py: Path) -> bool:
    return py.exists() and subprocess.run([str(py), "-m", "pip", "--version"], capture_output=True).returncode == 0


def make_venv(base: str, target: Path) -> None:
    """A virtual environment with pip. With uv, `uv venv --seed` (pip from PyPI): `python -m venv`
    runs ensurepip, which fails on some setups (e.g. a pip.conf with `user = true`) and hides why."""
    py = venv_python(str(target))
    if has_pip(py):
        return                                    # already there (rerun, or --package added)
    if (target / "pyvenv.cfg").exists():          # left half-made by an earlier attempt
        print(f"klean: removing the incomplete environment {target}")
        shutil.rmtree(target)
    elif target.exists() and any(target.iterdir()):
        raise KleanError(f"{target} exists and isn't a Python environment: choose another --dir")
    if shutil.which("uv"):
        run(["uv", "venv", "-q", "--seed", "--python", base, str(target)])
    else:
        run([base, "-m", "venv", str(target)])


def cmd_install_python(args) -> None:
    target = Path(args.dir).expanduser().resolve()
    make_venv(base_python311(args.python), target)
    py = str(venv_python(str(target)))
    run([py, "-m", "pip", "install", "-q", "--upgrade", "pip"])
    run([py, "-m", "pip", "install", "-q", *PYTHON_PACKAGES, *args.package])
    dll = find_python_dll(py)
    print(f"Python env: {target}\nlibpython: {dll}")
    try:
        ws = Workspace.load(Path.cwd())
        ws.python_venv, ws.python_dll = str(target), dll
        ws.save()
        print(f"saved in {ws.root / 'klean.json'}")
    except KleanError:
        print(f"Use it with: klean init --lean <LEAN> --python-venv {target}")


def cmd_init(args) -> None:
    root = Path(args.dir).expanduser().resolve()
    lean = Path(args.lean).expanduser().resolve()
    if not (lean / "Data" / "market-hours").is_dir():
        raise KleanError(f"{lean} doesn't look like a LEAN clone (no Data/market-hours)")
    root.mkdir(parents=True, exist_ok=True)
    if (root / CONFIG_NAME).exists():
        old = Workspace.load(root)
        if old.root == root and old.market != args.market and any(old.equity.glob("daily/*.zip")):
            raise KleanError(f"{root} is a {old.market_name} workspace with data; a {args.market} workspace "
                             "needs its own folder")
    ws = Workspace(root=root, lean_root=str(lean), market=args.market)
    if args.python_venv:
        ws.python_venv = str(Path(args.python_venv).expanduser().resolve())
        ws.python_dll = find_python_dll(str(venv_python(ws.python_venv)))
    ws.data.mkdir(exist_ok=True)
    if args.sample_data:
        # LEAN's sample market data (third-party vendors' prices; keep it local, don't redistribute)
        shutil.copytree(lean / "Data", ws.data, dirs_exist_ok=True)
    else:
        for name in LEAN_CONFIG_DIRS:
            shutil.copytree(lean / "Data" / name, ws.data / name, dirs_exist_ok=True)
        for rel in LEAN_OPTIONAL_FILES:
            if (lean / "Data" / rel).exists():
                (ws.data / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(lean / "Data" / rel, ws.data / rel)
    ws.save()
    print(f"workspace {root} ({ws.market_name} market): klean.json, data/ "
          f"({'LEAN Data incl. sample data' if args.sample_data else 'LEAN config files'})")
    if args.data_zip:
        install_data(ws, zip_path=Path(args.data_zip))
    elif ws.market == "usa":
        print("Next: klean install data --root ~/usa-data (built by `usa-lean all`), or --demo to try it")
    else:
        print("Next: klean install data lean.zip")


def install_data(ws: Workspace, zip_path: Path | None = None, root: Path | None = None) -> None:
    """Into the workspace's data/, holding its data lock (a live trading day in progress
    finishes first; two installs never overlap)."""
    from klean import locks
    with locks.hold(locks.data_lock(ws.root), "installing KRX data",
                    on_wait=lambda h: print(f"klean: waiting for {locks.describe(h)} to finish with the data")):
        _install_data(ws, zip_path, root)


def _install_data(ws: Workspace, zip_path: Path | None = None, root: Path | None = None) -> None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))   # krx_lean from the clone; it needn't be installed
    if ws.market == "usa":
        if zip_path:
            raise KleanError("a US workspace installs from a usa_lean data root: klean install data --root ~/usa-data")
        from usa_lean import install as usa_install
        try:
            usa_install.install(root, ws.data)
        except SystemExit as e:                  # "run `usa-lean build` first"
            raise KleanError(str(e)) from None
        ws.data_root = str(root.resolve())
        ws.save()
        return
    from krx_lean import lean_install
    if zip_path:
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            # lean-package writes data/equity/krx/...; also accept a zip without the data/ prefix
            target = ws.root if any(n.startswith("data/") for n in names) else ws.data
            base = target.resolve()
            for n in names:      # nothing outside the workspace, whatever the zip says
                dest = (base / n).resolve()
                if Path(n).is_absolute() or (dest != base and base not in dest.parents):
                    raise KleanError(f"{zip_path}: entry {n!r} would be written outside {base}; not unzipped")
            z.extractall(target)
        print(f"unzipped {len(names)} files from {zip_path} into {ws.data}")
        lean_install.install(ws.root, ws.data, config_only=True)
    else:
        lean_install.install(root, ws.data)
        ws.data_root = str(root.resolve())       # `klean update data` uses it
        ws.save()


def cmd_data_install(args) -> None:
    ws = Workspace.load(Path.cwd())
    if sum(map(bool, (args.zip, args.root, args.demo))) != 1:
        raise KleanError("give one of: a lean.zip, --root <krx-lean data root>, or --demo (synthetic data)")
    if args.demo:
        install_usa_demo(ws) if ws.market == "usa" else install_demo(ws)
        return
    if results.is_demo_data(ws):
        raise KleanError(f"{ws.root} holds SYNTHETIC demo data; install real data into a new workspace "
                         "(klean init ~/krx-workspace ...) so the two never mix")
    install_data(ws, zip_path=Path(args.zip) if args.zip else None,
                 root=Path(args.root).expanduser() if args.root else None)


def install_demo(ws: Workspace) -> None:
    """Generate the synthetic demo data (krx_lean/demo.py), build it and install it."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import tempfile
    from krx_lean import build, demo, lean_install
    krx = ws.data / "equity" / "krx"
    if any((krx / "daily").glob("*.zip")) and not results.is_demo_data(ws):
        raise KleanError(f"{ws.root} already has real KRX data; put the synthetic demo data in its own "
                         "workspace (klean init ~/krx-demo ...)")
    holidays = set()
    mhdb = ws.data / "market-hours" / "market-hours-database.json"
    if mhdb.exists():   # LEAN's KRX holidays, so the demo calendar matches LEAN's
        entry = json.loads(mhdb.read_text(encoding="utf-8"))["entries"].get("Index-krx-[*]", {})
        for d in entry.get("holidays", []):
            m, day, y = d.split("/")
            holidays.add(f"{int(y):04d}{int(m):02d}{int(day):02d}")
    print(f"*** {results.DEMO_BANNER} ***")
    with tempfile.TemporaryDirectory(prefix="klean-demo-") as tmp:
        info = demo.generate(Path(tmp), holidays)
        build.build(Path(tmp))
        from klean import locks
        with locks.hold(locks.data_lock(ws.root), "installing demo data"):
            lean_install.install(Path(tmp), ws.data)
    print(f"synthetic demo data installed: {info['securities']} made-up securities (codes D…/E…), "
          f"{info['first']} → {info['last']}, KOSPI and KOSPI 200 indices.\n"
          "Every folder is marked SYNTHETIC-DEMO-DATA.txt; runs, reports and the GUI say so.")


def install_usa_demo(ws: Workspace) -> None:
    """usa_lean's synthetic demo (usa_lean/demo.py), built and installed."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import tempfile
    from usa_lean import build as usa_build, demo as usa_demo, install as usa_install
    if any((ws.equity / "daily").glob("*.zip")) and not results.is_demo_data(ws):
        raise KleanError(f"{ws.root} already has real US data; put the synthetic demo data in its own "
                         "workspace (klean init ~/usa-demo --market usa ...)")
    print(f"*** {results.DEMO_BANNER} ***")
    with tempfile.TemporaryDirectory(prefix="klean-usa-demo-") as tmp:
        info = usa_demo.generate(Path(tmp))
        usa_build.build(Path(tmp))
        from klean import locks
        with locks.hold(locks.data_lock(ws.root), "installing demo data"):
            usa_install.install(Path(tmp), ws.data)
    st = results.data_status(ws)
    print(f"synthetic US demo data installed: {st['securities']} made-up securities (DEMO1…, the ETF DEMOE), "
          f"{st.get('first_date', '?')} → {st.get('last_date', '?')}, {info['bars']} daily bars, with a rename, "
          "splits, dividends, a delisting and market caps.\nEvery folder is marked SYNTHETIC-DEMO-DATA.txt; "
          "runs, reports and the GUI say so.")


def cmd_data_status(args) -> None:
    st = results.data_status(Workspace.load(Path.cwd()))
    if args.json:
        print(json.dumps(st, indent=2))
        return
    if st.get("synthetic_demo_data"):
        print(f"*** {results.DEMO_BANNER} ***")
    if st.get("market") == "usa":
        print_usa_status(st)
        return
    print(f"KRX data in {st['folder']}")
    print(f"  securities          {st['securities']}")
    if "last_date" in st:
        print(f"  dates               {st['first_date']} → {st['last_date']}")
        by_market = ", ".join(f"{k} {v}" for k, v in sorted(st["active_by_market"].items()))
        print(f"  active on last date {st['active']} ({by_market}); delisted/suspended {st['delisted_or_suspended']}")
    if "universe_files" in st:
        u = st["universe_files"]
        print(f"  universe files      {u['count']} ({u['first']} → {u['last']})")
    print(f"  factor files        {st['factor_files']}")
    for name, rng in st["indices"].items():
        print(f"  index {name:13} {rng['first']} → {rng['last']}")
    mh = st.get("market_hours", {})
    print(f"  Equity-krx hours    {'installed, ' + str(mh['holidays']) + ' holidays' if mh.get('installed') else 'MISSING: run klean install data'}")


def cmd_project_create(args) -> None:
    ws = Workspace.load(Path.cwd())
    project = projects.create(ws, args.name, args.language, args.template)
    print(f"created {project} ({args.language}, {args.template}): {projects.main_file(project).name}, research.ipynb.\n"
          f"Run: klean backtest \"{args.name}\"   or open the notebook: klean research \"{args.name}\"")


def cmd_schedule(args) -> int:
    from klean import schedule
    ws = Workspace.load(Path.cwd())
    if args.schedule_cmd == "install":
        skip = {"data", "usa-data"} if args.no_data else set()
        jobs = tuple(j for j in schedule.jobs_for(ws) if j not in skip and not (j == "kis" and args.no_kis))
        schedule.install(ws, jobs)
    elif args.schedule_cmd == "remove":
        schedule.remove(ws)
    else:
        schedule.status(ws)
    return 0


def kis_scheduled(ws) -> bool | None:
    """Is a pre-open `klean live run` in the crontab? (None: can't tell, e.g. no crontab command)"""
    from klean import schedule
    try:
        return schedule.scheduled(ws, "kis")
    except KleanError:
        return None


def kis_note(name: str, sm: dict, scheduled: bool | None = None) -> str:
    """The line under `klean live status` for a broker deployment (KIS-PAPER, KIWOOM-PAPER): its
    next pre-open run, and what to do if pre-open runs were missed."""
    import datetime as dt
    from klean import live
    nxt = dt.datetime.fromisoformat(sm["next_pre_open"])
    local = nxt.astimezone()
    text = (f"{name} ({live.label_of(sm.get('broker', 'kis-paper'))}): next pre-open {nxt:%a %Y-%m-%d %H:%M} KST = {local:%a %H:%M} here; "
            "`klean live run` must run then (08:30-08:59 KST)")
    if sm.get("missed_pre_opens"):
        text += f"\n  missed: no run at the pre-open of {', '.join(sm['missed_pre_opens'])}. "
        text += ("The pre-open run is scheduled now: it trades from the next one (`klean schedule status`)"
                 if scheduled else "Schedule it: `klean schedule install` (or see `klean schedule status`)")
    return text


def cmd_project_delete(args) -> int:
    ws = Workspace.load(Path.cwd())
    target = (ws.root / args.name).resolve()
    n = len(results.runs(target)) if target.is_dir() else 0
    if not args.yes:
        answer = input(f"Delete {target} and its {n} backtest(s)? Type the project name to confirm: ")
        if answer.strip() != args.name:
            print("not deleted")
            return 1
    print(f"deleted {projects.delete(ws, args.name)}")
    return 0


def cmd_optimize(args) -> int:
    from klean import optimize
    project = Path(args.project).expanduser()
    if project.exists():
        ws = Workspace.load(project)
    else:
        ws = Workspace.load(Path.cwd())
        project = ws.root / project
    if results.is_demo_data(ws) and not args.estimate:
        print(f"*** {results.DEMO_BANNER} ***")
    s = optimize.optimize(ws, project, [tuple(p) for p in args.parameter or []], target=args.target,
                          direction=args.target_direction, constraints=args.constraint,
                          max_concurrent=args.max_concurrent_backtests,
                          extra_config=dict(args.extra_config or []), name=args.name or "",
                          build_config=args.build_config, max_backtests=args.max_backtests, estimate=args.estimate,
                          timeout=args.timeout)
    if args.estimate:
        print(f"{s['backtests']} backtests, {s['concurrent']} at a time")
        return 0
    header, rows = optimize.ranking(s)
    print("\n" + results.format_table(header, rows))
    print(f"\n{len(s['runs'])} backtests in {s['seconds']} s -> {s['folder']}")
    if s["best"]:
        print(f"best ({s['direction']} {s['target']}): {Path(s['folder']) / s['best']}")
    else:
        print("no run met the constraints")
    if results.is_demo_data(ws):
        print(f"*** {results.DEMO_BANNER} ***")
    return 0


def cmd_report(args) -> int:
    from klean.report import report
    ws = Workspace.load(Path.cwd())
    if args.run:
        run_dir = results.resolve_run(ws, args.run)
    else:
        found = sorted((r for p in ws.root.iterdir() if p.is_dir() for r in results.runs(p)),
                       key=lambda r: r.name)
        if not found:
            raise KleanError("no backtests in this workspace yet")
        run_dir = found[-1]
    r = report(ws, run_dir, destination=Path(args.report_destination) if args.report_destination else None,
               strategy_name=args.strategy_name or "", strategy_version=args.strategy_version or "",
               strategy_description=args.strategy_description, overwrite=args.overwrite,
               css=Path(args.css) if args.css else None, html=Path(args.html) if args.html else None, pdf=args.pdf)
    print(f"report: {r['report']}" + (f"\npdf:    {r['pdf']}" if "pdf" in r else ""))
    return 0


def cmd_research(args) -> int:
    from klean import research
    project = Path(args.project).expanduser()
    if project.exists():
        ws = Workspace.load(project)
    else:
        ws = Workspace.load(Path.cwd())
        project = ws.root / project
    if not project.is_dir():
        raise KleanError(f"no project {project}: create it with `klean create-project`")
    project = project.resolve()
    if args.execute:
        out = research.execute(ws, project, args.execute, timeout=args.timeout)
        print(f"executed: {out}")
        return 0
    return research.launch(ws, project, port=args.port, open_browser=not args.no_browser)


def cmd_logs(args) -> None:
    ws = Workspace.load(Path.cwd())
    run_dir = results.resolve_run(ws, args.run)
    lines = results.log_text(run_dir, console=args.console).splitlines()
    if args.tail:
        lines = lines[-args.tail:]
    print(f"# {run_dir}")
    print("\n".join(lines))
    error = results.run_error(run_dir)
    if results.is_running(run_dir):
        print("\n# this run is STILL RUNNING")
    elif error:
        print(f"\n# this run FAILED: {error.splitlines()[0]}\n# full output: klean logs {args.run} --console")
    elif not lines and not args.console:
        print("# the algorithm logged nothing; LEAN's output: --console")


def cmd_compare(args) -> int:
    ws = Workspace.load(Path.cwd())
    run_dirs = [results.resolve_run(ws, r) for r in args.runs]
    if len(run_dirs) < 2:
        raise KleanError("give at least two runs")
    header, rows, verdict = results.compare(run_dirs, all_keys=args.all)
    if any(results.run_is_demo(r) for r in run_dirs):
        print(f"*** {results.DEMO_BANNER} ***")
    for r in run_dirs:
        if results.run_error(r):
            print(f"note: {results.label(r)} FAILED: {results.run_error(r).splitlines()[0]}")
    print(results.format_table(header, rows))
    curves = verdict["equity_curves_identical"]
    print(f"\nequity curves: {'identical' if curves else 'different' if curves is False else 'not available'}")
    print("IDENTICAL" if verdict["identical"] else f"DIFFERENT: {', '.join(verdict['differing']) or 'equity curve'}")
    return 0


def cmd_config(args) -> int:
    ws = Workspace.load(Path.cwd())
    key = getattr(args, "key", None)
    if args.config_cmd == "list":
        for k in WORKSPACE_KEYS:
            print(f"{k} = {getattr(ws, k)}")
        for k, v in sorted(ws.lean_config.items()):
            print(f"{k} = {v}    (LEAN config)")
        return 0
    if args.config_cmd == "get":
        if key in WORKSPACE_KEYS:
            print(getattr(ws, key))
        elif key in ws.lean_config:
            print(ws.lean_config[key])
        else:
            raise KleanError(f"{key} isn't set")
        return 0
    if args.config_cmd == "set":
        if key == "python_venv":
            ws.python_venv = str(Path(args.value).expanduser().resolve())
            ws.python_dll = find_python_dll(str(venv_python(ws.python_venv)))
        elif key == "lean_root":
            lean = Path(args.value).expanduser().resolve()
            if not (lean / "Data" / "market-hours").is_dir():
                raise KleanError(f"{lean} doesn't look like a LEAN clone")
            ws.lean_root = str(lean)
        elif key == "market":
            if args.value not in MARKETS:
                raise KleanError(f"market is one of {', '.join(MARKETS)}")
            ws.market = args.value
        elif key in WORKSPACE_KEYS:
            setattr(ws, key, args.value)
        else:
            ws.lean_config[key] = args.value   # passed to LEAN on every backtest
    else:  # unset
        if key in WORKSPACE_KEYS:
            if key in ("lean_root", "market"):
                raise KleanError(f"{key} can't be unset")
            setattr(ws, key, "")
        elif ws.lean_config.pop(key, None) is None:
            raise KleanError(f"{key} isn't set")
    ws.save()
    return 0


def cmd_lean(args) -> int:
    ws = Workspace.load(Path.cwd())
    lean = Path(ws.lean_root)
    commit = git_commit(lean)
    if args.lean_cmd == "status":
        built = (ws.launcher_dir / "QuantConnect.Lean.Launcher.dll").exists()
        print(f"LEAN {lean}\n  commit {commit or 'unknown'}{'' if commit.startswith(LEAN_COMMIT) else '  (tested: ' + LEAN_COMMIT[:7] + ')'}"
              f"\n  build  {'present' if built else 'MISSING'}")
        return 0
    checkout_and_build_lean(lean, args.commit)
    print(f"LEAN {lean} updated: {commit[:12] or '?'} -> {git_commit(lean)[:12]}")
    if not args.commit.startswith(LEAN_COMMIT):
        print("This isn't the commit krx-lean was tested with: rerun your reference backtests and "
              "`klean compare` them with earlier runs before relying on it.")
    return 0


def detach_backtest(ws: Workspace, project: Path, args) -> int:
    """Start the backtest as a separate process and return at once."""
    from klean.backtest import DETACHED_LOG, check_project, results_folder
    project, _ = check_project(ws, project)
    out = results_folder(project, Path(args.output) if args.output else None, args.backtest_name or "")
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "klean", "backtest", str(project), "--output", str(out),
           "--build-config", args.build_config, "--timeout", str(args.timeout)]
    if args.backtest_name:
        cmd += ["--backtest-name", args.backtest_name]
    for flag, pairs in (("--parameter", args.parameter), ("--extra-config", args.extra_config)):
        for k, v in pairs or []:
            cmd += [flag, k, v]
    with open(out / DETACHED_LOG, "w", encoding="utf-8") as log:
        child = subprocess.Popen(cmd, cwd=ws.root, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 start_new_session=True)
    (out / results.RUNNING).write_text(str(child.pid))
    ref = f"{project.name}/{out.name}" if out.parent.name == "backtests" else str(out)
    print(f"started in the background (pid {child.pid}): {out}\n"
          f"  klean logs {ref}            # says whether it's still running; the results when done\n"
          f"  tail -f {out / DETACHED_LOG}")
    return 0


def cmd_backtest(args) -> int:
    project = Path(args.project).expanduser()
    if project.exists():
        ws = Workspace.load(project)       # the workspace the project lives in
    else:
        ws = Workspace.load(Path.cwd())
        project = ws.root / project
    if args.detach:
        return detach_backtest(ws, project, args)
    demo = results.is_demo_data(ws)
    if demo:
        print(f"*** {results.DEMO_BANNER} ***", flush=True)
    if project.is_dir() and projects.models_state(project, ws.market) == "differs":
        copy, _ = projects.models_copy(project, ws.market)
        print(f"note: {project.name}/{copy.name} differs from krx-lean's current {ws.market_name} models (older "
              f"rules or fixes, or your own edits). `klean update models {project.name}` replaces it.", flush=True)
    result = backtest(ws, project, dict(args.parameter or []), extra_config=dict(args.extra_config or []),
                      output=Path(args.output) if args.output else None, backtest_name=args.backtest_name or "",
                      build_config=args.build_config, timeout=args.timeout)
    print(f"\nresults: {result['results']}")
    for k, v in result["statistics"].items():
        print(f"  {k:28} {v}")
    note = slippage_note(project, dict(args.parameter or []))
    if note:
        print(note)
    if result.get("gil_abort_at_exit"):
        print("(LEAN's Python bridge printed a 'GIL must always be released' error while shutting down, after "
              "the results were written: the run is complete.)")
    if demo:
        print(f"*** {results.DEMO_BANNER} ***")
    return 0


def slippage_note(project: Path, parameters: dict[str, str]) -> str:
    """One line saying whether the run used slippage, for strategies that read the
    ``slippage_ticks`` parameter (the templates and the example do)."""
    main = next((f for f in (project / "main.py", project / "Main.cs") if f.exists()), None)
    if main is None or "slippage_ticks" not in main.read_text(encoding="utf-8", errors="replace"):
        return ""
    try:
        ticks = int(parameters.get("slippage_ticks", "0"))
    except ValueError:
        return ""
    if ticks > 0:
        return f"slippage: {ticks} KRX tick{'s' if ticks > 1 else ''} per share on every fill"
    return (f"slippage: off (orders fill at the bar's price). Switch it on with "
            f"`klean backtest {project.name} --parameter slippage_ticks 1`")


def cmd_gui(args) -> int:
    from klean import gui
    gui.serve(Workspace.load(Path.cwd()), port=args.port, open_browser=not args.no_browser)
    return 0


def print_usa_status(st: dict) -> None:
    print(f"US data in {st['folder']}")
    print(f"  securities          {st['securities']} (map files {st['map_files']}, factor files {st['factor_files']})")
    if "last_date" in st:
        print(f"  dates               {st['first_date']} → {st['last_date']} ({st['coarse_days']} trading days)")
        print(f"  traded on last date {st['active']}")
    if "universe_files" in st:
        u, c = st["universe_files"], st["market_caps"]
        print(f"  market cap files    {u['count']} ({u['first']} → {u['last']}); on {c['day']}: "
              f"{c['with_cap']} of {c['rows']} with a market cap")
    else:
        print("  market cap files    none (`usa-lean sec`, then `klean update data`)")
    mh = st.get("market_hours", {})
    print(f"  Equity-usa hours    {'LEAN, ' + str(mh['holidays']) + ' holidays' if mh.get('installed') else 'MISSING'}")


def load_env_file(path: Path) -> list[str]:
    """Set KEY=VALUE lines of ``path`` as environment variables unless they are already set.
    Returns the names set (never the values)."""
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and value and not os.environ.get(key):
            os.environ[key] = value
            names.append(key)
    return names


def _update_setup(args) -> tuple:
    """(workspace, krx-lean data root, env file) for the `update` commands; loads the env file."""
    ws = Workspace.load(Path.cwd())
    if results.is_demo_data(ws):
        raise KleanError(f"{ws.root} holds SYNTHETIC demo data: nothing to update (real data goes in its own workspace)")
    root = Path(args.root).expanduser() if args.root else Path(ws.data_root) if ws.data_root else None
    if root is None:
        example = "~/usa-data" if ws.market == "usa" else "~/krx-data"
        raise KleanError(f"no data root known for this workspace: `klean update data --root {example}` "
                         "(remembered afterwards)")
    env_file = Path(args.env_file).expanduser()
    if env_file.is_file():
        names = load_env_file(env_file)
        if names:
            print(f"klean: {', '.join(names)} from {env_file}")
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    return ws, root, env_file


def cmd_update_members(args) -> int:
    """KOSPI 200 / KOSPI 100 members for every trading day since 2014-05-02 (the first run takes about
    two hours; later ones fetch only new days), then rebuild the universe files and install them."""
    ws, root, env_file = _update_setup(args)
    if ws.market != "krx":
        raise KleanError("KOSPI 200 / KOSPI 100 members are KRX data; this is a US workspace")
    from krx_lean import cli as pipeline
    print(f"klean: krx-lean --root {root} krx-members (one request a second; stop with Ctrl-C and run it "
          "again to continue)", flush=True)
    code = pipeline.main(["--root", str(root), "krx-members"])
    print(f"klean: krx-lean --root {root} build", flush=True)
    pipeline.main(["--root", str(root), "build"])
    install_data(ws, root=root)
    return code


def cmd_update_archive(args) -> int:
    """`krx-lean krx-archive` with the keys from the env file: other KRX data, before the Open API ends."""
    ws, root, env_file = _update_setup(args)
    if ws.market != "krx":
        raise KleanError("the archive is KRX data; this is a US workspace")
    from krx_lean import cli as pipeline
    command = ["--root", str(root), "krx-archive"] + (["--check"] if args.check else []) + \
              (["--krx-allows-later-use"] if args.krx_allows_later_use else [])
    print(f"klean: krx-lean {' '.join(command)}", flush=True)
    try:
        return pipeline.main(command)
    except SystemExit as e:
        raise KleanError(f"{e} (keys go in {env_file})") from None


def cmd_update(args) -> int:
    """The daily routine in one command: `krx-lean --root R all` (a US workspace: `usa-lean --root R
    all`), then `klean install data --root R`."""
    ws, root, env_file = _update_setup(args)
    if ws.market == "usa":
        return update_usa(ws, root, env_file)
    from krx_lean import cli as pipeline
    print(f"klean: krx-lean --root {root} all", flush=True)
    try:
        code = pipeline.main(["--root", str(root), "all"])
    except SystemExit as e:        # e.g. "KRX_API_KEY is not set"
        raise KleanError(f"{e} (export it, or put KRX_API_KEY=... in {env_file})") from None
    if not (root / "lean" / "equity" / "krx").is_dir():
        raise KleanError(f"nothing built in {root} (see the messages above)")
    install_data(ws, root=root)
    st = results.data_status(ws)
    print(f"klean: workspace data now {st.get('first_date', '?')} → {st.get('last_date', '?')}, "
          f"{st['securities']} securities" + ("" if code == 0 else
          "  (the download stopped early: run `klean update data` again to continue)"))
    from klean import live
    live.run_all(Workspace.load(ws.root))                  # live paper deployments trade the new days
    return code


def cmd_live(args) -> int:
    """Live paper trading in LEAN's live mode on daily KRX data: deploy, run, status, stop."""
    from klean import live
    env_file = Path(getattr(args, "env_file", None) or "~/.config/krx-lean.env").expanduser()
    if env_file.is_file():
        load_env_file(env_file)                     # broker keys, as `update data` does for KRX_API_KEY
    if args.live_cmd == "kis-check":
        return cmd_kis_check(args)
    if args.live_cmd == "kiwoom-check":
        return cmd_kiwoom_check(args)
    ws = Workspace.load(Path.cwd())
    if ws.market != "krx":
        raise KleanError(f"live paper trading is KRX-only so far; this is a {ws.market_name} workspace "
                         "(US paper trading through Alpaca comes later: docs/dev/8-roadmap.md)")
    if args.live_cmd == "deploy":
        project = ws.root / args.project
        params = dict(args.parameter or [])
        if args.from_run:
            run_dir = results.resolve_run(ws, args.from_run)
            m = run_dir / "manifest.json"
            params = {**(json.loads(m.read_text(encoding="utf-8")).get("parameters", {}) if m.exists() else {}), **params}
        dep = live.deploy(ws, project, args.name or "", params, cash=args.cash, commission_rate=args.commission_rate,
                          start=args.start or "", source_run=args.from_run or "", models_as_is=args.models_as_is,
                          broker=args.broker)
        record = live.load(dep)
        if live.is_broker(record):
            label, who = live.BROKER_INFO[live.broker_of(record)][:2]
            who = {"KIS": "Korea Investment", "Kiwoom": "Kiwoom"}[who]
            print(f"live {label} deployment {project.name}/{dep.name}: {who} 모의투자 (paper) account "
                  f"worth ₩{record['cash']:,.0f}; "
                  "it trades at the pre-open auction (08:30-08:59 KST) of each trading day, from the next one"
                  + (f", parameters {record['parameters']}" if record["parameters"] else ""))
            from klean import schedule
            hint = schedule.kis_hint(ws)
            print(f"  WARNING: {hint}" if hint else "  the pre-open `klean live run` is scheduled (`klean schedule status`)")
            return 0
        print(f"live paper deployment {project.name}/{dep.name}: ₩{record['cash']:,.0f}, trading from "
              f"{record['first_session']}" + (" (BACKDATED: days the data already had)" if record["backdated"] else "")
              + (f", parameters {record['parameters']}" if record["parameters"] else ""))
        runs = live.run(ws, dep)
        if not runs:
            print("  waiting for the next trading day's data: `klean update data` runs it")
        return 0 if all(r["ok"] for r in runs) else 1
    if args.live_cmd == "status":
        rows, notes = [], []
        for project in ([ws.root / args.project] if args.project else projects.list_projects(ws)):
            for dep in live.deployments(project):
                sm = live.summary(ws, dep)
                rows.append([f"{project.name}/{dep.name}", sm["broker"], sm["state"] + (" (backdated)" if sm["backdated"] else ""),
                             sm["first_session"], (sm["last_session"] if sm["days"] else "") or "—", f"{sm['days']}",
                             f"₩{sm['equity']:,.0f}", f"{sm['net_profit']:+.2f}%", f"{sm['open_orders']}"])
                if sm.get("next_pre_open"):
                    notes.append(kis_note(f"{project.name}/{dep.name}", sm, kis_scheduled(ws)))
        print(results.format_table(["deployment", "broker", "state", "from", "to", "days", "equity", "net", "waiting orders"], rows)
              if rows else "no live deployments (`klean live deploy PROJECT`)")
        for note in notes:
            print(note)
        return 0
    if args.live_cmd == "run":
        if args.id:
            runs = live.run(ws, live.find(ws.root / args.project, args.id), now=args.now)
            print(f"{len(runs)} trading day(s) processed" if runs else "nothing new to run")
            return 0 if all(r["ok"] for r in runs) else 1
        if args.project:
            done = [(d.name, live.run(ws, d, now=args.now)) for d in live.deployments(ws.root / args.project)
                    if live.load(d)["status"] == "running"]
        else:
            done = live.run_all(ws, now=args.now)
        if not any(runs for _, runs in done):
            print("nothing new to run (no trading days after the last one processed)")
        return 0 if all(r["ok"] for _, runs in done for r in runs) else 1
    dep = live.find(ws.root / args.project, args.id)                 # stop
    if live.stop(dep).get("stopping"):
        print(f"live deployment {args.project}/{args.id}: stops after the day being processed now; its account and "
              f"history stay in {dep}")
    else:
        print(f"live deployment {args.project}/{args.id} stopped; its account and history stay in {dep}")
    return 0


def cmd_kis_check(args) -> int:
    """Check the KIS-PAPER credentials: a token, the 모의투자 account, and one day's prices."""
    from klean import kis
    k = kis.Kis()
    print(f"KIS-PAPER (Korea Investment 모의투자) at {k.base}, account {k.cano[:2]}******-{k.product}")
    b = k.balance()
    print(f"  account: cash (D+2) ₩{b['cash']:,.0f}, total ₩{b['total']:,.0f}, {len(b['holdings'])} holdings")
    for h in b["holdings"][:10]:
        print(f"    {h['code']} {h['name']}: {h['quantity']:,.0f} @ ₩{h['average_price']:,.0f} (now ₩{h['price']:,.0f})")
    import datetime as dt
    day = kis.now_kst().date() - dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    bar = k.daily_bar(args.code, day.isoformat())
    print(f"  prices of {args.code} on {day}: " + (f"open ₩{bar['open']:,.0f}, close ₩{bar['close']:,.0f}, "
                                                    f"volume {bar['volume']:,.0f}" if bar else "none (holiday?)"))
    t = kis.now_kst()
    print(f"  now {t:%Y-%m-%d %H:%M} KST; orders go out at the pre-open auction, 08:30-08:59 KST"
          + (" (open now)" if kis.in_pre_open(t) else ""))
    print("KIS-PAPER OK")
    return 0


def cmd_kiwoom_check(args) -> int:
    """Check the KIWOOM-PAPER credentials: a token, the 모의투자 account, one day's prices, the
    order list; with --order, one order that can't fill, read back and canceled."""
    import datetime as dt
    from klean import kiwoom
    k = kiwoom.Kiwoom()
    number = k.account_number()
    shown = f"{number[:2]}******{number[-2:]}" if len(number) >= 6 else "(Kiwoom didn't say which)"
    print(f"KIWOOM-PAPER (Kiwoom 모의투자) at {k.base}, account {shown}")
    b = k.balance()
    print(f"  account: cash (D+2) ₩{b['cash']:,.0f}, total ₩{b['total']:,.0f}, {len(b['holdings'])} holdings")
    for h in b["holdings"][:10]:
        print(f"    {h['code']} {h['name']}: {h['quantity']:,.0f} @ ₩{h['average_price']:,.0f} (now ₩{h['price']:,.0f})")
    day = kiwoom.now_kst().date() - dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    bar = k.daily_bar(args.code, day.isoformat())
    print(f"  prices of {args.code} on {day}: " + (f"open ₩{bar['open']:,.0f}, close ₩{bar['close']:,.0f}, "
                                                    f"volume {bar['volume']:,.0f}" if bar else "none (holiday?)"))
    today = kiwoom.now_kst().date().isoformat()
    print(f"  orders today: {len(k.orders(today))}")
    t = kiwoom.now_kst()
    print(f"  now {t:%Y-%m-%d %H:%M} KST; orders go out at the pre-open auction, 08:30-08:59 KST"
          + (" (open now)" if kiwoom.in_pre_open(t) else ""))
    if args.order and not kiwoom.trading_hours(t):
        print(f"  test order: not sent: Kiwoom 모의투자 takes orders on weekdays 08:00-15:30 KST (it's {t:%a %H:%M} KST). "
              "Run `klean live kiwoom-check --order` then")
    elif args.order:
        if not bar:
            raise KleanError(f"--order: no recent price of {args.code} to set the order's price from")
        limit = kiwoom.tick_below(bar["close"] * 0.75)      # inside the -30% daily limit: valid, but won't fill
        print(f"  test order: buy 1 {args.code} at ₩{limit:,.0f} (25% under the last close: it won't fill)")
        order_no = k.order(args.code, 1, limit)
        print(f"    sent: order {order_no}")
        import time
        time.sleep(1)
        rows = [r for r in k.orders(today) if str(r.get("ord_no", "")).lstrip("0") == order_no.lstrip("0")]
        if rows:
            r = rows[0]
            print(f"    listed: {r.get('stk_cd')} {r.get('io_tp_nm')} qty {kiwoom.number(r.get('ord_qty')):,.0f}, "
                  f"filled {kiwoom.number(r.get('cntr_qty')):,.0f}, left {kiwoom.number(r.get('ord_remnq')):,.0f}")
            print(f"    fields: {', '.join(sorted(r))}")
        else:
            print("    NOT LISTED: Kiwoom's order list (kt00007) doesn't show it; klean couldn't read its fill. "
                  "Please report this")
        k.cancel(order_no, args.code)
        time.sleep(1)
        canceled = [r for r in k.orders(today) if "취소" in str(r.get("mdfy_cncl", ""))
                    and str(r.get("ori_ord", "")).lstrip("0") == order_no.lstrip("0")]
        print("    canceled: " + ("yes, listed as a cancel of it" if canceled else
                                  "sent, but no cancel row points at it (ori_ord): please report this"))
    print("KIWOOM-PAPER OK")
    return 0


def update_usa(ws: Workspace, root: Path, env_file: Path) -> int:
    """`usa-lean --root R all` (Alpaca: new days; SEC: every two weeks when SEC_USER_AGENT is set;
    build), then install into the workspace. No live deployments: US paper trading comes later."""
    from usa_lean import cli as usa_pipeline
    missing = [k for k in ("ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET_KEY") if not os.environ.get(k)]
    if missing:
        raise KleanError(f"{', '.join(missing)} not set: export them, or put them in {env_file} "
                         "(an Alpaca paper account's keys; docs/dev/9-usa-data.md)")
    if not os.environ.get("SEC_USER_AGENT"):
        print("klean: SEC_USER_AGENT is not set: market caps are not refreshed (docs/dev/9-usa-data.md)")
    print(f"klean: usa-lean --root {root} all", flush=True)
    code = usa_pipeline.main(["--root", str(root), "all"])
    if not (root / "lean" / "equity" / "usa" / "daily").is_dir():
        raise KleanError(f"nothing built in {root} (see the messages above)")
    install_data(ws, root=root)
    st = results.data_status(ws)
    print(f"klean: workspace data now {st.get('first_date', '?')} → {st.get('last_date', '?')}, "
          f"{st['securities']} securities" + ("" if code == 0 else
          "  (the download stopped early: run `klean update data` again to continue)"))
    return code


def cmd_models(args) -> int:
    ws = Workspace.load(Path.cwd())
    if args.models_cmd == "status":
        rows = [[p.name, projects.language_of(p), projects.models_copy(p, ws.market)[0].name,
                 projects.models_state(p, ws.market)] if projects.models_state(p, ws.market) != "not needed" else
                [p.name, projects.language_of(p), "-", "not needed"] for p in projects.list_projects(ws)]
        print(results.format_table(["project", "language", "file", f"{ws.market_name} models"], rows)
              if rows else "no projects")
        if any(r[3] == "differs" for r in rows):
            print("\n'differs': krx-lean's models changed after the project was created (tax rates, tick sizes, "
                  "fixes), or you edited the copy.\n`klean update models NAME` replaces it and keeps yours as *.bak.")
        return 0
    names = [p.name for p in projects.list_projects(ws)] if args.all else args.names
    if not names:
        raise KleanError("give project names, or --all")
    for name in names:
        project = ws.root / name
        projects.language_of(project)
        before = projects.models_state(project, ws.market)
        backup = projects.update_models(project, ws.market)
        copy = projects.models_copy(project, ws.market)[0]
        if before == "not needed":
            print(f"{name}: plain QuantConnect code, no {copy.name} to update")
            continue
        print(f"{name}: {copy.name} " + ("already current" if before == "current" else
              "updated" + (f" (previous copy kept as {backup.name})" if backup else "")))
    return 0


def cmd_doctor(args) -> int:
    try:
        ws = Workspace.load(Path.cwd())
    except KleanError:
        ws = None
    rows = check(ws)
    if ws is not None:
        rows.append(projects.models_row(ws))
    for item, ok, detail in rows:
        print(f"  {'OK ' if ok else 'NO '} {item:32} {detail}")
    return 0 if all(ok for item, ok, _ in rows if not item.startswith("Python env")) else 1


def cmd_update_klean(args) -> int:
    """`git pull` the krx-lean clone klean runs from (an editable install)."""
    if not (REPO_ROOT / ".git").exists():
        raise KleanError(f"klean isn't running from a git clone ({REPO_ROOT}): update it the way you installed it")
    before = git_commit(REPO_ROOT)
    pyproject = (REPO_ROOT / "pyproject.toml").read_bytes() if (REPO_ROOT / "pyproject.toml").exists() else b""
    run(["git", "-C", str(REPO_ROOT), "pull", "--ff-only", "-q"])
    after = git_commit(REPO_ROOT)
    if before == after:
        print(f"krx-lean {REPO_ROOT}: already up to date ({after[:7]})")
        return 0
    if (REPO_ROOT / "pyproject.toml").exists() and (REPO_ROOT / "pyproject.toml").read_bytes() != pyproject:
        run([sys.executable, "-m", "pip", "install", "-q", "-e", str(REPO_ROOT)])     # new dependencies
    print(f"krx-lean {REPO_ROOT}: {before[:7]} -> {after[:7]} (see CHANGELOG.md)")
    return 0


def cmd_update_all(args) -> int:
    """klean (git pull), then LEAN (only if not at the tested commit), data, and a models check.
    The steps after the pull run in a fresh process so they use the new code."""
    Workspace.load(Path.cwd())                      # fail early outside a workspace
    if not args.after_pull:
        print("== klean", flush=True)
        cmd_update_klean(args)
        cmd = [sys.executable, "-m", "klean", "update", "all", "--after-pull", "--env-file", args.env_file]
        if args.root:
            cmd += ["--root", args.root]
        return subprocess.run(cmd).returncode
    ws = Workspace.load(Path.cwd())
    print("\n== LEAN", flush=True)
    if git_commit(Path(ws.lean_root)).startswith(LEAN_COMMIT) and (ws.launcher_dir / "QuantConnect.Lean.Launcher.dll").exists():
        print(f"LEAN {ws.lean_root}: already at the tested commit {LEAN_COMMIT[:7]}")
    else:
        args.lean_cmd, args.commit = "update", LEAN_COMMIT
        cmd_lean(args)
    print("\n== data", flush=True)
    code = 0
    if results.is_demo_data(ws):
        print(f"{ws.root} holds SYNTHETIC demo data: skipped")
    elif not (args.root or ws.data_root):
        print("no data root known for this workspace: skipped (`klean update data --root ~/krx-data` once)")
    else:
        code = cmd_update(args)
    print("\n== models", flush=True)
    args.models_cmd = "status"
    cmd_models(args)
    return code


def cmd_status_all(args) -> int:
    print("== LEAN")
    args.lean_cmd = "status"
    cmd_lean(args)
    print("\n== data")
    args.json = False
    cmd_data_status(args)
    print("\n== models")
    args.models_cmd = "status"
    return cmd_models(args)


class HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Room for `create-project` next to its help. Python 3.10's argparse measures the command
    names without their indentation (fixed in 3.11) and would put their help on the next line."""

    def __init__(self, prog):
        super().__init__(prog, max_help_position=30)

    def format_help(self):
        if sys.version_info < (3, 11):
            self._action_max_length += self._indent_increment
        return super().format_help()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="klean", description="Local LEAN workflow for KRX data on a LEAN source "
                                "build: no Docker, no QuantConnect account.",
                                epilog=__doc__.split("\n\n", 1)[1] if __doc__ else None,
                                formatter_class=HelpFormatter)
    p.add_argument("--version", action="version", version=f"klean {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="<command>")

    # The pieces shared by the `<verb> <noun>` commands and the old names kept as hidden aliases
    # (install-lean, install-python, data install|status, project-create|-delete, lean status|update,
    # update, models status|update, and 0.0.10's create|delete project), so older scripts keep working.
    def install_lean_args(s):
        s.add_argument("--dir", default="~/Lean")
        s.add_argument("--commit", default=LEAN_COMMIT)
        s.set_defaults(func=cmd_install_lean)

    def install_python_args(s):
        s.add_argument("--dir", default="~/.klean/py311")
        s.add_argument("--python", help="a CPython 3.11 with a shared libpython (default: uv's 3.11, else python3.11)")
        s.add_argument("--package", action="append", default=[], help="extra pip package (repeatable)")
        s.set_defaults(func=cmd_install_python)

    def install_data_args(s):
        s.add_argument("zip", nargs="?")
        s.add_argument("--root", help="krx-lean data root with lean/ (instead of a zip)")
        s.add_argument("--demo", action="store_true",
                       help="SYNTHETIC demo data (made-up prices) to try klean without API keys; use its own workspace")
        s.set_defaults(func=cmd_data_install)

    def update_data_args(s, func=cmd_update):
        s.add_argument("--root", help="krx-lean data root (default: the one last installed here)")
        s.add_argument("--env-file", default="~/.config/krx-lean.env",
                       help="file with KRX_API_KEY=... / DATA_GO_KR_KEY=... lines, used for keys not already "
                            "in the environment (default: ~/.config/krx-lean.env)")
        s.set_defaults(func=func)

    def update_lean_args(s):
        s.add_argument("--commit", default=LEAN_COMMIT, help="default: the commit krx-lean was tested with")
        s.set_defaults(func=cmd_lean, lean_cmd="update")

    def update_models_args(s):
        s.add_argument("names", nargs="*")
        s.add_argument("--all", action="store_true")
        s.set_defaults(func=cmd_models, models_cmd="update")

    def status_data_args(s):
        s.add_argument("--json", action="store_true")
        s.set_defaults(func=cmd_data_status)

    def create_project_args(s):
        s.add_argument("name")
        s.add_argument("--language", choices=["python", "csharp"], default="python")
        s.add_argument("--template", choices=projects.USA_TEMPLATES, default="buy-hold",
                       help="buy-hold (default), top-market-cap (the example strategy), value (US workspaces: cheapest by SEC earnings) or empty")
        s.set_defaults(func=cmd_project_create)

    def delete_project_args(s):
        s.add_argument("name")
        s.add_argument("--yes", action="store_true", help="don't ask for confirmation")
        s.set_defaults(func=cmd_project_delete)

    s = sub.add_parser("install", help="install lean | python | data")
    nsub = s.add_subparsers(dest="noun", required=True, metavar="<noun>")
    install_lean_args(nsub.add_parser("lean", help="clone LEAN at the tested commit and build it (needs git, .NET 10)"))
    install_python_args(nsub.add_parser("python", help="create a Python 3.11 environment with pandas/numpy for LEAN"))
    install_data_args(nsub.add_parser("data", help="unzip lean.zip into data/ (or copy from a krx-lean data root, "
                                                   "or --demo) + KRX config"))

    s = sub.add_parser("init", help="create a workspace (klean.json + data/)")
    s.add_argument("dir", nargs="?", default=".")
    s.add_argument("--lean", required=True, help="the LEAN clone built with `klean install lean`")
    s.add_argument("--market", choices=MARKETS, default="krx",
                   help="krx (default): Korean stocks from krx-lean; usa: US stocks and ETFs from usa-lean")
    s.add_argument("--python-venv", help="Python 3.11 env (from `klean install python`) for Python projects")
    s.add_argument("--data-zip", help="also install this lean.zip")
    s.add_argument("--sample-data", action="store_true", help="also copy LEAN's sample data (US equities etc.)")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("update", help="update data | members | archive | lean | models | klean | all")
    nsub = s.add_subparsers(dest="noun", metavar="<noun>")
    update_data_args(nsub.add_parser("data", help="download new KRX days, rebuild, and install into this workspace"))
    update_data_args(nsub.add_parser("members", help="download KOSPI 200 / KOSPI 100 members since 2014 (no login "
                                                     "from 2026-12-25), rebuild, and install"), func=cmd_update_members)
    ar = nsub.add_parser("archive", help="one-off copy of KRX futures, options, bonds, gold and security masters before "
                                         "its Open API ends on 2027-01-29")
    ar.add_argument("--check", action="store_true", help="only ask whether your key has each service; saves nothing")
    ar.add_argument("--krx-allows-later-use", action="store_true",
                    help="KRX has confirmed that you may keep using the data after the service ends")
    update_data_args(ar, func=cmd_update_archive)
    update_lean_args(nsub.add_parser("lean", help="check out a LEAN commit (default: the tested one) and rebuild"))
    update_models_args(nsub.add_parser("models", help="replace projects' copies of the KRX models with the current "
                                                      "ones (old copy kept as .bak)"))
    nsub.add_parser("klean", help="git pull the krx-lean clone klean runs from").set_defaults(func=cmd_update_klean)
    u = nsub.add_parser("all", help="klean, then LEAN (if not at the tested commit), then data; checks the models")
    update_data_args(u, func=cmd_update_all)
    u.add_argument("--after-pull", action="store_true", help=argparse.SUPPRESS)
    # `klean update data [--root R]` alone: the 0.0.9 command, = `klean update data` (options hidden from --help)
    s.add_argument("--root", help=argparse.SUPPRESS)
    s.add_argument("--env-file", default="~/.config/krx-lean.env", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_update)

    s = sub.add_parser("status", help="status data | lean | models | all")
    nsub = s.add_subparsers(dest="noun", required=True, metavar="<noun>")
    status_data_args(nsub.add_parser("data", help="KRX data range, securities, universe files, indices, market hours"))
    nsub.add_parser("lean", help="LEAN commit and build state").set_defaults(func=cmd_lean, lean_cmd="status")
    nsub.add_parser("models", help="which projects have krx-lean's current KRX models").set_defaults(
        func=cmd_models, models_cmd="status")
    nsub.add_parser("all", help="all three").set_defaults(func=cmd_status_all)

    create_project_args(sub.add_parser("create-project", help="create a project with the KRX models"))
    delete_project_args(sub.add_parser("delete-project", help="delete a project folder and its backtests"))

    s = sub.add_parser("backtest", help="run a backtest; results in <project>/backtests/<timestamp>/")
    s.add_argument("project")
    s.add_argument("--parameter", nargs=2, action="append", metavar=("KEY", "VALUE"),
                   help="algorithm parameter (get_parameter / GetParameter), repeatable")
    s.add_argument("--extra-config", nargs=2, action="append", metavar=("KEY", "VALUE"),
                   help="LEAN config key for this run (on top of `klean config`), repeatable")
    s.add_argument("--backtest-name", help="name for the run (results folder suffix)")
    s.add_argument("--output", help="results folder (default: <project>/backtests/<timestamp>[_<name>])")
    s.add_argument("--build-config", choices=["Release", "Debug"], default="Release", help="C# build configuration")
    s.add_argument("--detach", action="store_true", help="run in the background and return at once")
    s.add_argument("--timeout", type=float, default=0, metavar="SECONDS",
                   help="stop LEAN if the backtest runs longer (default: no limit)")
    s.set_defaults(func=cmd_backtest)

    s = sub.add_parser("optimize", help="grid search over parameters; results in <project>/optimizations/<timestamp>/")
    s.add_argument("project")
    s.add_argument("--parameter", nargs=4, action="append", metavar=("NAME", "MIN", "MAX", "STEP"),
                   help="parameter range, inclusive (repeatable); read it with get_parameter / GetParameter")
    s.add_argument("--target", default="Sharpe Ratio", help="statistic to optimize (default: Sharpe Ratio)")
    s.add_argument("--target-direction", choices=["max", "min"], default="max")
    s.add_argument("--constraint", action="append",
                   help="'STATISTIC OP VALUE', values as shown in the statistics (25 for 25%%), repeatable")
    s.add_argument("--max-concurrent-backtests", type=int, default=0, help="default: half the CPU cores")
    s.add_argument("--max-backtests", type=int, default=500, help="refuse larger grids (default: 500)")
    s.add_argument("--estimate", action="store_true", help="only count the backtests")
    s.add_argument("--extra-config", nargs=2, action="append", metavar=("KEY", "VALUE"))
    s.add_argument("--name", help="name for the optimization (folder suffix)")
    s.add_argument("--build-config", choices=["Release", "Debug"], default="Release")
    s.add_argument("--timeout", type=float, default=0, metavar="SECONDS",
                   help="stop each backtest that runs longer; it counts as a failed run (default: no limit)")
    s.set_defaults(func=cmd_optimize)

    s = sub.add_parser("report", help="LEAN's HTML report for a run (default: the workspace's latest run)")
    s.add_argument("run", nargs="?", help="project (its latest run), PROJECT/RUN or a results folder")
    s.add_argument("--report-destination", help="default: <run>/report.html")
    s.add_argument("--strategy-name", help="default: the project name")
    s.add_argument("--strategy-version")
    s.add_argument("--strategy-description", help="default: algorithm, parameters, run, data date, LEAN commit")
    s.add_argument("--overwrite", action="store_true", help="replace an existing report")
    s.add_argument("--css", help="CSS file overriding the report's styles")
    s.add_argument("--html", help="custom HTML template (LEAN's Report/template.html format)")
    s.add_argument("--pdf", action="store_true", help="also write a PDF (wkhtmltopdf or Chromium on the PATH)")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("research", help="JupyterLab with LEAN's QuantBook on the workspace's data (project's research.ipynb)")
    s.add_argument("project")
    s.add_argument("--port", type=int, default=0, help="port (default: a free one)")
    s.add_argument("--no-browser", action="store_true", help="don't open the browser")
    s.add_argument("--execute", metavar="NOTEBOOK", nargs="?", const="research.ipynb",
                   help="run the notebook without a browser; writes NOTEBOOK.executed.ipynb")
    s.add_argument("--timeout", type=int, default=600, help="seconds per cell with --execute")
    s.set_defaults(func=cmd_research)

    s = sub.add_parser("logs", help="show a run's algorithm log (default: the project's latest run)")
    s.add_argument("run", help="project, PROJECT/RUN (name or prefix) or a results folder")
    s.add_argument("--console", action="store_true", help="LEAN's full console output instead")
    s.add_argument("--tail", type=int, default=0, help="only the last N lines")
    s.set_defaults(func=cmd_logs)

    s = sub.add_parser("compare", help="compare runs: statistics and equity curves")
    s.add_argument("runs", nargs="+", help="projects (latest run), PROJECT/RUN or results folders")
    s.add_argument("--all", action="store_true", help="all statistics, not just the main ones")
    s.set_defaults(func=cmd_compare)

    s = sub.add_parser("config", help="workspace settings (klean.json); other keys are LEAN config for every run")
    csub = s.add_subparsers(dest="config_cmd", required=True)
    csub.add_parser("list").set_defaults(func=cmd_config)
    c = csub.add_parser("get")
    c.add_argument("key")
    c.set_defaults(func=cmd_config)
    c = csub.add_parser("set")
    c.add_argument("key")
    c.add_argument("value")
    c.set_defaults(func=cmd_config)
    c = csub.add_parser("unset")
    c.add_argument("key")
    c.set_defaults(func=cmd_config)

    s = sub.add_parser("live", help="live paper trading on daily KRX data, in LEAN's live mode (deploy | run | status | stop)")
    lsub = s.add_subparsers(dest="live_cmd", required=True, metavar="<action>")
    l = lsub.add_parser("deploy", help="freeze a project's code, open a paper account, trade from the next trading day")
    l.add_argument("project")
    l.add_argument("--name", help="name for the deployment (folder suffix)")
    l.add_argument("--parameter", nargs=2, action="append", metavar=("KEY", "VALUE"), help="algorithm parameter, repeatable")
    l.add_argument("--from-run", metavar="RUN", help="take the parameters of this backtest (PROJECT/RUN)")
    l.add_argument("--cash", type=float, default=100_000_000, help="starting cash in won (default: 100,000,000)")
    l.add_argument("--commission-rate", type=float, default=0.00015, help="broker commission per side (default: 0.00015)")
    l.add_argument("--start", metavar="YYYY-MM-DD", help="first trading day (default: the one after the latest data); "
                   "an earlier day makes a BACKDATED deployment")
    l.add_argument("--broker", choices=["paper", "kis-paper", "kiwoom-paper"], default="paper",
                   help="paper: klean's paper broker (default); kis-paper: a Korea Investment 모의투자 (paper) "
                        "account (KIS_PAPER_* in ~/.config/krx-lean.env); kiwoom-paper: a Kiwoom 모의투자 account "
                        "(KIWOOM_PAPER_*); klean never trades real money")
    l.add_argument("--models-as-is", action="store_true",
                   help="deploy even if the project's krx_models copy isn't krx-lean's current one (edited on purpose)")
    l.set_defaults(func=cmd_live)
    l = lsub.add_parser("run", help="trade the new trading days (`klean update data` does this)")
    l.add_argument("project", nargs="?")
    l.add_argument("id", nargs="?")
    l.add_argument("--now", action="store_true",
                   help="KIS-PAPER, KIWOOM-PAPER: run outside the pre-open auction (market orders then fill at once)")
    l.set_defaults(func=cmd_live)
    l = lsub.add_parser("kis-check", help="check the KIS-PAPER (모의투자) credentials: token, account, one day's prices")
    l.add_argument("--code", default="005930", help="stock for the price check (default: 005930)")
    l.set_defaults(func=cmd_live)
    l = lsub.add_parser("kiwoom-check", help="check the KIWOOM-PAPER (모의투자) credentials: token, account, prices, orders")
    l.add_argument("--code", default="005930", help="stock for the price check (default: 005930)")
    l.add_argument("--order", action="store_true",
                   help="also send one 모의투자 order that can't fill (1 share, 25%% under the last close), read it "
                        "back and cancel it: checks klean reads Kiwoom's orders right (during Kiwoom's 모의투자 hours)")
    l.set_defaults(func=cmd_live)
    l = lsub.add_parser("status", help="deployments: state, days, equity, profit")
    l.add_argument("project", nargs="?")
    l.set_defaults(func=cmd_live)
    l = lsub.add_parser("stop", help="stop a deployment (its account and history stay)")
    l.add_argument("project")
    l.add_argument("id")
    l.set_defaults(func=cmd_live)

    s = sub.add_parser("schedule", help="the daily jobs in your crontab: data update, broker pre-open run (install | status | remove)")
    ssub = s.add_subparsers(dest="schedule_cmd", required=True, metavar="<action>")
    x = ssub.add_parser("install", help="add the jobs not scheduled yet, in your time zone (keeps lines you wrote)")
    x.add_argument("--no-data", action="store_true", help="leave out the daily data update")
    x.add_argument("--no-kis", action="store_true", help="leave out the pre-open run (KIS-PAPER, KIWOOM-PAPER)")
    x.set_defaults(func=cmd_schedule)
    ssub.add_parser("status", help="what's scheduled, next and last runs, whether cron runs").set_defaults(func=cmd_schedule)
    ssub.add_parser("remove", help="remove klean's lines for this workspace").set_defaults(func=cmd_schedule)

    s = sub.add_parser("doctor", help="check dotnet, the LEAN build, data and the Python env")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("gui", help="local web page (127.0.0.1 only): projects, runs, charts, compare, start backtests")
    s.add_argument("--port", type=int, default=0, help="port (default: a free one)")
    s.add_argument("--no-browser", action="store_true", help="don't open the browser")
    s.set_defaults(func=cmd_gui)

    # Hidden aliases: the klean <= 0.0.9 names (no help=, so --help doesn't list them).
    install_lean_args(sub.add_parser("install-lean"))
    install_python_args(sub.add_parser("install-python"))
    s = sub.add_parser("data")
    dsub = s.add_subparsers(dest="data_cmd", required=True)
    install_data_args(dsub.add_parser("install"))
    status_data_args(dsub.add_parser("status"))
    create_project_args(sub.add_parser("project-create"))       # lean's own name, and klean <= 0.0.9
    delete_project_args(sub.add_parser("project-delete"))
    s = sub.add_parser("create")                                  # klean 0.0.10
    create_project_args(s.add_subparsers(dest="noun", required=True).add_parser("project"))
    s = sub.add_parser("delete")
    delete_project_args(s.add_subparsers(dest="noun", required=True).add_parser("project"))
    s = sub.add_parser("lean")
    lsub = s.add_subparsers(dest="lean_cmd", required=True)
    lsub.add_parser("status").set_defaults(func=cmd_lean)
    update_lean_args(lsub.add_parser("update"))
    s = sub.add_parser("models")
    msub = s.add_subparsers(dest="models_cmd", required=True)
    msub.add_parser("status").set_defaults(func=cmd_models, models_cmd="status")
    update_models_args(msub.add_parser("update"))

    args = p.parse_args(argv)
    try:
        return args.func(args) or 0
    except KleanError as e:
        print(f"klean: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:            # `klean ... | head`, `| grep -q`: the reader stopped early
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
