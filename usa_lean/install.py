"""Copy the built US data (``lean/equity/usa``) into a LEAN ``Data/`` folder.

LEAN already has everything else US equities need (market hours with holidays, symbol
properties, fees), so only the data is copied. The target's ``daily``, ``map_files``,
``factor_files``, ``fundamental/coarse`` and ``universe`` folders are made to match the build exactly: files
the build doesn't have are removed there, because a stale map file (LEAN's own sample data, or a
security an earlier build had) would make LEAN resolve a ticker to the wrong security.
"""

from __future__ import annotations

import logging
from pathlib import Path

from krx_lean.lean_install import sync_tree

log = logging.getLogger(__name__)

MIRRORED = ("daily", "map_files", "factor_files", "fundamental/coarse", "universe")


def install(root: Path, lean_data: Path) -> dict:
    src = root / "lean" / "equity" / "usa"
    if not (src / "daily").is_dir():
        raise SystemExit(f"{src} not found: run `usa-lean build` first")
    if not (lean_data / "market-hours" / "market-hours-database.json").exists():
        raise SystemExit(f"{lean_data} doesn't look like a LEAN Data folder (no market-hours)")
    dst = lean_data / "equity" / "usa"
    copied, same = sync_tree(src, dst)
    removed = 0
    for sub in MIRRORED:
        built = {p.relative_to(src / sub) for p in (src / sub).rglob("*") if p.is_file()} if (src / sub).is_dir() else set()
        if not (dst / sub).is_dir():
            continue
        for p in sorted((dst / sub).rglob("*")):
            if p.is_file() and p.relative_to(dst / sub) not in built:
                p.unlink()
                removed += 1
    stats = {"copied": copied, "unchanged": same, "removed": removed,
             "securities": len(list((dst / "map_files").glob("*.csv")))}
    log.info("lean-install: %s -> %s: %s", src, dst, stats)
    return stats
