"""Browser check of `klean gui` on a workspace with runs (the one tests/e2e-demo.sh leaves).

    python tests/gui-browser.py WORKSPACE [SCREENSHOT_DIR]

Needs `pip install playwright` and a Chromium for it (`python -m playwright install chromium`,
or KLEAN_CHROMIUM=/path/to/chromium). Opens every page in light and dark mode and fails on a
browser console error, a missing chart, or an interaction that doesn't work: chart zoom and
legend, log scale, compare from the project page, and a backtest started from the page.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

# the repository, not tests/klean/ (this script's folder comes first on sys.path)
sys.path[0] = str(Path(__file__).resolve().parents[1])

WS = Path(sys.argv[1]).resolve()
SHOTS = Path(sys.argv[2] if len(sys.argv) > 2 else WS / "gui-shots")
SHOTS.mkdir(parents=True, exist_ok=True)


def start_gui() -> str:
    """`klean gui` in a thread of this process, on a free port with a known token: a startup
    error shows up here with its traceback."""
    import socket
    import threading
    import traceback
    import urllib.request

    from klean import gui
    from klean.workspace import Workspace

    global JOBS
    JOBS = gui.Jobs()                  # its JupyterLab is stopped at the end, as `klean gui` does

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "browser-check"
    failed: list[str] = []

    def run():
        try:
            server = gui.LocalServer(("127.0.0.1", port), gui.make_handler(Workspace.load(WS), token, JOBS))
            server.serve_forever()
        except BaseException:          # noqa: BLE001 - reported below
            failed.append(traceback.format_exc())

    threading.Thread(target=run, daemon=True).start()
    url = f"http://127.0.0.1:{port}/?token={token}"
    deadline, last_error = time.time() + 30, None
    while time.time() < deadline and not failed:
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return url
        except OSError as e:
            last_error = e
            time.sleep(0.3)
    print(f"last error: {last_error!r}", file=sys.stderr)
    if not failed:                    # hanging somewhere: show where every thread is
        import faulthandler
        faulthandler.dump_traceback(all_threads=True)
    raise SystemExit("klean gui didn't start:\n" + ("".join(failed) or f"no answer from {url} in 30 s"))


def aborted_by_navigation(message) -> bool:
    """JupyterLab (in the Research frame) logs its requests in progress as errors when the page
    moves on, e.g. to another dashboard while a file is still opening: harmless, not klean's."""
    return "Failed to fetch" in message.text and "/static/lab/" in (message.location or {}).get("url", "")


def check(page: Page, errors: list[str], name: str, hash_: str, charts: int) -> None:
    page.goto(BASE + hash_)
    try:
        expect(page.locator("h1").first).to_be_visible(timeout=20_000)
    except AssertionError:
        raise SystemExit(f"{name}: page didn't render; browser errors: {errors}") from None
    expect(page.locator(".uplot")).to_have_count(charts)
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)
    if errors:
        raise SystemExit(f"{name}: browser errors: {errors}")
    print(f"ok  {name}")


JOBS = None
BASE = start_gui()
with sync_playwright() as pw:
    exe = os.environ.get("KLEAN_CHROMIUM")
    browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
    for scheme in ("light", "dark"):
        page = browser.new_page(viewport={"width": 1300, "height": 900}, color_scheme=scheme)
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))

        # Workspace dashboard: projects on the left, data / setup / settings on the right
        check(page, errors, f"{scheme}-workspace", "#/", 0)
        expect(page.locator("#demobar")).to_be_visible()             # the demo workspace says so
        expect(page.locator(".col-right h2", has_text="Setup check")).to_be_visible()

        # Backtest dashboard from the project's "last backtest" cell: the latest run on the right
        row = page.locator("table.runs tr", has=page.locator("a.projlink", has_text=re.compile("^Cs$")))
        row.locator("a[href*='?run=']").click()
        expect(page.locator(".dashhead h1")).to_contain_text("Cs")
        expect(page.locator("#bt-right .uplot")).to_have_count(2)
        expect(page.locator("#bt-left tr.sel")).to_have_count(1)
        check(page, errors, f"{scheme}-backtest", "#" + page.url.split("#", 1)[1], 2)

        # choosing another run redraws only the right column (the form keeps what was typed)
        page.locator("#bname").fill("kept")
        first_title = page.locator("#bt-right .runtitle").inner_text()
        page.locator("#bt-left tr[data-ref] a").nth(1).click()
        expect(page.locator("#bt-right .runtitle")).not_to_have_text(first_title)
        expect(page.locator("#bname")).to_have_value("kept")
        expect(page.locator("#bt-left tr.sel")).to_have_count(1)

        # the run's charts: legend follows the cursor, zoom, log scale; its tabs
        eq = page.locator("#eq .u-over")
        legend_date = page.locator("#eq .u-legend .u-series").first.locator(".u-value")
        last = legend_date.inner_text()
        box = eq.bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.25, box["y"] + box["height"] / 2)
        expect(legend_date).not_to_have_text(last)                    # the cursor's date
        x_range = "() => { const x = document.getElementById('eq').uplot.scales.x; return x.max - x.min; }"
        before = page.evaluate(x_range)
        page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + 20)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.45, box["y"] + 20, steps=5)
        page.mouse.up()
        page.wait_for_function(f"({x_range})() < {before} * 0.5")       # zoomed in
        page.locator("#eq .chartopt input").check()                   # log scale redraws
        expect(page.locator("#eq .uplot")).to_have_count(1)
        for tab in ("Orders", "Log", "Code", "Run record", "Statistics"):
            page.locator("#bt-right .tabs a", has_text=tab).click()
        print(f"ok  {scheme}-run interactions")

        # compare: tick two runs, the comparison takes the right column
        boxes = page.locator("#bt-left input[type=checkbox]")
        boxes.nth(0).check()
        boxes.nth(1).check()
        page.get_by_role("button", name="Compare selected").click()
        expect(page.locator("#bt-right .runtitle")).to_contain_text("Comparison of 2 runs")
        expect(page.locator("#bt-right .uplot")).to_have_count(1)
        print(f"ok  {scheme}-compare in the right column")

        # an optimization from the left column
        page.locator("#bt-left tr[data-opt] a").first.click()
        expect(page.locator("#bt-right .runtitle")).to_contain_text("Optimization")
        expect(page.locator("#bt-right .uplot")).to_have_count(1)
        page.screenshot(path=str(SHOTS / f"{scheme}-optimization.png"), full_page=True)
        print(f"ok  {scheme}-optimization in the right column")

        # the top bar's tabs: this project's Live dashboard
        expect(page.locator("#nav-tabs a.on")).to_have_text("Backtest")
        page.locator("#nav-tabs a", has_text="Live").click()
        expect(page.locator(".dashhead")).to_contain_text("Live")
        expect(page.locator("#nav-tabs a.on")).to_have_text("Live")
        page.screenshot(path=str(SHOTS / f"{scheme}-live-nav.png"))
        if errors:
            raise SystemExit(f"{scheme}: browser errors: {errors}")
        page.close()

    # old addresses (bookmarks, earlier versions) lead to the new dashboards
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    some_run = sorted((WS / "Cs" / "backtests").iterdir())[0].name
    page.goto(BASE + f"#/run/Cs/{some_run}")
    expect(page.locator("#bt-right .runtitle")).to_contain_text(some_run)
    page.goto(BASE + "#/project/Cs")
    expect(page.locator("#bt-left")).to_be_visible()
    print("ok  old addresses")
    page.close()

    # Research: the workspace's JupyterLab inside the page, the project's notebook on the LEAN kernel
    # (a context: a second tab in the same browser profile joins it below)
    page = browser.new_context(viewport={"width": 1400, "height": 950}).new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and not aborted_by_navigation(m) else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE + "#/")
    page.locator("a.projlink", has_text=re.compile("^Py$")).click()
    expect(page.locator("#nav-tabs a.on")).to_have_text("Research")             # top bar: this project's dashboards
    expect(page.locator("#nav-project")).to_have_value("Py")
    expect(page.locator("iframe.lab")).to_be_visible(timeout=300_000)    # may install JupyterLab first
    lab = page.frame_locator("iframe.lab")
    # the project's saved layout may have another file in front (a reused workspace): the notebook's tab
    lab.locator(".lm-DockPanel-tabBar .lm-TabBar-tabLabel", has_text="research.ipynb").click(timeout=120_000)
    expect(lab.locator(".jp-Notebook")).to_be_visible(timeout=120_000)
    # wait until the kernel (with LEAN loaded) is idle: a keypress sent earlier can be lost
    expect(lab.get_by_text(re.compile(r"\| Idle"))).to_be_visible(timeout=180_000)
    output = lab.locator(".jp-OutputArea-output").first
    for attempt in range(3):
        lab.locator(".jp-CodeCell .cm-content").first.click()
        if attempt == 0:
            page.keyboard.press("Shift+Enter")
        else:                          # the toolbar's Run button, if the keypress didn't reach the cell
            lab.locator(".jp-NotebookPanel-toolbar [data-command='notebook:run-cell-and-select-next']").click()
        try:
            expect(output).to_contain_text("securities", timeout=90_000)
            break
        except AssertionError:
            if attempt == 2:
                raise
            print(f"research: no output yet (attempt {attempt + 1}), running the cell again")
    page.screenshot(path=str(SHOTS / "research.png"))
    if errors:
        raise SystemExit(f"research: browser errors: {errors}")
    print("ok  research: JupyterLab in the page, the notebook runs on LEAN")

    # one tab at a time per project: a second tab takes Py's Research (with the project's own layout,
    # not a new auto-N one), the first shows where it went; an edit made in the first is kept
    lab.locator(".lm-DockPanel-tabBar .lm-TabBar-tabLabel", has_text="main.py").click()
    lab.locator(".jp-FileEditor .cm-content").first.click()
    page.keyboard.press("Control+End")
    page.keyboard.type("\n# edited before another tab took over\n")
    page2 = page.context.new_page()
    page2.goto(BASE + "#/research/Py")
    expect(page.locator(".lab-elsewhere")).to_contain_text("open in another klean tab", timeout=60_000)
    expect(page.locator("iframe.lab")).to_have_count(0)
    expect(page2.locator("iframe.lab")).to_be_visible(timeout=60_000)
    for _ in range(120):
        frame = next((f for f in page2.frames if "/lab/workspaces/" in f.url), None)
        if frame:
            break
        time.sleep(0.25)
    if not frame or "/lab/workspaces/klean-p-Py" not in frame.url:
        raise SystemExit(f"second tab: not on the project's layout: {frame.url if frame else None}")
    if "# edited before another tab took over" not in (WS / "Py" / "main.py").read_text():
        raise SystemExit("second tab: the first tab's edit to main.py was lost")
    page.locator("#rhere").click()                                      # take it back
    expect(page2.locator(".lab-elsewhere")).to_be_visible(timeout=30_000)
    expect(page.locator("iframe.lab")).to_be_visible(timeout=60_000)
    page2.close()
    print("ok  research: one tab at a time per project (the other shows where it is, Use it here takes it back)")

    # New project on the Workspace dashboard: created, then its Research dashboard with main.py and
    # research.ipynb side by side
    new_name = f"New{int(time.time())}"                  # unique, also in a reused workspace
    page.goto(BASE + "#/")
    # the Workspace page: New project first, folded (this workspace has projects), then Projects
    expect(page.locator("#newproj")).not_to_have_attribute("open", "")
    if [h.strip() for h in page.locator(".col-left h2").all_inner_texts()][:2] != ["New project", "Projects"]:
        raise SystemExit(f"workspace: left column {page.locator('.col-left h2').all_inner_texts()}")
    if page.locator("#newproj").get_attribute("open") is None:          # folded once projects exist
        page.locator("#newproj summary").click()
    page.locator("#pname").fill(new_name)
    page.locator("#ptmpl").select_option("empty")
    page.get_by_role("button", name="Create project").click()
    expect(page.locator(".researchbar h1")).to_contain_text(new_name, timeout=30_000)
    lab = page.frame_locator("iframe.lab")
    tabs = lab.locator(".lm-DockPanel-tabBar .lm-TabBar-tabLabel")
    expect(tabs).to_have_text(["main.py", "research.ipynb"], timeout=120_000)
    expect(lab.locator(".jp-FileEditor .cm-content")).to_contain_text(f"class {new_name}(QCAlgorithm)")
    expect(lab.locator(".jp-Notebook")).to_contain_text("QuantBook")
    if not (WS / new_name / "research.ipynb").exists():
        raise SystemExit("new project: no research.ipynb")
    expect(page.locator("#rkernels")).to_contain_text("running")
    page.screenshot(path=str(SHOTS / "new-project.png"))
    # an edit in the editor, then straight to Backtest: saved when focus leaves it (not lost with the frame)
    editor = lab.locator(".jp-FileEditor .cm-content").first
    editor.click()
    page.keyboard.press("Control+End")
    page.keyboard.type("\n# edited in Research\n")
    # the top bar: Backtest of the same project; leaving Research saves its layout into the project
    page.locator("#nav-tabs a", has_text="Backtest").click()
    expect(page.locator(".dashhead h1")).to_contain_text(new_name)
    for _ in range(40):
        if "# edited in Research" in (WS / new_name / "main.py").read_text():
            break
        time.sleep(0.25)
    else:
        raise SystemExit("research: an edit in main.py was lost when switching to Backtest (not saved on focus change)")
    layout = WS / new_name / ".jupyter" / "layout.json"
    for _ in range(40):
        if layout.exists():
            break
        time.sleep(0.25)
    saved = layout.read_text() if layout.exists() else ""
    if '"editor:main.py"' not in saved or '"notebook:research.ipynb"' not in saved:
        raise SystemExit(f"new project: layout not saved into the project: {saved[:300]!r}")
    # switching project keeps the dashboard; Research opens that project's own layout
    page.locator("#nav-project").select_option("HoldPy")
    expect(page).to_have_url(re.compile(r"#/backtest/HoldPy$"))
    page.locator("#nav-tabs a", has_text="Research").click()
    expect(page.locator("iframe.lab")).to_have_attribute("src", re.compile("/lab/workspaces/klean-p-HoldPy"), timeout=30_000)
    expect(page.frame_locator("iframe.lab").locator(".jp-Notebook")).to_be_visible(timeout=120_000)   # its own layout loaded
    page.locator("#nav-project").select_option(new_name)
    expect(page.frame_locator("iframe.lab").locator(".lm-DockPanel-tabBar .lm-TabBar-tabLabel")).to_have_text(
        ["main.py", "research.ipynb"], timeout=120_000)
    page.goto(BASE + "#/")
    if page.locator("#newproj").get_attribute("open") is None:          # folded once projects exist
        page.locator("#newproj summary").click()
    page.locator("#pname").fill(new_name)
    page.get_by_role("button", name="Create project").click()
    expect(page.locator("#pstate")).to_contain_text("already exists")
    if errors:
        raise SystemExit(f"new project: browser errors: {errors}")
    print("ok  new project from the Workspace page, opened with main.py and research.ipynb; an edit saved on leaving;"
          " its layout saved in the project; the top bar switches project and dashboard")
    page.close()

    # the forms list the parameters the strategy reads, with their defaults (top-market-cap: Py)
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    page.goto(BASE + "#/backtest/Py")
    names = page.locator("#params .kv input:first-child")
    expect(names).to_have_count(5)
    if [names.nth(i).input_value() for i in range(5)] != ["start_date", "end_date", "holdings", "market", "slippage_ticks"]:
        raise SystemExit(f"parameters: {[names.nth(i).input_value() for i in range(5)]}")
    expect(page.locator("#params .kv").nth(2).locator("input").nth(1)).to_have_value("20")          # holdings
    page.locator("#newopt summary").click()
    orows = page.locator("#oparams .kv4")
    expect(orows).to_have_count(2)                                    # the numeric ones: holdings, slippage_ticks
    expect(orows.first.locator("input").nth(0)).to_have_value("holdings")
    expect(orows.first.locator("input").nth(1)).to_have_value("20")
    expect(orows.first.locator("input").nth(3)).to_have_value("1")
    print("ok  backtest and optimization forms prefilled with the strategy's parameters")
    # the left column's order; the benchmark named from the run's values; the maximum drawdown
    heads = [h.strip() for h in page.locator("#bt-left h2").all_inner_texts()]
    if [re.sub(r" \(.*", "", h) for h in heads] != ["New backtest", "Backtest runs", "New optimization", "Optimization runs"]:
        raise SystemExit(f"backtest dashboard: left column order {heads}")
    page.locator("#bt-left tr[data-ref]", has_text="kosdaq").locator("a").first.click()       # market=KOSDAQ
    expect(page.locator("#bt-right .runtitle")).to_contain_text("kosdaq")
    expect(page.locator("#bt-right .panel", has=page.locator("#eq"))).to_contain_text("Benchmark: KOSDAQ,")
    expect(page.locator("#bt-right .ddmax")).to_contain_text(re.compile(r"Maximum drawdown: −\d+\.\d\d% on \d{4}-\d\d-\d\d"))
    print("ok  backtest dashboard: column order, benchmark named (KOSDAQ), maximum drawdown with its date")
    page.close()

    # a backtest started from the page finishes and shows up in the runs list
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    page.goto(BASE + "#/backtest/HoldPy")
    expect(page.locator("#bt-left")).to_be_visible()
    runs_before = page.locator("#bt-left tr[data-ref]").count()
    page.locator("#bname").fill("from-gui")
    page.get_by_role("button", name="Start backtest").click()
    expect(page.locator("#jobstate")).to_contain_text("done", timeout=300_000)
    expect(page.locator("#bt-left tr[data-ref]")).to_have_count(runs_before + 1)
    expect(page.locator("#bt-right .runtitle")).to_contain_text("from-gui")      # the new run is shown
    expect(page.locator("#bt-right .uplot")).to_have_count(2)
    newest = max((WS / "HoldPy" / "backtests").glob("*from-gui"), key=lambda d: d.name)
    if json.loads((newest / "manifest.json").read_text()).get("parameters"):
        raise SystemExit("backtest from the page: unchanged prefilled parameters were sent")
    print("ok  backtest started from the page")
    # deleting it: the list and the right column refresh without reloading the page
    runs_now = page.locator("#bt-left tr[data-ref]").count()
    page.once("dialog", lambda d: d.accept())
    page.locator("#bt-right #delete").click()
    expect(page.locator("#bt-left tr[data-ref]")).to_have_count(runs_now - 1)
    expect(page.locator("#bt-left h2", has_text="Backtest runs")).to_contain_text(f"({runs_now - 1})")
    expect(page.locator("#bt-right .runtitle")).not_to_contain_text("from-gui")
    if newest.exists():
        raise SystemExit("delete: the run folder is still there")
    print("ok  deleting a run refreshes the dashboard")

    # Live: deploy from the page; it trades the days and shows its account
    page.goto(BASE + "#/live/HoldPy")
    expect(page.locator("#lv-left")).to_be_visible()
    if page.locator("#newlive").get_attribute("open") is None:     # folded once deployments exist
        page.locator("#newlive summary").click()
    live_name = f"gui-{int(time.time())}"                # unique, also in a reused workspace
    page.locator("#lvname").fill(live_name)
    page.locator("#lvstart").fill("2026-09-28")
    page.get_by_role("button", name="Deploy").click()
    # the deployment selected once its days ran, or the page's error (e.g. outdated KRX models): stop at once
    expect(page.locator(f"#lv-left tr.sel:has-text('{live_name}'), #lvstate .err")).to_be_visible(timeout=600_000)
    if page.locator("#lvstate .err").count():
        raise SystemExit(f"live deploy from the page refused: {page.locator('#lvstate .err').inner_text()}")
    expect(page.locator("#lv-left tr.sel")).to_contain_text(live_name)
    expect(page.locator("#lv-left tr.sel")).to_contain_text("backdated")
    expect(page.locator("#lv-right .tile", has_text="Trading days")).to_contain_text("3")
    expect(page.locator("#lveq .uplot")).to_have_count(1)
    page.locator("#lv-right .tabs a", has_text="Fills").click()
    expect(page.locator("#lv-right [data-p=fills] table tr")).to_have_count(2)       # header + the buy
    page.locator("#lv-right .tabs a", has_text="Daily runs").click()
    page.locator("#lv-right a[data-console]").first.click()
    expect(page.locator("#lvconsole")).to_contain_text("KrxPaperBrokerage")
    page.screenshot(path=str(SHOTS / "live.png"), full_page=True)
    page.goto(BASE + "#/")
    expect(page.locator("#newproj")).to_be_visible(timeout=30_000)     # the Workspace page (it runs the setup check)
    row = page.locator("table.runs tr", has=page.locator("a.projlink", has_text=re.compile("^HoldPy$")))
    expect(row.locator("a[href*='#/live/']")).to_contain_text(live_name)       # Workspace: last live run
    print("ok  paper deployment from the Live page")
    browser.close()
JOBS.stop_all()
print(f"GUI BROWSER CHECK OK (screenshots in {SHOTS})")
