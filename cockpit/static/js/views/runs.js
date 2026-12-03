// Runs: a live list on the left, the selected run on the right (like a mail app).
import { api, html, esc, $, $$, glyph, lane, clock, originLabel, ic, icon, duration, runDuration } from "../ui.js";
import { session } from "../app.js";
import { mountRun } from "./run.js";

const FILTERS = [["all", "All"], ["active", "Active"], ["failed", "Failed"], ["mine", "Mine"], ["auto", "Automated"]];

function dayLabel(ts) {
  const d = new Date(ts * 1000), today = new Date();
  const y = new Date(); y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  if (today - d < 6 * 864e5) return d.toLocaleDateString([], { weekday: "long" });
  return d.toLocaleDateString([], { day: "numeric", month: "long", year: today.getFullYear() === d.getFullYear() ? undefined : "numeric" });
}

function item(r, selected) {
  const active = ["queued", "starting", "running"].includes(r.status);
  const c = r.counts || {};
  const total = Object.values(c).reduce((a, b) => a + b, 0), done = (c.COMPLETED || 0) + (c.CACHED || 0);
  return html`<a class="run-item ${selected ? "selected" : ""}" href="#/runs/${r.id}" data-id="${r.id}" ${selected ? html`aria-current="true"` : ""}>
    ${glyph(r.status)}
    <span class="ri-main">
      <span class="ri-top"><b>${r.pipeline_name}</b><time>${clock(r.created_at)}</time></span>
      <span class="ri-sub">${active && total ? `${done} of ${total} tasks` : r.status === "failed" && r.failure ? `${r.failure.process.split(":").pop()} failed` : originLabel(r.origin)}${r.created_by && r.created_by !== "local@localhost" ? html` <span class="faint">· ${r.created_by.split("@")[0]}</span>` : ""}</span>
      ${active ? html`<span class="ri-lane">${lane(c)}</span>` : ""}
    </span></a>`;
}

export async function mount(root, { args, params }) {
  let selected = args[0] || null, filter = params.filter || "all", q = "", rows = [], detail = null, timer;
  root.innerHTML = String(html`<div class="split ${selected ? "has-detail" : ""}">
    <section class="list-pane" aria-label="Runs">
      <header class="pane-head">
        <h1>Runs</h1>
        <a class="icon-btn op-only" href="#/new" title="New run (N)" aria-label="New run">${ic("plus")}</a>
      </header>
      <div class="list-tools">
        <label class="search-field">${ic("search", { size: 16 })}<input type="search" id="q" placeholder="Filter runs" aria-label="Filter runs"></label>
        <div class="chips" role="group" aria-label="Show">${FILTERS.map(([k, l]) => html`<button class="chip" data-f="${k}" aria-pressed="${k === filter}">${l}</button>`)}</div>
      </div>
      <div class="run-list" id="list" role="list"></div>
    </section>
    <section class="detail-pane" id="detail" aria-live="polite"></section>
  </div>`);
  const split = $(".split", root), listEl = $("#list", root), detailEl = $("#detail", root);

  const visible = () => rows.filter((r) => {
    if (filter === "active" && !["queued", "starting", "running"].includes(r.status)) return false;
    if (filter === "failed" && r.status !== "failed") return false;
    if (filter === "mine" && r.created_by !== session.me.email) return false;
    if (filter === "auto" && !/^(schedule|trigger)/.test(r.origin || "")) return false;
    if (q && !`${r.pipeline_name} ${r.run_name} ${r.created_by} ${(r.labels || []).join(" ")}`.toLowerCase().includes(q)) return false;
    return true;
  });

  function drawList() {
    const v = visible();
    if (!rows.length) {
      listEl.innerHTML = `<div class="list-empty"><p>No runs yet.</p></div>`;
      return;
    }
    if (!v.length) { listEl.innerHTML = `<div class="list-empty"><p>No runs match.</p></div>`; return; }
    let last = "", out = "";
    for (const r of v) {
      const d = dayLabel(r.created_at);
      if (d !== last) { out += `<h2 class="day">${esc(d)}</h2>`; last = d; }
      out += item(r, r.id === selected);
    }
    const st = listEl.scrollTop;
    listEl.innerHTML = out;
    listEl.scrollTop = st;
  }

  async function load() {
    rows = await api("/api/runs?limit=300");
    drawList();
  }

  async function showDetail(id) {
    if (detail && detail.unmount) detail.unmount();
    detail = null;
    selected = id;
    split.classList.toggle("has-detail", !!id);
    $$(".run-item", listEl).forEach((a) => { a.classList.toggle("selected", a.dataset.id === id); a.toggleAttribute("aria-current", a.dataset.id === id); });
    if (!id) { emptyDetail(); return; }
    detail = await mountRun(detailEl, id, { onChange: () => load().catch(() => {}) });
  }

  function emptyDetail() {
    const noPipes = !session.pipelines.length;
    const active = rows.filter((r) => ["queued", "starting", "running"].includes(r.status));
    detailEl.innerHTML = String(html`<div class="detail-empty">
      ${noPipes ? html`<div class="hero-empty">
          <h2>Launch your first pipeline</h2>
          <p class="muted">Add a Git repository, such as <code>nf-core/rnaseq</code>. nf-cockpit reads its parameter schema and builds the launch form for you.</p>
          <a class="btn primary op-only" href="#/pipelines?add=1">${ic("plus")} Add a pipeline</a></div>`
        : html`<div class="hero-empty">
          ${ic("runs", { size: 30, cls: "faint" })}
          <h2>${active.length ? `${active.length} ${active.length === 1 ? "run is" : "runs are"} going` : "Nothing running right now"}</h2>
          <p class="muted">Pick a run on the left to see its graph, tasks and logs.</p>
          <div class="quick-grid op-only">${session.pipelines.slice(0, 4).map((p) => html`<a class="quick-card" href="#/new/${p.id}">${ic("play", { size: 16 })}<span><b>${p.name}</b><small>${p.last_run ? `Last run ${clock(p.last_run.created_at)}` : "Never run"}</small></span></a>`)}</div>
        </div>`}</div>`);
  }

  $$("[data-f]", root).forEach((b) => b.onclick = () => {
    filter = b.dataset.f;
    $$("[data-f]", root).forEach((x) => x.setAttribute("aria-pressed", x === b));
    drawList();
  });
  $("#q", root).oninput = (e) => { q = e.target.value.toLowerCase(); drawList(); };
  const onKey = (e) => {
    if (e.target.closest("input, textarea, select") || document.querySelector(".overlay") || e.metaKey || e.ctrlKey) return;
    const k = e.key.toLowerCase();
    if (k !== "j" && k !== "k") return;
    const v = visible();
    const i = v.findIndex((r) => r.id === selected);
    const next = v[k === "j" ? Math.min(v.length - 1, i + 1) : Math.max(0, i - 1)];
    if (next) { location.hash = `#/runs/${next.id}`; $(`[data-id="${next.id}"]`, listEl)?.scrollIntoView({ block: "nearest" }); }
  };
  document.addEventListener("keydown", onKey);

  await load();
  await showDetail(selected);
  timer = setInterval(() => load().catch(() => {}), 4000);

  return {
    async update({ args: a }) {
      if ((a[0] || null) !== selected) await showDetail(a[0] || null);
    },
    unmount() {
      clearInterval(timer);
      document.removeEventListener("keydown", onKey);
      detail && detail.unmount && detail.unmount();
    },
  };
}
