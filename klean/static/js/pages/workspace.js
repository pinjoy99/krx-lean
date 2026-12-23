// Workspace dashboard (the landing page). Left: projects, with their backtests and live
// paper trading deployments, and a New project form (`klean create-project`, then the new
// project's Research dashboard, with main.py and research.ipynb side by side the first time). Right: the market's data,
// setup check, settings.
import {api, app, backtestHash, esc, liveHash, researchHash, runHash, setTitle, signClass, statVal} from "../util.js";

const TEMPLATE_INFO = {
  krx: {
    "buy-hold": "buy and hold one stock",
    "top-market-cap": "every month, the largest stocks by market cap (KRX universe)",
    "empty": "the KRX settings, no trading yet",
  },
  usa: {
    "buy-hold": "buy and hold one stock or ETF",
    "top-market-cap": "every month, the 20 largest US companies by market cap",
    "value": "every month, the 50 cheapest of the 500 largest US companies, by earnings yield",
    "empty": "period, cash and benchmark, no trading yet",
  },
};

function usaData(d) {
  const caps = d.market_caps;
  return `<table>
    <tr><td>Securities</td><td class="num">${d.securities ?? "—"} <span class="muted">(map files ${d.map_files ?? "—"})</span></td></tr>
    <tr><td>Dates</td><td class="num">${d.first_date ?? "—"} → ${d.last_date ?? "—"}</td></tr>
    <tr><td>Traded on last date</td><td class="num">${d.active ?? "—"}</td></tr>
    <tr><td>Factor files</td><td class="num">${d.factor_files ?? "—"}</td></tr>
    <tr><td>Market caps</td><td class="num">${caps ? `${d.universe_files.count} days; ${caps.with_cap} of ${caps.rows} on ${caps.day}` : '<span class="muted">none — usa-lean sec</span>'}</td></tr>
    <tr><td>Equity-usa market hours</td><td class="num">${d.market_hours?.installed ? `LEAN, ${d.market_hours.holidays} holidays` : '<span class="neg">missing</span>'}</td></tr></table>`;
}

function shortName(name) {
  return name.replace(/^(\d{4})-(\d\d)-(\d\d)_(\d\d)-(\d\d)-\d\d_?/, "$1-$2-$3 $4:$5 ").trim();
}

export async function pageWorkspace() {
  setTitle("Workspace");
  const w = await api("/api/workspace");
  document.getElementById("ws").textContent = w.root;
  const d = w.data || {};
  document.getElementById("demobar").hidden = !d.synthetic_demo_data;
  const proj = w.projects.map(p => {
    const cagr = p.last?.stats["Compounding Annual Return"];
    return `<tr>
      <td><a href="${researchHash(p.name)}" class="projlink">${esc(p.name)}</a><div class="muted small2">${esc(p.language)}</div></td>
      <td class="num">${p.runs}</td>
      <td>${p.last ? `<a href="${runHash(p.last.ref)}">${esc(shortName(p.last.name))}</a>
          ${p.last.ok ? `<span class="${signClass(cagr)}">${esc(statVal(p.last.stats, "Compounding Annual Return"))}</span>` : '<span class="badge no">failed</span>'}`
        : `<a href="${backtestHash(p.name)}" class="muted">none yet</a>`}</td>
      <td class="num">${p.live_runs ?? 0}</td>
      <td>${p.last_live ? `<a href="${liveHash(p.name, p.last_live.id)}">${esc(p.last_live.name)}</a> <span class="muted">${esc(p.last_live.status)}</span>
          <span class="${p.last_live.net_profit > 0 ? "pos" : p.last_live.net_profit < 0 ? "neg" : ""}">${(p.last_live.net_profit > 0 ? "+" : "") + p.last_live.net_profit.toFixed(2)}%</span>`
        : `<a href="${liveHash(p.name)}" class="muted">none yet</a>`}</td></tr>`;
  }).join("");
  const doctor = w.doctor.map(r => `<tr><td>${r.ok ? '<span class="badge ok">OK</span>' : '<span class="badge no">NO</span>'}</td><td style="overflow-wrap:normal;min-width:9em">${esc(r.item)}</td><td class="muted">${esc(r.detail)}</td></tr>`).join("");
  const usa = w.market === "usa";
  const info = TEMPLATE_INFO[usa ? "usa" : "krx"];
  const idx = Object.entries(d.indices || {}).map(([k, v]) => `${esc(k)} ${v.first}→${v.last}`).join(", ");
  app.innerHTML = `<div class="dashhead"><h1>Workspace</h1></div>
    <div class="cols wide-left">
      <div class="col-left">
        <details class="panel" id="newproj" ${w.projects.length ? "" : "open"}><summary><h2>New project</h2></summary>
          <p class="muted small">Creates the strategy (<code>main.py</code>, or <code>Main.cs</code> in C#) from a template, the ${usa ? "US helpers (usa_models)" : "KRX models"} and
            a research notebook (<code>research.ipynb</code>), then opens them in the project's Research dashboard.</p>
          <div class="grid2">
            <label class="field">Name<input type="text" id="pname" placeholder="e.g. Momentum" autocomplete="off"></label>
            <label class="field">Language<select id="plang"><option value="python">Python</option><option value="csharp">C#</option></select></label>
          </div>
          <label class="field">Template<select id="ptmpl">${w.templates.map(t =>
            `<option value="${esc(t)}">${esc(t)}${info[t] ? " — " + esc(info[t]) : ""}</option>`).join("")}</select></label>
          <div class="row"><button id="pcreate">Create project</button><span id="pstate" class="muted"></span></div>
        </details>
        <div class="panel"><div class="row" style="justify-content:space-between"><h2>Projects</h2>
          <a href="#/research" class="small" title="JupyterLab on the whole workspace: every project's files and a terminal">Open JupyterLab (all files)</a></div>
          ${w.projects.length ? `<p class="muted small">Open a project's research by its name, its backtests and live runs from their columns, or pick it in the top bar.</p>
          <div class="scroll"><table class="runs"><tr><th>Project</th><th class="num">Backtests</th><th>Last backtest</th><th class="num">Live runs</th><th>Last live run</th></tr>${proj}</table></div>`
          : `<p class="muted">No projects yet: create one with <b>New project</b> above.</p>`}</div>
      </div>
      <div class="col-right">
        <div class="panel"><h2>${usa ? "US" : "KRX"} data</h2>${d.error ? `<div class="err">${esc(d.error)}</div>` : usa ? usaData(d) : `<table>
          <tr><td>Securities</td><td class="num">${d.securities ?? "—"}</td></tr>
          <tr><td>Dates</td><td class="num">${d.first_date ?? "—"} → ${d.last_date ?? "—"}</td></tr>
          <tr><td>Active on last date</td><td class="num">${d.active ?? "—"} ${d.active_by_market ? `<span class="muted">(${Object.entries(d.active_by_market).map(([k, v]) => esc(k) + " " + v).join(", ")})</span>` : ""}</td></tr>
          <tr><td>Delisted / suspended</td><td class="num">${d.delisted_or_suspended ?? "—"}</td></tr>
          <tr><td>Universe files</td><td class="num">${d.universe_files ? `${d.universe_files.count} (${d.universe_files.first} → ${d.universe_files.last})` : "—"}</td></tr>
          <tr><td>Indices</td><td class="num">${idx || "—"}</td></tr>
          <tr><td>Equity-krx market hours</td><td class="num">${d.market_hours?.installed ? `installed, ${d.market_hours.holidays} holidays` : '<span class="neg">missing — klean install data</span>'}</td></tr></table>`}</div>
        <div class="panel"><h2>Setup check</h2><table>${doctor}</table></div>
        <div class="panel"><h2>Settings</h2><table>
          <tr><td>LEAN</td><td>${esc(w.lean_root)}</td></tr><tr><td>Python env</td><td>${esc(w.python_venv || "—")}</td></tr>
          ${Object.entries(w.lean_config).map(([k, v]) => `<tr><td>${esc(k)} <span class="muted">(LEAN config)</span></td><td>${esc(v)}</td></tr>`).join("")}
          <tr><td>klean</td><td>${esc(w.version)}</td></tr></table></div>
      </div>
    </div>`;
  wireNewProject(w);
}

function wireNewProject(w) {
  const $ = id => document.getElementById(id);
  const create = async () => {
    const name = $("pname").value.trim(), state = $("pstate");
    if (!name) { state.innerHTML = '<span class="err">Give the project a name.</span>'; $("pname").focus(); return; }
    if (w.projects.some(p => p.name === name)) { state.innerHTML = `<span class="err">${esc(name)} already exists.</span>`; return; }
    $("pcreate").disabled = true;
    state.textContent = "Creating…";
    try {
      const r = await api("/api/create-project", {}, {name, language: $("plang").value, template: $("ptmpl").value});
      location.hash = researchHash(r.name);
    } catch (e) {
      state.innerHTML = `<span class="err">${esc(e.message)}</span>`;
      $("pcreate").disabled = false;
    }
  };
  $("pcreate").onclick = create;
  $("pname").onkeydown = e => { if (e.key === "Enter") create(); };
}
