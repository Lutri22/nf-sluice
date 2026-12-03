// Automations: schedules and bucket triggers in one place.
import { api, html, $, $$, ic, ago, until, when, toast, menu, confirmDialog, humanCron, modal, glyph } from "../ui.js";
import { session } from "../app.js";

export async function mount(root) {
  let filter = "all";
  async function draw() {
    const [scheds, trigs, pipes] = await Promise.all([api("/api/schedules"), api("/api/triggers"), Promise.resolve(session.pipelines)]);
    const pname = (id) => pipes.find((p) => p.id === id)?.name || "Deleted pipeline";
    const items = [
      ...scheds.map((s) => ({ kind: "schedule", ...s })),
      ...trigs.map((t) => ({ kind: "trigger", ...t })),
    ].filter((x) => filter === "all" || x.kind === filter).sort((a, b) => a.name.localeCompare(b.name));
    root.innerHTML = String(html`<div class="page">
      <header class="page-head"><div><h1>Automations</h1><p class="muted">Pipelines that start on their own: on a timetable, or when new data lands in a bucket.</p></div>
        <div class="actions op-only"><a class="btn" href="#/new?mode=schedule">${ic("calendar", { size: 16 })} Schedule</a><a class="btn primary" href="#/new?mode=trigger">${ic("cloud", { size: 16 })} Watch a bucket</a></div></header>
      <div class="chips mb" role="group" aria-label="Show">${[["all", "All"], ["schedule", "Schedules"], ["trigger", "Bucket triggers"]].map(([k, l]) => html`<button class="chip" data-f="${k}" aria-pressed="${k === filter}">${l}</button>`)}</div>
      ${items.length ? html`<div class="auto-list">${items.map((x) => html`<div class="auto ${x.enabled ? "" : "paused"}">
        <span class="auto-icon ${x.kind}">${ic(x.kind === "schedule" ? "calendar" : "cloud")}</span>
        <div class="auto-main">
          <b>${x.name}</b>
          <span class="muted small">${pname(x.pipeline_id)}${x.revision ? ` ${x.revision}` : ""}</span>
          <span class="auto-when">${x.kind === "schedule"
            ? html`${humanCron(x.cron)} <span class="faint">(${x.timezone})</span>`
            : html`<span class="mono small">${x.watch_uri}</span> <span class="faint">${x.mode === "per_folder" ? "one run per folder" : "one run per batch"}, ${x.sentinel ? `after ${x.sentinel}` : `after ${Math.round(x.settle_seconds / 60)} quiet min`}</span>`}</span>
          ${x.last_error ? html`<span class="n-fail small">${ic("alert", { size: 14 })} ${x.last_error}</span>` : ""}
        </div>
        <div class="auto-status">
          ${x.kind === "schedule" ? (x.enabled ? html`<span title="${when(x.next_fire)}">Next ${until(x.next_fire)}</span>` : html`<span class="faint">Paused</span>`)
            : html`<span>${x.pending ? `${x.pending} new file${x.pending > 1 ? "s" : ""} waiting` : x.enabled ? "Watching" : "Paused"}</span>`}
          ${x.last_run_id ? html`<a class="small" href="#/runs/${x.last_run_id}">Last run ${ago(x.last_fired)}</a>` : html`<span class="faint small">No runs yet</span>`}
        </div>
        <label class="switch op-only" title="${x.enabled ? "Pause" : "Resume"}"><input type="checkbox" data-toggle="${x.kind}:${x.id}" ${x.enabled ? "checked" : ""} aria-label="Enabled"><span></span></label>
        <button class="icon-btn" data-more="${x.kind}:${x.id}" aria-label="More">${ic("more")}</button>
      </div>`)}</div>`
        : html`<div class="hero-empty bordered">${ic("automation", { size: 30, cls: "faint" })}<h2>Nothing automated yet</h2>
          <p class="muted">Run a pipeline every night, or start it as soon as the sequencer finishes uploading a run.</p>
          <div class="actions center op-only"><a class="btn" href="#/new?mode=schedule">${ic("calendar", { size: 16 })} Schedule a pipeline</a><a class="btn primary" href="#/new?mode=trigger">${ic("cloud", { size: 16 })} Watch a bucket</a></div></div>`}
    </div>`);
    $$("[data-f]", root).forEach((b) => b.onclick = () => { filter = b.dataset.f; draw(); });
    const find = (key) => { const [k, id] = key.split(":"); return [k, (k === "schedule" ? scheds : trigs).find((x) => x.id === id)]; };
    $$("[data-toggle]", root).forEach((c) => c.onchange = async () => {
      const [k, x] = find(c.dataset.toggle);
      try { await api(`/api/${k}s/${x.id}`, { method: "PUT", body: { ...x, enabled: c.checked, ignore_existing: false } }); toast(c.checked ? "Resumed" : "Paused"); draw(); }
      catch (e) { toast(e.message, "error"); c.checked = !c.checked; }
    });
    $$("[data-more]", root).forEach((b) => b.onclick = () => {
      const [k, x] = find(b.dataset.more);
      const canOp = session.me.role !== "viewer";
      menu(b, [
        { label: "Run now", icon: "play", hidden: k !== "schedule" || !canOp, run: async () => { try { const r = await api(`/api/schedules/${x.id}/run-now`, { method: "POST" }); location.hash = `#/runs/${r.id}`; } catch (e) { toast(e.message, "error"); } } },
        { label: "Check the folder now", icon: "refresh", hidden: k !== "trigger" || !canOp, run: async () => { const r = await api(`/api/triggers/${x.id}/scan`, { method: "POST" }); toast(`${r.new_files} new file(s) found`); draw(); } },
        { label: "Files seen", icon: "file", hidden: k !== "trigger", run: () => files(x) },
        { label: "Edit", icon: "settings", hidden: !canOp, run: () => (location.hash = `#/new/${x.pipeline_id}?${k}=${x.id}`) },
        { divider: true },
        { label: "Delete", icon: "trash", danger: true, hidden: !canOp, run: async () => {
          if (!(await confirmDialog({ title: `Delete “${x.name}”?`, body: "Runs it already started are kept.", confirm: "Delete", danger: true }))) return;
          await api(`/api/${k}s/${x.id}`, { method: "DELETE" }); toast("Deleted"); draw();
        } },
      ]);
    });
  }

  async function files(t) {
    const list = await api(`/api/triggers/${t.id}/files`);
    modal(html`<div class="dialog-head"><h2>Files seen by “${t.name}”</h2><button class="icon-btn" data-close aria-label="Close">${ic("x")}</button></div>
      ${list.length ? html`<div class="files">${list.map((f) => html`<div class="f static">${ic(f.kind === "sentinel" ? "check" : "file", { size: 16 })}<span class="fn mono small">${f.uri.split("/").slice(-2).join("/")}</span>
        <span class="sz">${ago(f.first_seen)}</span><span class="sz">${f.consumed_by === "preexisting" ? "was already there" : f.consumed_by ? html`<a href="#/runs/${f.consumed_by}" data-close>used by run</a>` : html`<b>waiting</b>`}</span></div>`)}</div>`
        : html`<p class="muted">No files yet.</p>`}`, { wide: true });
  }
  await draw();
}
