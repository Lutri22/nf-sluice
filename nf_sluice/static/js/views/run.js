// One run: header with actions, failure summary, and tabs for graph, tasks,
// timeline, logs, resources and details. Updates live over SSE.
import { api, html, raw, esc, $, $$, ic, glyph, lane, duration, runDuration, money, when, ago, bytes, toast, copy,
  shortProcess, originLabel, TASK_CLASS, STATUS_LABEL, menu, confirmDialog, statusText, features } from "../ui.js";
import { createDag, dagFromTasks } from "../components/dag.js";
import { createTimeline } from "../components/timeline.js";
import { openTask, EXIT_HINTS } from "../components/taskdrawer.js";
import { renderTuning } from "../components/tuningview.js";
import { session } from "../app.js";

const TERMINAL = new Set(["succeeded", "failed", "cancelled"]);
const PHASE = {
  queued: "Waiting for a free slot", submitted: "Starting the head job", "head-started": "Head job started",
  pulling: "Fetching the pipeline", running: "Nextflow is starting up", cancelling: "Stopping…",
  "waiting for nextflow": "Waiting for the command-line run to report in", "check-failed": "Stopped by the pre-run check",
};
const TABS = [["graph", "Graph", "graph"], ["tasks", "Tasks", "list"], ["timeline", "Timeline", "timeline"], ["logs", "Logs", "terminal"], ["results", "Results", "folder"], ["resources", "Resources", "gauge"], ["details", "Details", "info"]];

export async function mountRun(root, id, { onChange } = {}) {
  root.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
  let data;
  try { data = await api(`/api/runs/${id}`); }
  catch (e) { root.innerHTML = `<div class="detail-empty"><div class="hero-empty"><h2>Run not found</h2><p class="muted">${esc(e.message)}</p></div></div>`; return {}; }
  let run = data;
  const tasks = new Map(data.tasks.map((t) => [t.task_id, t]));
  let dag = data.dag, tab = "graph", es = null, logTimer = null, redraw = 0, alive = true;
  let dagView = null, timeline = null, filter = { status: "", q: "", process: "" }, sort = { key: "task_id", dir: 1 };
  const canOp = session.me.role !== "viewer";

  root.innerHTML = String(html`<article class="run">
    <header class="run-head" id="head"></header>
    <div id="alert"></div>
    <nav class="tabs" role="tablist">${TABS.map(([k, l, i]) => html`<button role="tab" data-tab="${k}" aria-selected="${k === tab}">${ic(i, { size: 16 })}<span>${l}</span><span class="badge" data-badge="${k}"></span></button>`)}</nav>
    <div class="tab-body" id="tab"></div>
  </article>`);
  const all = () => [...tasks.values()];
  const counts = () => { const c = {}; for (const t of tasks.values()) c[t.status] = (c[t.status] || 0) + 1; return c; };

  // ---------------------------------------------------------------- header
  function drawHead() {
    const c = counts(), total = tasks.size, done = (c.COMPLETED || 0) + (c.CACHED || 0);
    const active = !TERMINAL.has(run.status);
    let primary = "";
    if (canOp && active) primary = html`<button class="btn-danger" id="b-cancel">${ic("stop", { size: 16 })} ${run.cancel_requested ? "Force stop" : "Cancel"}</button>`;
    else if (canOp && run.status === "failed" && run.session_id) primary = html`<button class="primary" id="b-resume">${ic("resume", { size: 16 })} Resume</button>`;
    else if (canOp && TERMINAL.has(run.status)) primary = html`<button id="b-again">${ic("refresh", { size: 16 })} Run again</button>`;
    $("#head", root).innerHTML = String(html`
      <a class="back" href="#/runs" aria-label="Back to runs">${ic("left")}</a>
      <div class="run-ident">
        <div class="run-title">${glyph(run.status, { size: 22 })}<h1>${run.pipeline_name}</h1>${run.revision ? html`<span class="tag mono">${ic("branch", { size: 13 })}${run.revision}</span>` : ""}</div>
        <p class="run-meta"><span class="mono">${run.run_name}</span><span>${originLabel(run.origin)}${run.created_by && run.created_by !== "local@localhost" ? ` by ${run.created_by.split("@")[0]}` : ""}</span><span title="${when(run.created_at)}">${ago(run.created_at)}</span></p>
      </div>
      <div class="run-actions">${primary}<button class="icon-btn" id="b-more" aria-label="More actions">${ic("more")}</button></div>
      <div class="run-progress">
        <div class="progress-line">${statusText(run.status)}<span class="muted">${active && run.status !== "running" ? PHASE[run.phase] || run.phase : ""}</span>
          <span class="spacer"></span>
          <span class="nums">${total ? html`<span><b>${done}</b>/${total} tasks</span>` : ""}${c.RUNNING ? html`<span class="n-run">${c.RUNNING} running</span>` : ""}${c.FAILED ? html`<span class="n-fail">${c.FAILED} failed</span>` : ""}
          <span>${duration(runDuration(run))}</span>${features.costs ? html`<span>${money(data.cost_live?.estimate)}</span>` : ""}</span></div>
        ${lane(c, { big: true })}
      </div>`);
    const b = (sel, fn) => { const el = $(sel, root); el && (el.onclick = fn); };
    b("#b-cancel", cancelRun);
    b("#b-resume", () => act("resume", "Resumed: finished tasks are reused from the cache"));
    b("#b-again", () => act("relaunch", "New run started"));
    b("#b-more", (e) => menu(e.currentTarget, [
      { label: "Resume from cache", icon: "resume", run: () => act("resume", "Resumed run started"), hidden: !canOp || active || !run.session_id },
      { label: "Run again from scratch", icon: "refresh", run: () => act("relaunch", "New run started"), hidden: !canOp || active },
      { label: "Resume on standard VMs", icon: "resume", run: () => act("resume", "Resumed on standard VMs", { spot: false }), hidden: !canOp || active || !run.session_id || !run.spot },
      { label: "Edit parameters and launch", icon: "settings", run: () => (location.hash = `#/new/${run.pipeline_id}?from=${run.id}`), hidden: !canOp },
      { label: "Compare with another run…", icon: "list", run: compareWith },
      { divider: true },
      { label: "Copy link", icon: "link", run: () => copy(location.origin + location.pathname + `#/runs/${run.id}`, "Link copied") },
      { label: "Open head job in Batch console", icon: "external", run: () => window.open(data.console_url, "_blank"), hidden: !data.console_url },
      { label: "Execution report", icon: "file", run: () => window.open(`/api/runs/${run.id}/files/report.html`, "_blank"), hidden: !run.head_exited },
      { label: "Pipeline page", icon: "pipeline", run: () => (location.hash = `#/pipelines/${run.pipeline_id}`) },
    ]));
    const badge = $('[data-badge="tasks"]', root);
    badge.textContent = c.FAILED ? c.FAILED : "";
    badge.className = "badge" + (c.FAILED ? " on" : "");
  }

  function notices() {
    const out = [];
    const b = run.budget;
    if (b && b.state === "stopped") out.push(html`<div class="notice error">${ic("alert")}<div><b>Stopped by the budget limit.</b><p>The estimated cost reached ${money(b.estimate)}, over the ${money(b.limit)} limit per run. Admins set limits under <a href="#/settings/budget">Settings → Budget</a>.</p></div></div>`);
    else if (b && b.state === "over") out.push(html`<div class="notice warn">${ic("alert")}<div><b>Over the budget limit.</b><p>The estimated cost passed ${money(b.limit)} per run. The run continues; see <a href="#/settings/budget">Settings → Budget</a>.</p></div></div>`);
    else if (b && b.state === "month") out.push(html`<div class="notice warn">${ic("alert")}<div><b>Over this month's budget.</b><p>${b.message}</p></div></div>`);
    const sf = run.spot_fallback;
    if (sf && sf.run_id) out.push(html`<div class="notice">${ic("resume")}<div><b>Spot VMs kept being reclaimed, so nf-sluice resumed this run on standard VMs.</b><p><a href="#/runs/${sf.run_id}">Open the resumed run</a></p></div></div>`);
    if (run.origin === "spot-fallback") out.push(html`<div class="notice">${ic("info")}<div><b>Running on standard VMs.</b><p>The previous attempt used spot VMs that kept being reclaimed. Finished tasks come from the cache.</p></div></div>`);
    return out.length ? html`<div class="notices">${out}</div>` : "";
  }

  async function compareWith() {
    const others = (await api(`/api/runs?pipeline_id=${run.pipeline_id}&limit=30`)).filter((r) => r.id !== run.id);
    if (!others.length) { toast("There's no other run of this pipeline to compare with"); return; }
    const { modal } = await import("../ui.js");
    const m = modal(html`<h2>Compare with…</h2><p class="muted small">Pick another run of ${run.pipeline_name}.</p>
      <div class="pick-list">${others.map((r) => html`<a class="link-row" href="#/compare/${run.id}/${r.id}" data-close>${glyph(r.status, { size: 16 })}<span class="mono small">${r.run_name}</span><small>${originLabel(r.origin)} · ${ago(r.created_at)}</small></a>`)}</div>
      <div class="dialog-foot"><button data-close>Cancel</button></div>`);
    return m;
  }

  function drawAlert() {
    const el = $("#alert", root);
    const f = run.failure;
    if (run.status === "failed" && f) {
      const t = tasks.get(f.task_id);
      el.innerHTML = String(html`${notices()}<section class="failure">
        <div class="failure-head">${ic("alert")}<div><h2>${shortProcess(f.process)}${f.tag ? html` <span>(${f.tag})</span>` : ""} failed with exit code ${f.exit ?? "?"}</h2>
          <p class="muted small">${EXIT_HINTS[f.exit] || (f.failed_tasks > 1 ? `${f.failed_tasks} tasks failed; this is the most recent.` : "Nextflow stopped the run after this task failed.")}</p></div></div>
        ${f.excerpt ? html`<pre class="excerpt">${f.excerpt}</pre>` : ""}
        <div class="failure-actions">${t ? html`<button id="f-open">${ic("file", { size: 16 })} Open task</button>` : ""}
          ${f.exit === 137 ? html`<button id="f-res">${ic("gauge", { size: 16 })} Check resources</button>` : ""}
          ${canOp && run.session_id ? html`<button class="primary" id="f-resume">${ic("resume", { size: 16 })} Resume</button>` : ""}</div>
      </section>`);
      $("#f-open", el) && ($("#f-open", el).onclick = () => openTask(id, tasks.get(f.task_id)));
      $("#f-res", el) && ($("#f-res", el).onclick = () => select("resources"));
      $("#f-resume", el) && ($("#f-resume", el).onclick = () => act("resume", "Resumed run started"));
    } else if (TERMINAL.has(run.status) && run.error_message && run.status !== "succeeded") {
      el.innerHTML = String(html`${notices()}<section class="failure">${run.phase === "check-failed" ? html`<div class="failure-head">${ic("shield")}<div><h2>The pre-run check stopped this run</h2><p class="muted small">Nothing was launched, so nothing was billed. Fix the parameters and launch again.</p></div></div>`
        : html`<div class="failure-head">${ic("alert")}<div><h2>${run.status === "cancelled" ? "Run cancelled" : "Run failed"}</h2></div></div>`}
        <pre class="excerpt">${run.error_message.slice(0, 2500)}</pre>
        ${run.phase === "check-failed" && canOp ? html`<div class="failure-actions"><a class="btn primary" href="#/new/${run.pipeline_id}?from=${run.id}">Fix parameters</a></div>` : ""}</section>`);
    } else el.innerHTML = String(html`${notices()}`);
  }

  async function act(kind, msg, body = {}) {
    try {
      const r = await api(`/api/runs/${id}/${kind}`, { method: "POST", body });
      toast(msg); onChange && onChange(); location.hash = `#/runs/${r.id}`;
    } catch (e) { toast(e.message, "error"); }
  }
  async function cancelRun() {
    const force = run.cancel_requested;
    const ok = await confirmDialog(force
      ? { title: "Force stop this run?", body: "The head job is killed straight away. Batch tasks that are still running may need cleaning up by hand.", confirm: "Force stop", danger: true }
      : { title: "Cancel this run?", body: "Nextflow stops submitting tasks and cancels the ones that are running. You can resume it later.", confirm: "Cancel run", danger: true });
    if (!ok) return;
    try { run = { ...run, ...(await api(`/api/runs/${id}/cancel`, { method: "POST" })) }; drawHead(); toast(force ? "Force-stopped" : "Cancelling…"); onChange && onChange(); }
    catch (e) { toast(e.message, "error"); }
  }

  // ---------------------------------------------------------------- tabs
  function select(k) {
    tab = k;
    $$("[data-tab]", root).forEach((b) => b.setAttribute("aria-selected", b.dataset.tab === k));
    drawTab();
  }
  $$("[data-tab]", root).forEach((b) => b.addEventListener("click", () => select(b.dataset.tab)));

  function drawTab() {
    const el = $("#tab", root);
    if (timeline && tab !== "timeline") { timeline.destroy(); timeline = null; }
    if (tab !== "graph") dagView = null;
    clearInterval(logTimer);
    ({ graph: drawGraph, tasks: drawTasks, timeline: drawTimeline, logs: drawLogs, results: (e) => drawResults(e),
       resources: drawResources, details: drawDetails })[tab](el);
  }

  function drawGraph(el) {
    const g = dag && dag.nodes?.length ? dag : (tasks.size ? dagFromTasks(all()) : null);
    if (!g) {
      el.innerHTML = `<div class="dag-wrap"><div class="empty-block center"><p class="muted">${TERMINAL.has(run.status) ? "No graph was recorded for this run." : "The graph appears once Nextflow has read the pipeline, usually within a minute."}</p></div></div>`;
      return;
    }
    if (!dagView) {
      el.innerHTML = `<div class="dag-wrap" id="dag"></div>${g.synthetic ? `<p class="faint small pad-top">Processes appear as they start; arrows appear when Nextflow writes the DAG.</p>` : ""}`;
      dagView = createDag($("#dag", el), { onSelect: (node, agg) => showNode(node, agg) });
    }
    dagView.update(g, all());
  }

  function showNode(node, agg) {
    const wrap = $("#dag", root);
    let p = $(".node-panel", wrap);
    if (!p) { p = document.createElement("div"); p.className = "node-panel"; wrap.append(p); }
    const ts = agg ? agg.tasks : [];
    p.innerHTML = String(html`<div class="np-head"><h3>${node.label}</h3><button class="icon-btn sm" data-x aria-label="Close">${ic("x", { size: 16 })}</button></div>
      <p class="mono small faint">${node.fqn}</p>
      ${ts.length ? html`<div class="np-list">${ts.slice(0, 80).map((t) => html`<button class="np-task" data-t="${t.task_id}"><span class="dot ${TASK_CLASS[t.status] || ""}"></span><span>${t.tag || "#" + t.task_id}</span><span class="faint small">${duration(t.realtime || (t.start ? Date.now() - t.start : null))}</span></button>`)}</div>
        <button class="small" data-all>Show in task list</button>` : html`<p class="muted small">No tasks yet.</p>`}`);
    p.querySelector("[data-x]").onclick = () => p.remove();
    $$("[data-t]", p).forEach((b) => b.onclick = () => openTask(id, tasks.get(+b.dataset.t)));
    const a = p.querySelector("[data-all]");
    a && (a.onclick = () => { filter.process = node.label; select("tasks"); });
  }

  function drawTimeline(el) {
    el.innerHTML = `<div class="timeline-wrap" id="tl"></div>`;
    timeline = createTimeline($("#tl", el));
    timeline.draw(all());
  }

  function drawTasks(el) {
    const procs = [...new Set(all().map((t) => shortProcess(t.process)))].sort();
    el.innerHTML = String(html`<div class="toolbar">
      <label class="search-field">${ic("search", { size: 16 })}<input type="search" id="t-q" placeholder="Filter by name, sample or hash" value="${filter.q}" aria-label="Filter tasks"></label>
      <select id="t-proc" aria-label="Process"><option value="">All processes</option>${procs.map((p) => html`<option ${filter.process === p ? "selected" : ""}>${p}</option>`)}</select>
      <div class="chips">${[["", "All"], ["RUNNING", "Running"], ["FAILED", "Failed"], ["COMPLETED", "Done"], ["CACHED", "Cached"]].map(([v, l]) => html`<button class="chip" data-s="${v}" aria-pressed="${filter.status === v}">${l}</button>`)}</div>
    </div><div class="table-wrap" id="t-table"></div>`);
    $("#t-q", el).oninput = (e) => { filter.q = e.target.value.toLowerCase(); drawTaskTable(); };
    $("#t-proc", el).onchange = (e) => { filter.process = e.target.value; drawTaskTable(); };
    $$("[data-s]", el).forEach((b) => b.onclick = () => { filter.status = b.dataset.s; $$("[data-s]", el).forEach((x) => x.setAttribute("aria-pressed", x === b)); drawTaskTable(); });
    drawTaskTable();
  }

  function drawTaskTable() {
    const el = $("#t-table", root);
    if (!el) return;
    const rows = all().filter((t) => (!filter.status || t.status === filter.status) && (!filter.process || shortProcess(t.process) === filter.process)
      && (!filter.q || `${t.name} ${t.tag} ${t.hash}`.toLowerCase().includes(filter.q)));
    const val = (t) => ({ task_id: t.task_id, process: t.process, status: t.status, realtime: t.realtime || 0, memory: t.peak_rss || 0, cpu: t.pct_cpu || 0 })[sort.key];
    rows.sort((a, b) => (val(a) > val(b) ? 1 : val(a) < val(b) ? -1 : 0) * sort.dir);
    const th = (k, l, cls = "") => html`<th class="sortable ${cls}" data-k="${k}" ${sort.key === k ? raw(`aria-sort="${sort.dir > 0 ? "ascending" : "descending"}"`) : ""}>${l}</th>`;
    el.innerHTML = rows.length ? String(html`<table class="tasks"><thead><tr>${th("process", "Task")}${th("status", "Status")}${th("realtime", "Run time", "num")}${th("cpu", "CPU", "num")}${th("memory", "Peak memory", "num")}<th></th></tr></thead>
      <tbody>${rows.slice(0, 600).map((t) => html`<tr class="clickable" data-t="${t.task_id}" tabindex="0">
        <td><b>${shortProcess(t.process)}</b>${t.tag ? html` <span class="muted">${t.tag}</span>` : ""}<span class="sub mono">${t.hash || "#" + t.task_id}</span></td>
        <td><span class="dot ${TASK_CLASS[t.status] || ""}"></span>${(t.status || "").toLowerCase()}${t.exit && t.exit !== 0 ? html` <span class="n-fail">exit ${t.exit}</span>` : ""}</td>
        <td class="num">${duration(t.realtime || (t.status === "RUNNING" && t.start ? Date.now() - t.start : null))}</td>
        <td class="num">${t.pct_cpu != null ? (t.pct_cpu / 100).toFixed(1) : "—"}<small class="faint"> / ${t.cpus ?? "?"}</small></td>
        <td class="num">${bytes(t.peak_rss)}<small class="faint"> / ${bytes(t.memory)}</small></td>
        <td class="num">${ic("right", { size: 16, cls: "faint" })}</td></tr>`)}</tbody></table>
      ${rows.length > 600 ? html`<p class="faint small pad">Showing 600 of ${rows.length}; filter to narrow down.</p>` : ""}`)
      : `<div class="empty-block"><p class="muted">No tasks match.</p></div>`;
    $$("th[data-k]", el).forEach((h) => h.onclick = () => { sort = { key: h.dataset.k, dir: sort.key === h.dataset.k ? -sort.dir : 1 }; drawTaskTable(); });
    $$("tr[data-t]", el).forEach((tr) => {
      const open = () => openTask(id, tasks.get(+tr.dataset.t));
      tr.onclick = open;
      tr.onkeydown = (e) => { if (e.key === "Enter") open(); };
    });
  }

  function drawLogs(el) {
    let file = "console.log", offset = 0, follow = true;
    const cloud = session.me.config.mode === "cloud";
    el.innerHTML = String(html`<div class="toolbar">
      <div class="seg" role="group" aria-label="Log">${[["console.log", "Console"], ["nextflow.log", "nextflow.log"], ...(cloud ? [] : [["head.log", "Head job"]])].map(([f, l], i) => html`<button data-f="${f}" aria-pressed="${i === 0}">${l}</button>`)}</div>
      <label class="switch"><input type="checkbox" id="follow" checked><span></span>Follow</label>
      <span class="faint small">${cloud ? "Synced from the head job every 15 seconds" : ""}</span></div>
      <pre class="log" id="log" tabindex="0"></pre>`);
    const pre = $("#log", el);
    const colour = (txt) => esc(txt).replace(/^.*(ERROR|Exception|error exit status).*$/gm, '<span class="l-err">$&</span>')
      .replace(/^.*WARN.*$/gm, '<span class="l-warn">$&</span>').replace(/^\[[0-9a-f]{2}\/[0-9a-f]{6}\].*$/gm, '<span class="l-sub">$&</span>');
    async function pull() {
      try {
        const r = await api(`/api/runs/${id}/log?file=${file}&offset=${offset}`);
        if (r.missing && !offset) { pre.innerHTML = `<span class="faint">Nothing logged yet.</span>`; return; }
        if (r.text) {
          if (!offset) pre.innerHTML = "";
          pre.insertAdjacentHTML("beforeend", colour(r.text));
          offset = r.offset;
          if (follow) pre.scrollTop = pre.scrollHeight;
        }
      } catch {}
    }
    $$("[data-f]", el).forEach((b) => b.onclick = () => { file = b.dataset.f; offset = 0; $$("[data-f]", el).forEach((x) => x.setAttribute("aria-pressed", x === b)); pull(); });
    $("#follow", el).onchange = (e) => { follow = e.target.checked; };
    pull();
    logTimer = setInterval(() => { if (!run.head_exited || offset === 0) pull(); }, 3000);
  }

  // ---------------------------------------------------------------- results
  let resPath = "";
  const PREVIEW = /\.(txt|tsv|csv|log|json|ya?ml|md|mmd|nf|config|bed|gtf|gff|vcf|err|out|sh|versions?)$/i;
  const OPEN = /\.(html?|pdf|png|jpe?g|gif|svg)$/i;
  async function drawResults(el, path = resPath) {
    resPath = path;
    el.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
    let r;
    try { r = await api(`/api/runs/${id}/results?path=${encodeURIComponent(path)}`); }
    catch (e) { el.innerHTML = String(html`<div class="empty-block"><p class="muted">${e.message}</p></div>`); return; }
    if (tab !== "results") return;
    const fileUrl = (p, dl) => `/api/runs/${id}/results/file?path=${encodeURIComponent(p)}${dl ? "&download=1" : ""}`;
    const parts = path ? path.split("/") : [];
    const crumbs = [["", r.root.split("/").filter(Boolean).pop() || r.root], ...parts.map((p, i) => [parts.slice(0, i + 1).join("/"), p])];
    el.innerHTML = String(html`<div class="results">
      ${r.highlights.length ? html`<div class="notice">${ic("sparkle")}<div><b>Reports</b><p>${r.highlights.map((h) => html`<a href="${fileUrl(h.path)}" target="_blank" rel="noopener">${h.name} ${ic("external", { size: 13 })}</a> <span class="faint mono small">${h.path}</span><br>`)}</p></div></div>` : ""}
      <p class="faint small mono">${r.root}</p>
      <nav class="crumbs" aria-label="Folder">${crumbs.map(([p, l], i) => html`${i ? html`<span class="sep">/</span>` : ""}<button data-p="${p}">${l}</button>`)}</nav>
      <div class="files">${r.entries.length ? r.entries.map((e) => html`<div class="f" data-path="${e.path}" data-type="${e.type}" tabindex="0">${ic(e.type === "dir" ? "folder" : "file", { size: 16 })}<span class="fn">${e.name}</span><span class="sz">${e.type === "dir" ? "" : bytes(e.size)}</span><span>${e.type === "dir" ? "" : html`<a class="small dl" href="${fileUrl(e.path, true)}" title="Download ${e.name}">Download</a>`}</span></div>`)
        : html`<div class="f static"><span></span><span class="muted">This folder is empty</span><span></span><span></span></div>`}</div>
      <div id="preview"></div></div>`);
    $$(".crumbs button", el).forEach((b) => (b.onclick = () => drawResults(el, b.dataset.p)));
    $$(".dl", el).forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));
    $$(".files .f[data-path]", el).forEach((row) => {
      const open = async () => {
        const p = row.dataset.path;
        if (row.dataset.type === "dir") return drawResults(el, p);
        if (OPEN.test(p)) return window.open(fileUrl(p), "_blank", "noopener");
        const pv = $("#preview", el);
        if (!PREVIEW.test(p)) { pv.innerHTML = String(html`<p class="muted small">No preview for this file type. <a href="${fileUrl(p, true)}">Download it</a>.</p>`); return; }
        pv.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
        const res = await fetch(fileUrl(p));
        const text = res.ok ? await res.text() : (await res.json().catch(() => ({}))).message || res.statusText;
        pv.innerHTML = String(html`<div class="snippet"><div class="snippet-head"><b class="mono small">${p}</b><span class="spacer"></span><a class="small" href="${fileUrl(p, true)}">Download</a></div>
          <pre class="code">${text.length > 200000 ? text.slice(0, 200000) + "\n… (preview cut at 200 kB)" : text}</pre></div>`);
        $$(".files .f", el).forEach((f) => f.classList.toggle("sel", f === row));
      };
      row.onclick = open;
      row.onkeydown = (e) => { if (e.key === "Enter") open(); };
    });
  }

  async function drawResources(el) {
    const c = TERMINAL.has(run.status) && run.cost ? run.cost : data.cost_live;
    const max = Math.max(...c.by_process.map((x) => x.cost), 0.0001);
    el.innerHTML = String(html`<div class="res-grid">
      ${features.costs ? html`<section class="card wide cost-card">
        <div><h2>Compute cost</h2>
        <p class="big-number">${money(c.estimate)}<small>${TERMINAL.has(run.status) ? "estimated" : "so far"}</small></p>
        <p class="faint small">Requested CPUs and memory × VM time × your prices${c.assumptions.spot ? `, spot at ${Math.round(c.assumptions.spot_factor * 100)}%` : ""}. ${c.cpu_hours} CPU hours.</p>
        <div id="billed"></div></div>
        <div class="bars">${c.by_process.slice(0, 8).map((x) => html`<div class="bar-row"><span title="${x.process}">${x.process}</span><span class="track"><i style="width:${(x.cost / max) * 100}%"></i></span><span class="num">${money(x.cost)}</span></div>`)}</div>
      </section>` : html`<section class="card wide cost-card">
        <div><h2>Compute used</h2>
        <p class="big-number">${c.cpu_hours}<small>CPU hours ${TERMINAL.has(run.status) ? "reserved" : "so far"}</small></p>
        <p class="faint small">Requested CPUs × run time of every task. The bars show each process's share of the reserved CPU and memory.</p></div>
        <div class="bars">${c.by_process.slice(0, 8).map((x) => html`<div class="bar-row"><span title="${x.process}">${x.process}</span><span class="track"><i style="width:${(x.cost / max) * 100}%"></i></span><span class="num">${Math.round((x.cost / Math.max(c.estimate, 1e-9)) * 100)}%</span></div>`)}</div>
      </section>`}
      <section class="card wide"><h2>Right-sizing</h2><div id="tune"><p class="faint">Analysing…</p></div></section>
    </div>`);
    try {
      const t = await api(`/api/runs/${id}/tuning`);
      renderTuning($("#tune", el), t, { pipelineId: run.pipeline_id, scopeText: "For this run.", onApplied: onChange });
    } catch (e) { $("#tune", el).innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    const b = $("#billed", el);
    if (!b) return;
    if (!session.me.config.billing) { b.innerHTML = `<p class="faint small">Connect the Cloud Billing export to see the billed amount. Batch resources carry the label <code>sluice-run=${esc(run.id)}</code>.</p>`; return; }
    try {
      const r = await api(`/api/runs/${id}/billing`);
      b.innerHTML = r.error ? `<p class="faint small">${esc(r.error)}</p>` : String(html`<p class="small"><b>${money(r.total)}</b> billed so far (billing data can lag by hours).</p>`);
    } catch {}
  }

  function drawDetails(el) {
    const p = run.params || {};
    const cmd = `nextflow run ${run.repo}${run.revision ? ` -r ${run.revision}` : ""}${run.profile ? ` -profile ${run.profile}` : ""} -params-file params.json`;
    const pc = run.precheck;
    el.innerHTML = String(html`<div class="res-grid">
      <section class="card wide"><div class="card-head"><h2>Parameters</h2><button class="small" id="cp">${ic("copy", { size: 15 })} Copy as JSON</button></div>
        ${Object.keys(p).length ? html`<dl class="params">${Object.entries(p).map(([k, v]) => html`<dt>--${k}</dt><dd>${typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>`)}</dl>` : html`<p class="muted">Pipeline defaults only.</p>`}
      </section>
      <section class="card"><h2>Run</h2><dl class="facts">
        <dt>Started</dt><dd>${when(run.started_at || run.created_at)}</dd>
        <dt>Finished</dt><dd>${when(run.completed_at)}</dd>
        <dt>Profile</dt><dd>${run.profile || "none"}</dd>
        <dt>Nextflow</dt><dd>${run.nf_version || "—"}</dd>
        <dt>Work directory</dt><dd class="mono small">${run.work_dir || "—"}</dd>
        ${run.preset ? html`<dt>Preset</dt><dd>${run.preset}</dd>` : ""}
        ${run.labels?.length ? html`<dt>Labels</dt><dd>${run.labels.join(", ")}</dd>` : ""}
        ${pc ? html`<dt>Pre-run check</dt><dd>${pc.ok ? `Passed (${pc.checked.params} params, ${pc.checked.samplesheet_rows} samplesheet rows, ${pc.checked.files} files)` : `${pc.errors.length} problems`}</dd>` : ""}
      </dl></section>
      <section class="card"><h2>Reports</h2>
        ${[["report.html", "Execution report"], ["timeline.html", "Nextflow timeline"], ["trace.txt", "Trace file"]].map(([f, l]) =>
          run.head_exited ? html`<a class="link-row" href="/api/runs/${run.id}/files/${f}" target="_blank" rel="noopener">${ic("file", { size: 16 })}<span>${l}</span>${ic("external", { size: 14, cls: "faint" })}</a>` : html`<div class="link-row disabled">${ic("file", { size: 16 })}<span>${l}</span><small>after the run</small></div>`)}
        ${p.outdir ? html`<p class="small muted pad-top">Results go to <code>${p.outdir}</code></p>` : ""}
      </section>
      <section class="card"><h2>Reproduce on the command line</h2><p class="muted small">Save the parameters as params.json, then:</p><pre class="code">${cmd}</pre></section>
      ${data.lineage_runs.length > 1 ? html`<section class="card"><h2>Resume chain</h2>${data.lineage_runs.map((r) => html`<a class="link-row" href="#/runs/${r.id}">${glyph(r.status, { size: 16 })}<span class="mono small">${r.run_name}</span>${r.id === run.id ? html`<small>this run</small>` : ""}</a>`)}</section>` : ""}
    </div>`);
    $("#cp", el).onclick = () => copy(JSON.stringify(p, null, 2), "Parameters copied");
  }

  // ---------------------------------------------------------------- live
  function schedule() {
    if (redraw) return;
    redraw = setTimeout(() => {
      redraw = 0;
      if (!alive) return;
      drawHead();
      if (tab === "graph") drawGraph($("#tab", root));
      else if (tab === "timeline" && timeline) timeline.draw(all());
      else if (tab === "tasks") drawTaskTable();
    }, 350);
  }
  function connect() {
    if (TERMINAL.has(run.status) && run.head_exited !== false && Date.now() / 1000 - (run.completed_at || 0) > 30) return;
    es = new EventSource(`/api/runs/${id}/stream`);
    es.addEventListener("run", async (e) => {
      const r = JSON.parse(e.data);
      const wasDone = TERMINAL.has(run.status);
      const needDag = r.has_dag && !dag;
      run = { ...run, ...r };
      if (needDag || (TERMINAL.has(run.status) && !wasDone)) {
        const fresh = await api(`/api/runs/${id}`);
        dag = fresh.dag || dag; data.cost_live = fresh.cost_live; run = { ...run, ...fresh };
        if (needDag) dagView = null;
        drawHead();  // together with the alert, so a finished run never shows a stale header
        drawAlert();
        onChange && onChange();
      }
      schedule();
    });
    es.addEventListener("tasks", (e) => { for (const t of JSON.parse(e.data)) tasks.set(t.task_id, { ...tasks.get(t.task_id), ...t }); schedule(); });
    es.addEventListener("end", () => { es.close(); es = null; });
  }

  drawHead();
  drawAlert();
  drawTab();
  connect();
  return {
    unmount() { alive = false; es && es.close(); clearInterval(logTimer); clearTimeout(redraw); timeline && timeline.destroy(); },
  };
}
