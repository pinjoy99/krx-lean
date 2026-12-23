"""`klean research`: Jupyter notebooks with LEAN's QuantBook on the workspace's data, like
`lean research` but without Docker.

LEAN's build already contains the research parts (``QuantConnect.Research.dll`` and
``start.py`` in ``Launcher/bin/Release``). ``start.py`` loads .NET into Python with clr-loader
and pythonnet and starts LEAN's handlers from ``./config.json``. klean therefore:

1. installs JupyterLab, ipykernel and clr-loader (the versions of LEAN's Docker image) into the
   workspace's Python 3.11 environment, once;
2. writes ``<workspace>/.klean/research/config.json`` (data folder = the workspace's ``data/``)
   and an IPython startup file that runs LEAN's own ``start.py`` from that folder, so every
   notebook kernel starts with LEAN loaded (``QuantBook``, ``Resolution``, ``Market``, ...);
3. starts JupyterLab on 127.0.0.1 in the project folder, so notebooks import the project's
   modules (``krx_models``) the same way the algorithm does.

The project's notebook is ``research.ipynb`` (the LEAN CLI's name); klean writes a starter one
if there is none. ``--execute`` runs a notebook without a browser (for scripts and tests).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from klean import projects, results
from klean.backtest import market_config, python_env
from klean.workspace import KleanError, Workspace, dotnet, git_commit, run, venv_python

# JupyterLab and clr-loader as in LEAN's DockerfileLeanFoundation / DockerfileJupyter at the tested
# commit; matplotlib as for `klean report`.
RESEARCH_PACKAGES = ["jupyterlab==4.5.1", "ipykernel", "clr-loader==0.2.9", "matplotlib==3.8.4",
                     # saves a file when you click away from it (the GUI's tabs replace JupyterLab's frame,
                     # which would otherwise drop edits made in the last 2 minutes): BSD-3, JupyterLab 4
                     "jupyterlab-autosave-on-focus-change==0.4.1"]
NOTEBOOK = "research.ipynb"
KERNEL_IDLE_SECONDS = 3600
STARTUP = "00-klean-lean.py"


def research_dir(ws: Workspace) -> Path:
    return ws.root / ".klean" / "research"


PACKAGES_CHECK = ("import jupyterlab, ipykernel, nbconvert, clr_loader, matplotlib, importlib.metadata as m; "
                  "m.version('jupyterlab-autosave-on-focus-change')")    # a JupyterLab extension: nothing to import


def ensure_packages(ws: Workspace, log=print) -> None:
    from klean import locks
    py = str(venv_python(ws.python_venv))
    if subprocess.run([py, "-c", PACKAGES_CHECK], capture_output=True).returncode:
        with locks.hold(Path(ws.python_venv) / ".klean-pip.lock", "installing JupyterLab",
                        on_wait=lambda h: log(f"klean: waiting for {locks.describe(h)} (another package install)")):
            if subprocess.run([py, "-c", PACKAGES_CHECK], capture_output=True).returncode:   # not done meanwhile
                log(f"klean: installing {' '.join(RESEARCH_PACKAGES)} into {ws.python_venv} (once, a few minutes)")
                run([py, "-m", "pip", "install", "-q", *RESEARCH_PACKAGES], env=python_env(ws))


def prepare(ws: Workspace) -> dict[str, str]:
    """Write the LEAN config and the IPython startup file; return the environment for Jupyter."""
    env = python_env(ws)                    # also checks that the workspace has a Python env
    start = ws.launcher_dir / "start.py"
    if not (start.exists() and (ws.launcher_dir / "QuantConnect.Research.dll").exists()):
        raise KleanError(f"LEAN's research files aren't in {ws.launcher_dir}: rebuild LEAN "
                         "(`klean update lean`)")
    folder = research_dir(ws)
    startup = folder / "ipython" / "profile_default" / "startup"
    startup.mkdir(parents=True, exist_ok=True)
    # krx_models.py for projects without their own copy (C# projects); the project's copy comes first
    (folder / "lib").mkdir(exist_ok=True)
    shutil.copy(projects.PY_MODELS, folder / "lib" / "krx_models.py")
    shutil.copy(projects.USA_PY_MODELS, folder / "lib" / "usa_models.py")
    (folder / "config.json").write_text(json.dumps({
        "data-folder": f"{ws.data}/",
        "composer-dll-directory": f"{ws.launcher_dir}/",
        "algorithm-language": "Python",
        "messaging-handler": "QuantConnect.Messaging.Messaging",
        "job-queue-handler": "QuantConnect.Queues.JobQueue",
        "api-handler": "QuantConnect.Api.Api",
        # LEAN's trace lines go to <workspace>/.klean/research/log.txt instead of every cell's output
        "log-handler": "QuantConnect.Logging.FileLogHandler",
        "object-store-root": f"{ws.root / 'storage'}",      # one object store per workspace, like the LEAN CLI
        **{k: v for k, v in market_config(ws).items() if k == "fundamental-data-provider"},
        **ws.lean_config}, indent=2) + "\n", encoding="utf-8")
    banner = f"*** {results.DEMO_BANNER} ***" if results.is_demo_data(ws) else ""
    (startup / STARTUP).write_text(STARTUP_TEMPLATE.format(
        bin=str(ws.launcher_dir), start=str(start), config_dir=str(folder), lib=str(folder / "lib"),
        config=str(folder / "config.json"),
        data=str(ws.data),
        lean=(git_commit(Path(ws.lean_root)) or "?")[:7], banner=banner), encoding="utf-8")
    return {**env, "DOTNET_ROOT": str(Path(dotnet()).resolve().parent),
            "IPYTHONDIR": str(folder / "ipython"), "PYTHONNOUSERSITE": "1"}


STARTUP_TEMPLATE = '''# klean research: loads LEAN into every notebook kernel (generated by klean; edits are overwritten).
import os as _os
import sys as _sys

_sys.path.insert(1, {bin!r})
_sys.path.append({lib!r})           # krx_models.py / usa_models.py if the project has none
_here = _os.getcwd()
_os.chdir({config_dir!r})          # LEAN reads ./config.json: the workspace's data folder
try:
    _g = globals()
    _g["__file__"] = {start!r}
    exec(compile(open({start!r}, encoding="utf-8").read(), {start!r}, "exec"), _g)
finally:
    _os.chdir(_here)
    globals().pop("__file__", None)
# QuantBook() calls Config.Reset(), which re-reads config.json from the current folder (the project):
# point LEAN at klean's file by its absolute path instead.
Config.SetConfigurationFile({config!r})
Config.Reset()
if {banner!r}:
    print({banner!r})
print("klean research: LEAN {lean} loaded; QuantBook() reads {data}")
'''


def notebook_template(demo: bool) -> dict:
    code = "D00010" if demo else "005930"
    name = "the synthetic demo stock D00010" if demo else "Samsung Electronics (005930)"
    cells = [
        ("markdown", "# Research\n\n"
         + ("**SYNTHETIC DEMO DATA: made-up prices, not real market data.**\n\n" if demo else "")
         + "LEAN is already loaded in this notebook (by `klean research`): `QuantBook` gives history from "
           "the workspace's KRX data, and `krx_models.py` from this project is importable.\n\n"
           "Note: `from AlgorithmImports import *` (done for you) replaces Python's `time` module with "
           "`datetime.time`; use `import time as time_module` if you need it."),
        ("code", "qb = QuantBook()\n"
                 "qb.set_time_zone(\"Asia/Seoul\")\n"
                 "from krx_models import KrxBoards, load_index\n"
                 "boards = KrxBoards.load()\n"
                 "print(len(boards), \"securities\")"),
        ("markdown", f"## Daily history of {name}\n\nPrices are adjusted for splits and dividends "
                     "(LEAN's default); add `data_normalization_mode=DataNormalizationMode.RAW` for exchange prices."),
        ("code", f"symbol = qb.add_equity(\"{code}\", Resolution.DAILY, Market.KRX).symbol\n"
                 "history = qb.history(symbol, datetime(2020, 1, 1), datetime(2025, 12, 31), Resolution.DAILY)\n"
                 "close = history.loc[symbol][\"close\"]\n"
                 "close.tail()"),
        ("code", "sma = qb.indicator(SimpleMovingAverage(60), symbol, datetime(2020, 1, 1), datetime(2025, 12, 31),\n"
                 "                    Resolution.DAILY)\n"
                 "ax = close.plot(figsize=(10, 4), title=\"close and 60-day average\", label=\"close\")\n"
                 "sma[\"current\"].plot(ax=ax, label=\"60-day average\")\n"
                 "ax.legend();"),
        ("markdown", "## Against the KOSPI 200\n\nIndex levels come from `data/index/krx/daily/kospi200.zip` "
                     "(`load_index` in `krx_models.py`)."),
        ("code", "import pandas as pd\n"
                 "dates, levels = load_index(\"kospi200\")\n"
                 "kospi200 = pd.Series(levels, index=pd.to_datetime(dates))\n"
                 "both = pd.DataFrame({\"stock\": close.groupby(close.index.date).last(), \"KOSPI 200\": kospi200}).dropna()\n"
                 "(both / both.iloc[0]).plot(figsize=(10, 4), title=\"growth of 1 won\");"),
    ]
    return {"cells": [{"cell_type": t, "id": f"klean-{i}", "metadata": {}, "source": s,
                       **({"execution_count": None, "outputs": []} if t == "code" else {})}
                      for i, (t, s) in enumerate(cells, 1)],
            "metadata": {"kernelspec": {"display_name": "Python 3 (LEAN, klean)", "language": "python",
                                        "name": "python3"},
                         "language_info": {"name": "python"}},
            "nbformat": 4, "nbformat_minor": 5}


def usa_notebook_template(demo: bool) -> dict:
    ticker, bench = ("DEMO1", "DEMOE") if demo else ("AAPL", "SPY")
    cells = [
        ("markdown", "# Research\n\n"
         + ("**SYNTHETIC DEMO DATA: made-up prices, not real market data.**\n\n" if demo else "")
         + "LEAN is already loaded in this notebook (by `klean research`): `QuantBook` gives history from "
           "the workspace's US data (usa_lean), and fundamentals are LEAN's own (`qb.universe_history`).\n\n"
           "Note: `from AlgorithmImports import *` (done for you) replaces Python's `time` module with "
           "`datetime.time`; use `import time as time_module` if you need it."),
        ("code", "qb = QuantBook()\n"
                 f"symbol = qb.add_equity(\"{ticker}\", Resolution.DAILY).symbol\n"
                 f"bench = qb.add_equity(\"{bench}\", Resolution.DAILY).symbol\n"
                 "history = qb.history([symbol, bench], datetime(2020, 1, 1), datetime(2025, 12, 31), Resolution.DAILY)\n"
                 "close = history[\"close\"].unstack(level=0)\n"
                 "close.tail()"),
        ("markdown", f"## {ticker} against {bench}\n\nPrices are adjusted for splits and dividends (LEAN's "
                     "default); add `data_normalization_mode=DataNormalizationMode.RAW` for exchange prices."),
        ("code", "(close / close.iloc[0]).plot(figsize=(10, 4), title=\"growth of 1 dollar\");"),
        ("markdown", "## Market caps\n\nMarket cap = close x SEC shares outstanding (0 for ETFs and funds); "
                     "`f.valuation_ratios`, `f.financial_statements` ... work as in a strategy."),
        ("code", "import pandas as pd\n"
                 "day = close.index[-1]\n"
                 "universe = qb.add_universe(lambda fundamental: [f.symbol for f in fundamental])\n"
                 "days = qb.universe_history(universe, day - timedelta(5), day + timedelta(1))\n"
                 "known = [f for f in list(days)[-1] if f.market_cap > 0]\n"
                 "top = sorted(known, key=lambda f: f.market_cap, reverse=True)[:10]\n"
                 "pd.DataFrame([(f.symbol.value, f.market_cap / 1e9, f.valuation_ratios.pe_ratio) for f in top],\n"
                 "             columns=[\"ticker\", \"market cap, $bn\", \"P/E\"])"),
    ]
    nb = notebook_template(demo)
    nb["cells"] = [{"cell_type": t, "id": f"klean-{i}", "metadata": {}, "source": src,
                    **({"execution_count": None, "outputs": []} if t == "code" else {})}
                   for i, (t, src) in enumerate(cells, 1)]
    return nb


def ensure_notebook(ws: Workspace, project: Path, name: str = NOTEBOOK) -> Path:
    nb = project / name
    if not nb.exists():
        template = usa_notebook_template if ws.market == "usa" else notebook_template
        nb.write_text(json.dumps(template(results.is_demo_data(ws)), indent=1) + "\n", encoding="utf-8")
    return nb


# ---------------------------------------------------------------- one JupyterLab layout per project
#
# JupyterLab keeps layouts ("workspaces": open files, tabs, splits) in one folder per server. klean
# keeps each project's in the project, <project>/.jupyter/layout.json, with file paths relative
# to the project: it travels with the project (copy, rename, delete, another klean workspace) and
# is hidden, so run snapshots and live deployments leave it out. klean loads it into JupyterLab
# (`open_layout`) when the project opens and saves it back (`save_layout`) when switching
# projects, every minute and when JupyterLab stops.

LAYOUT_DIR = ".jupyter"
LAYOUT_FILE = "layout.json"


def layout_path(project: Path) -> Path:
    return project / LAYOUT_DIR / LAYOUT_FILE


def space_id(prefix: str) -> str:
    """JupyterLab's name for a project's layout: by the project's path from the server's root
    ("" when the server's root is the project, `klean research P`)."""
    return "klean-p-" + re.sub(r"[^A-Za-z0-9_-]+", "-", prefix).strip("-") if prefix else "klean-solo"


def default_layout(project: Path) -> dict:
    """The strategy file and research.ipynb side by side (paths relative to the project)."""
    code, notebook = projects.main_file(project).name, NOTEBOOK
    return {
        "layout-restorer:data": {
            "main": {"dock": {"type": "split-area", "orientation": "horizontal", "sizes": [0.45, 0.55], "children": [
                {"type": "tab-area", "currentIndex": 0, "widgets": [f"editor:{code}"]},
                {"type": "tab-area", "currentIndex": 0, "widgets": [f"notebook:{notebook}"]}]},
                "current": f"notebook:{notebook}"},
            "left": {"collapsed": True, "visible": True, "widgets": ["filebrowser"]},
            "right": {"collapsed": True, "visible": True, "widgets": []},
            "relativeSizes": [0, 1, 0], "top": {"simpleVisibility": True}},
        f"editor:{code}": {"data": {"path": code, "factory": "Editor"}},
        f"notebook:{notebook}": {"data": {"path": notebook, "factory": "Notebook"}},
        "file-browser-filebrowser:cwd": {"path": ""}}


def _file_widgets(data: dict) -> dict[str, str]:
    """Widget id -> file path, for the layout's open files."""
    return {k: v["data"]["path"] for k, v in data.items()
            if isinstance(v, dict) and isinstance(v.get("data"), dict) and isinstance(v["data"].get("path"), str)
            and ":" in k}


def _dock_ids(node) -> list[str]:
    if not isinstance(node, dict):
        return []
    if node.get("type") == "tab-area":
        return list(node.get("widgets", []))
    return [i for child in node.get("children", []) for i in _dock_ids(child)]


def _map_dock(node, rename: dict[str, str | None]):
    """The dock tree with widget ids renamed; ids mapped to None are dropped, and so are areas left empty."""
    if not isinstance(node, dict):
        return None
    if node.get("type") == "tab-area":
        old = node.get("widgets", [])
        current = old[node.get("currentIndex", 0)] if 0 <= node.get("currentIndex", 0) < len(old) else None
        widgets = [rename.get(w, w) for w in old if rename.get(w, w) is not None]
        if not widgets:
            return None
        new_current = rename.get(current, current) if current else None
        return {**node, "widgets": widgets,
                "currentIndex": widgets.index(new_current) if new_current in widgets else 0}
    children = node.get("children", [])
    sizes = node.get("sizes") or [1] * len(children)
    kept = [(m, s) for m, s in ((_map_dock(c, rename), s) for c, s in zip(children, sizes)) if m is not None]
    if not kept:
        return None
    if len(kept) == 1:
        return kept[0][0]
    total = sum(s for _, s in kept) or 1
    return {**node, "children": [c for c, _ in kept], "sizes": [s / total for _, s in kept]}


def _move(data: dict, path_map) -> dict:
    """The layout with every open file's path changed by ``path_map(path, folder=False)`` (None:
    close that file); also the file browser's folder."""
    data = json.loads(json.dumps(data))
    rename: dict[str, str | None] = {}
    for wid, path in _file_widgets(data).items():
        new = path_map(path)
        entry = data.pop(wid)
        if new is None:
            rename[wid] = None
            continue
        kind = wid.split(":", 1)[0]
        rename[wid] = f"{kind}:{new}"
        entry["data"]["path"] = new
        data[rename[wid]] = entry
    restorer = data.get("layout-restorer:data", {})
    main = restorer.get("main") or {}
    if "dock" in main:
        main["dock"] = _map_dock(main["dock"], rename)
        if main["dock"] is None:
            main.pop("dock")
    if main.get("current") in rename:
        main["current"] = rename[main["current"]]
        if main["current"] is None:
            main.pop("current")
    cwd = data.get("file-browser-filebrowser:cwd")
    if isinstance(cwd, dict) and isinstance(cwd.get("path"), str):
        cwd["path"] = path_map(cwd["path"], folder=True)
    return data


def to_server(data: dict, prefix: str, project: Path) -> dict:
    """A project's saved layout -> JupyterLab's paths (from the server's root); files that no
    longer exist are left out."""
    def path_map(path: str, folder: bool = False):
        if not folder and not (project / path).is_file():
            return None
        return "/".join(p for p in (prefix, path) if p)
    return _move(data, path_map)


def from_server(data: dict, prefix: str) -> dict:
    """JupyterLab's layout -> paths relative to the project; files outside the project are left out."""
    head = prefix + "/" if prefix else ""

    def path_map(path: str, folder: bool = False):
        if not prefix:
            return path
        if folder and path == prefix:
            return ""
        return path[len(head):] if path.startswith(head) else ("" if folder else None)
    return _move(data, path_map)


def _lab(port: int, token: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"token {token}", "Content-Type": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:   # local: no proxy
        text = r.read()
    return json.loads(text) if text else None


def open_layout(port: int, token: str, prefix: str, project: Path, reset: bool = False) -> str:
    """Load the project's layout (or the two-file one) into JupyterLab; returns its address."""
    saved = None
    if not reset and layout_path(project).is_file():
        try:
            saved = json.loads(layout_path(project).read_text(encoding="utf-8"))
        except ValueError:
            saved = None
    data = to_server(saved, prefix, project) if isinstance(saved, dict) else None
    if not data or not _dock_ids((data.get("layout-restorer:data", {}).get("main") or {}).get("dock")):
        data = to_server(default_layout(project), prefix, project)
    space = space_id(prefix)
    _lab(port, token, "PUT", f"/lab/api/workspaces/{space}", {"data": data, "metadata": {"id": space}})
    if reset:
        save_layout(port, token, prefix, project)
    return f"http://127.0.0.1:{port}/lab/workspaces/{space}?token={token}"


def save_layout(port: int, token: str, prefix: str, project: Path) -> bool:
    """Write JupyterLab's current layout of the project into the project (only if it changed)."""
    if not project.is_dir():
        return False
    got = _lab(port, token, "GET", f"/lab/api/workspaces/{space_id(prefix)}") or {}
    data = got.get("data")
    if not isinstance(data, dict) or not data:
        return False
    text = json.dumps(from_server(data, prefix), indent=1, sort_keys=True) + "\n"
    path = layout_path(project)
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# klean: JupyterLab layout, not part of the strategy\n*\n", encoding="utf-8")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return True


def project_kernels(port: int, token: str, prefix: str) -> list[dict]:
    """The running notebook sessions (kernels) of one project's notebooks."""
    head = prefix + "/" if prefix else ""
    return [s for s in _lab(port, token, "GET", "/api/sessions") or [] if str(s.get("path", "")).startswith(head)]


def shutdown_kernels(port: int, token: str, prefix: str) -> int:
    sessions = project_kernels(port, token, prefix)
    for s in sessions:
        _lab(port, token, "DELETE", f"/api/sessions/{s['id']}")
    return len(sessions)


def free_port(prefer: int = 0) -> int:
    """`prefer` if it's free (so an SSH tunnel command can name it in advance), else any free port."""
    for want in ((prefer, 0) if prefer else (0,)):
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", want))
                return s.getsockname()[1]
        except OSError:
            continue
    raise KleanError("no free port")


def jupyter_command(ws: Workspace, root: Path, port: int, token: str, frame_ancestors: str = "") -> list[str]:
    py = str(venv_python(ws.python_venv))
    cmd = [py, "-m", "jupyter", "lab", "--no-browser", "--ip=127.0.0.1", f"--port={port}",
           f"--ServerApp.root_dir={root}", f"--IdentityProvider.token={token}",
           "--ServerApp.port_retries=0",
           # no "news" / "new version" pop-ups (and no calls to jupyter.org): a local tool
           "--LabApp.news_url=None", "--LabApp.check_for_updates_class=jupyterlab.NeverCheckForUpdate",
           # layouts of this klean workspace only (each project's own is kept in the project, see open_layout)
           f"--LabApp.workspaces_dir={research_dir(ws) / 'lab-workspaces'}",
           # a kernel holds LEAN in memory: stop one that has been idle for an hour with no notebook
           # open on it (closing a tab doesn't stop its kernel); open notebooks keep theirs
           f"--MappingKernelManager.cull_idle_timeout={KERNEL_IDLE_SECONDS}",
           "--MappingKernelManager.cull_interval=300", "--MappingKernelManager.cull_connected=False"]
    if frame_ancestors:   # `klean gui` shows JupyterLab in its page (another port on 127.0.0.1)
        csp = f"frame-ancestors 'self' {frame_ancestors}"
        cmd.append("--ServerApp.tornado_settings=" + json.dumps({"headers": {"Content-Security-Policy": csp}}))
    if hasattr(os, "geteuid") and os.geteuid() == 0:     # containers, some WSL setups
        cmd.append("--allow-root")
    return cmd


def start(ws: Workspace, project: Path, port: int = 0, log=print, output=None) -> tuple[subprocess.Popen, int, str]:
    """Start JupyterLab for the project (its folder is the server's root); returns (process, port, token)."""
    ensure_packages(ws, log)
    env = prepare(ws)
    ensure_notebook(ws, project)
    port = port or free_port()
    token = secrets.token_urlsafe(24)
    cmd = jupyter_command(ws, project, port, token)
    return subprocess.Popen(cmd, cwd=project, env={**os.environ, **env}, stdout=output, stderr=output), port, token


def wait_ready(proc: subprocess.Popen, port: int, token: str, seconds: float = 120) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline and proc.poll() is None:
        try:
            _lab(port, token, "GET", "/api/status")
            return True
        except OSError:
            time.sleep(0.5)
    return False


def start_workspace_server(ws: Workspace, frame_ancestors: str, output=None,
                           prefer_port: int = 0) -> tuple[subprocess.Popen, int, str]:
    """JupyterLab over the whole workspace for `klean gui` (packages must be installed already).
    Notebooks run in their own folder, so a project's notebook imports that project's modules.
    Returns (process, port, token)."""
    env = prepare(ws)
    port, token = free_port(prefer_port), secrets.token_urlsafe(24)
    cmd = jupyter_command(ws, ws.root, port, token, frame_ancestors)
    return subprocess.Popen(cmd, cwd=ws.root, env={**os.environ, **env}, stdout=output, stderr=output), port, token


def packages_installed(ws: Workspace) -> bool:
    py = str(venv_python(ws.python_venv))
    return subprocess.run([py, "-c", PACKAGES_CHECK], capture_output=True).returncode == 0


def launch(ws: Workspace, project: Path, port: int = 0, open_browser: bool = True, log=print) -> int:
    """JupyterLab for one project, opened on the project's own layout, which is saved back every
    minute and when it stops."""
    proc, port, token = start(ws, project, port, log)
    if results.is_demo_data(ws):
        log(f"*** {results.DEMO_BANNER} ***")
    url = f"http://127.0.0.1:{port}/lab/workspaces/{space_id('')}?token={token}"
    log(f"klean research: JupyterLab for {project.name}\n  {url}\n(Ctrl+C to stop)")
    stop = threading.Event()

    def save():
        try:
            save_layout(port, token, "", project)
        except (OSError, ValueError):
            pass

    def run():
        if not wait_ready(proc, port, token):
            return
        try:
            open_layout(port, token, "", project)
        except (OSError, ValueError) as e:
            log(f"klean research: couldn't load the project's layout ({e}); opening the default one")
        if open_browser:
            from klean.gui import open_page
            open_page(url)
        while not stop.wait(60):
            save()
    threading.Thread(target=run, daemon=True).start()
    try:
        return proc.wait()
    except KeyboardInterrupt:
        stop.set()
        save()
        proc.terminate()
        proc.wait()
        return 0


def execute(ws: Workspace, project: Path, notebook: str = NOTEBOOK, timeout: int = 600, log=print) -> Path:
    """Run a notebook without a browser; the executed copy is written next to it."""
    ensure_packages(ws, log)
    env = prepare(ws)
    nb = project / notebook if not Path(notebook).is_absolute() else Path(notebook)
    if notebook == NOTEBOOK:
        ensure_notebook(ws, project)
    if not nb.exists():
        raise KleanError(f"{nb} not found")
    out = nb.with_name(nb.stem + ".executed.ipynb")
    py = str(venv_python(ws.python_venv))
    cmd = [py, "-m", "jupyter", "nbconvert", "--to", "notebook", "--execute", str(nb), "--output", out.name,
           f"--ExecutePreprocessor.timeout={timeout}"]
    log(f"klean research: running {nb.name} -> {out.name}")
    r = subprocess.run(cmd, cwd=project, env={**os.environ, **env}, capture_output=True, text=True)
    if r.returncode:
        raise KleanError(f"the notebook failed:\n{(r.stderr or r.stdout)[-3000:]}")
    return out
