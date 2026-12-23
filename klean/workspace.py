"""Workspace configuration (klean.json) and the environment klean needs: a LEAN source build,
the .NET SDK, and a CPython 3.11 environment for Python algorithms."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG_NAME = "klean.json"
# The LEAN commit krx-lean was tested with (see docs/dev/3-lean-build.md).
LEAN_COMMIT = "80e7843f645673bcbeaab963049f76f20f6785e1"
LEAN_REPO = "https://github.com/QuantConnect/Lean.git"
# LEAN's Python requirements at that commit (DockerfileLeanFoundation); enough for the KRX models.
PYTHON_PACKAGES = ["pandas==2.3.3", "numpy==1.26.4"]
# LEAN's own config files a KRX workspace needs (no vendor sample data).
LEAN_CONFIG_DIRS = ["market-hours", "symbol-properties"]
LEAN_OPTIONAL_FILES = ["alternative/interest-rate/usa/interest-rate.csv"]
# krx-lean repository root: klean lives in <repo>/klean/ and copies the KRX models from
# <repo>/examples/ (install from a clone: `pip install -e .`).
REPO_ROOT = Path(__file__).resolve().parents[1]


# klean's own settings in klean.json; any other `klean config` key is a LEAN config key.
WORKSPACE_KEYS = ("lean_root", "python_venv", "python_dll", "data_root", "market")
# A workspace holds one market's data: "krx" (krx_lean) or "usa" (usa_lean, US stocks and ETFs).
MARKETS = ("krx", "usa")
MARKET_NAMES = {"krx": "KRX", "usa": "US"}


class KleanError(Exception):
    pass


@dataclass
class Workspace:
    root: Path
    lean_root: str
    python_venv: str = ""
    python_dll: str = ""
    # the krx-lean data root last installed with `klean install data --root` (used by `klean update data`)
    data_root: str = ""
    # LEAN config keys applied to every backtest of this workspace (like the LEAN CLI's lean.json)
    lean_config: dict = field(default_factory=dict)
    market: str = "krx"

    @property
    def market_name(self) -> str:
        return MARKET_NAMES.get(self.market, self.market)

    @property
    def equity(self) -> Path:
        """The market's LEAN equity folder: data/equity/krx or data/equity/usa."""
        return self.data / "equity" / self.market

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def launcher_dir(self) -> Path:
        return Path(self.lean_root) / "Launcher" / "bin" / "Release"

    def save(self) -> None:
        d = asdict(self)
        d.pop("root")
        (self.root / CONFIG_NAME).write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, start: Path) -> "Workspace":
        """The workspace containing ``start`` (searching parent folders like git does)."""
        start = start.resolve()
        for d in (start, *start.parents):
            if (d / CONFIG_NAME).exists():
                cfg = json.loads((d / CONFIG_NAME).read_text(encoding="utf-8"))
                market = cfg.get("market") or guess_market(d / "data")
                if market not in MARKETS:
                    raise KleanError(f"{d / CONFIG_NAME}: unknown market {market!r} ({' or '.join(MARKETS)})")
                return cls(root=d, **{k: cfg.get(k, "") for k in WORKSPACE_KEYS if k != "market"},
                           lean_config=dict(cfg.get("lean_config") or {}), market=market)
        raise KleanError(f"no {CONFIG_NAME} in {start} or its parents: run `klean init` first")


def guess_market(data: Path) -> str:
    """For a klean.json written before klean 0.0.59 (no "market"): "usa" if the workspace holds
    usa_lean's data (its universe files; LEAN's own sample data has US daily files too) and no KRX
    data, else "krx"."""
    krx = data / "equity" / "krx" / "daily"
    usa = data / "equity" / "usa" / "universe"
    return "usa" if usa.is_dir() and any(usa.glob("*.zip")) and not (krx.is_dir() and any(krx.glob("*.zip"))) else "krx"


def dotnet() -> str:
    found = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    if not Path(found).exists():
        raise KleanError("dotnet not found. Install the .NET 10 SDK: "
                         "curl -sSL https://dot.net/v1/dotnet-install.sh | bash -s -- --channel 10.0 "
                         "(then add ~/.dotnet to PATH)")
    return found


def venv_python(venv: str) -> Path:
    return Path(venv) / "bin" / "python"


def site_packages(venv: str) -> str:
    out = subprocess.run([str(venv_python(venv)), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def find_python_dll(python: str) -> str:
    """Path of the shared libpython of ``python`` (what pythonnet loads)."""
    code = ("import sysconfig; print(sysconfig.get_config_var('LIBDIR') or ''); "
            "print(sysconfig.get_config_var('LDLIBRARY') or '')")
    libdir, ldlib = (subprocess.run([python, "-c", code], capture_output=True, text=True, check=True)
                     .stdout.strip().splitlines() + ["", ""])[:2]
    names = [ldlib, ldlib.replace(".a", ".so"), "libpython3.11.so", "libpython3.11.so.1.0", "libpython3.11.dylib"]
    for name in names:
        if name and (Path(libdir) / name).exists() and not name.endswith(".a"):
            return str(Path(libdir) / name)
    raise KleanError(f"no shared libpython3.11 next to {python} (looked in {libdir}); "
                     "install a CPython 3.11 built with --enable-shared, e.g. the libpython3.11 package")


def check(ws: Workspace | None) -> list[tuple[str, bool, str]]:
    """(item, ok, detail) for `klean doctor`."""
    rows = []
    try:
        d = dotnet()
        v = subprocess.run([d, "--list-sdks"], capture_output=True, text=True).stdout.strip().splitlines()
        rows.append(("dotnet SDK", any(s.startswith("10.") for s in v), ", ".join(s.split()[0] for s in v) or "none"))
    except KleanError as e:
        rows.append(("dotnet SDK", False, str(e)))
    if ws is None:
        rows.append(("workspace", False, f"no {CONFIG_NAME} (run `klean init`)"))
        return rows
    rows.append(("workspace", True, str(ws.root)))
    launcher = ws.launcher_dir / "QuantConnect.Lean.Launcher.dll"
    rows.append(("LEAN build", launcher.exists(), str(launcher)))
    rows.append(("market", True, f"{ws.market_name} ({ws.market})"))
    for name in LEAN_CONFIG_DIRS:
        rows.append((f"data/{name}", (ws.data / name).is_dir(), str(ws.data / name)))
    rows += usa_rows(ws) if ws.market == "usa" else krx_rows(ws)
    rows += python_rows(ws)
    return rows


def usa_rows(ws: Workspace) -> list[tuple[str, bool, str]]:
    """`klean doctor` lines for a US workspace (usa_lean's data)."""
    usa = ws.equity
    n = len(list((usa / "daily").glob("*.zip")))
    demo = (usa / "SYNTHETIC-DEMO-DATA.txt").exists()
    rows = [("US daily data", n > 0, f"{n} securities" + (" (SYNTHETIC DEMO DATA, not real)" if demo else "")
             if n else "none: `klean install data --root ~/usa-data` (after `usa-lean all`), or --demo")]
    maps = len(list((usa / "map_files").glob("*.csv")))
    rows.append(("US map files (renames)", maps > 0 or n == 0, f"{maps}"))
    coarse = sorted((usa / "fundamental" / "coarse").glob("*.csv"))
    rows.append(("US coarse universe", bool(coarse) or n == 0,
                 f"{len(coarse)} days ({coarse[0].stem} → {coarse[-1].stem})" if coarse else "none"))
    caps = sorted((usa / "universe").glob("*.zip"))
    if caps:
        with zipfile.ZipFile(caps[-1]) as z, z.open(z.namelist()[0]) as f:
            ok = b",country" in f.readline()
        rows.append(("US company countries", ok, "in the universe files (`company_reference.country_id`)" if ok else
                     "missing: the US templates hold only US companies and would find none; run `klean update data`"))
    rows.append(("US market caps (universe files)", True,
                 f"{len(caps)} days ({caps[0].stem} → {caps[-1].stem})" if caps else
                 "none: only the top-market-cap and value templates need them (`usa-lean sec`, then `klean update data`)"))
    bench = "demoe" if demo else "spy"
    has = (usa / "daily" / f"{bench}.zip").exists()
    rows.append((f"{bench.upper()} (benchmark)", has or n == 0, str(usa / "daily" / f"{bench}.zip") if has else
                 "missing: every US template uses it"))
    hourly = (usa / "hour" / f"{bench}.zip").exists()
    rows.append((f"{bench.upper()} hourly", hourly or n == 0, str(usa / "hour" / f"{bench}.zip") if hourly else
                 f'missing: set_benchmark("{bench.upper()}") reads it (`klean update data` downloads it)'))
    mhdb = ws.data / "market-hours" / "market-hours-database.json"
    ok = mhdb.exists() and "Equity-usa-[*]" in mhdb.read_text(encoding="utf-8")
    rows.append(("Equity-usa market hours", ok, "LEAN's own" if ok else f"missing in {mhdb} (`klean init` copies LEAN's)"))
    return rows


def krx_rows(ws: Workspace) -> list[tuple[str, bool, str]]:
    rows = []
    mhdb = ws.data / "market-hours" / "market-hours-database.json"
    has_krx = mhdb.exists() and "Equity-krx-[*]" in mhdb.read_text(encoding="utf-8")
    rows.append(("Equity-krx market hours", has_krx, "present" if has_krx else "run `klean install data`"))
    n = len(list((ws.data / "equity" / "krx" / "daily").glob("*.zip")))
    demo = (ws.data / "equity" / "krx" / "SYNTHETIC-DEMO-DATA.txt").exists()
    rows.append(("KRX daily data", n > 0, f"{n} securities" + (" (SYNTHETIC DEMO DATA, not real)" if demo else "")))
    k200 = ws.data / "index" / "krx" / "daily" / "kospi200.zip"
    rows.append(("KOSPI 200 index (benchmark)", k200.exists(),
                 str(k200) if k200.exists() else "missing: every template uses it; `krx-lean krx-index` "
                 "(needs a KRX key) + `klean install data`, or try `klean install data --demo` in a new workspace"))
    return rows


def python_rows(ws: Workspace) -> list[tuple[str, bool, str]]:
    rows = []
    if ws.python_venv:
        py = venv_python(ws.python_venv)
        ok = py.exists() and subprocess.run([str(py), "-c", "import sys, pandas, numpy; "
                                             "assert sys.version_info[:2] == (3, 11)"]).returncode == 0
        rows.append(("Python 3.11 env (pandas, numpy)", ok, ws.python_venv))
        rows.append(("libpython3.11", bool(ws.python_dll) and Path(ws.python_dll).exists(), ws.python_dll or "not set"))
    else:
        rows.append(("Python env", False, "not set (only needed for Python projects; `klean install python`)"))
    return rows


def run(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> None:
    print("$", " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})})
    if r.returncode:
        raise KleanError(f"command failed ({r.returncode}): {' '.join(cmd)}")


def git_commit(path: Path) -> str:
    """Commit of the git checkout at ``path`` (+ "-dirty" with uncommitted changes), or ""."""
    try:
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(path), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True).stdout.strip()
        return head + ("-dirty" if dirty else "")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""
