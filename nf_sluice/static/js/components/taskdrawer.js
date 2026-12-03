// Slide-over panel with everything about one task: why it failed, its script, logs.
import { api, html, esc, $, $$, drawer, ic, glyph, duration, bytes, copy, shortProcess, TASK_CLASS } from "../ui.js";
import { session } from "../app.js";

export const EXIT_HINTS = {
  137: "Exit 137 means the task was killed, most often because it ran out of memory. The Resources tab suggests better memory settings.",
  143: "Exit 143 means the task was terminated, usually by a time limit or because its VM was reclaimed.",
  127: "Exit 127 means a command wasn't found. The tool is probably missing from the task's container.",
  126: "Exit 126 means a command couldn't be executed (permissions or wrong file type).",
  50001: "Google Batch reclaimed the spot VM running this task. Nextflow can retry it automatically with errorStrategy 'retry'.",
};

export function batchUrl(t) {
  const cfg = session.me.config;
  return t.native_id && cfg.project && cfg.executor === "google-batch"
    ? `https://console.cloud.google.com/batch/jobsDetail/regions/${cfg.region}/jobs/${encodeURIComponent(t.native_id)}/details?project=${cfg.project}` : null;
}

export async function openTask(runId, task) {
  const failed = task.status === "FAILED";
  const files = [[".command.err", "Error output"], [".command.out", "Output"], [".command.sh", "Script"], [".command.log", "Log"]];
  let cur = failed ? ".command.err" : ".command.sh";
  const used = task.peak_rss && task.memory ? Math.round((task.peak_rss / task.memory) * 100) : null;
  const d = drawer(html`
    <header class="drawer-head">
      <div>
        <div class="eyebrow-row"><span class="dot ${TASK_CLASS[task.status] || ""}"></span>${(task.status || "").toLowerCase()}${task.exit && task.exit !== 0 ? html`, exit ${task.exit}` : ""}${task.attempt > 1 ? html`, attempt ${task.attempt}` : ""}</div>
        <h2>${shortProcess(task.process)}${task.tag ? html` <span class="muted">${task.tag}</span>` : ""}</h2>
        <p class="mono small faint">${task.process}</p>
      </div>
      <button class="icon-btn" data-close aria-label="Close">${ic("x")}</button>
    </header>
    ${failed && EXIT_HINTS[task.exit] ? html`<div class="notice warn">${ic("info")}<p>${EXIT_HINTS[task.exit]}</p></div>` : ""}
    <dl class="stats">
      <div><dt>Run time</dt><dd>${duration(task.realtime || (task.start ? Date.now() - task.start : null))}</dd></div>
      <div><dt>CPUs</dt><dd>${task.cpus ?? "—"}${task.pct_cpu != null ? html` <small>${(task.pct_cpu / 100).toFixed(1)} used</small>` : ""}</dd></div>
      <div><dt>Memory</dt><dd>${bytes(task.memory)}${task.peak_rss ? html` <small>${bytes(task.peak_rss)} peak${used != null ? `, ${used}%` : ""}</small>` : ""}</dd></div>
      <div><dt>Machine</dt><dd>${task.machine_type || "—"}${task.price_model ? html` <small>${task.price_model}</small>` : ""}</dd></div>
    </dl>
    <div class="kv-list">
      ${task.workdir ? html`<div><span>Work directory</span><code>${task.workdir}</code><button class="icon-btn sm" data-copy="${task.workdir}" aria-label="Copy path">${ic("copy", { size: 15 })}</button></div>` : ""}
      ${task.container ? html`<div><span>Container</span><code>${task.container}</code></div>` : ""}
      ${task.hash ? html`<div><span>Hash</span><code>${task.hash}</code></div>` : ""}
      ${batchUrl(task) ? html`<div><span>Batch job</span><a href="${batchUrl(task)}" target="_blank" rel="noopener">${task.native_id} ${ic("external", { size: 13 })}</a></div>`
        : task.native_id && session.me.config.hpc ? html`<div><span>Cluster job</span><span class="mono">${task.native_id}</span></div>` : ""}
    </div>
    <div class="seg-tabs" role="tablist">${files.map(([f, l]) => html`<button role="tab" data-file="${f}" aria-selected="${f === cur}">${l}</button>`)}</div>
    <pre class="file-view" id="fv" tabindex="0"></pre>
    <div class="file-actions"><button class="ghost small" id="fv-copy">${ic("copy", { size: 15 })} Copy</button></div>`, { label: "Task details" });
  const fv = $("#fv", d.box);
  let text = "";
  async function show(name) {
    cur = name;
    $$("[data-file]", d.box).forEach((b) => b.setAttribute("aria-selected", b.dataset.file === name));
    fv.innerHTML = `<span class="faint">Loading…</span>`;
    try {
      const r = await api(`/api/runs/${runId}/tasks/${task.task_id}/file?name=${encodeURIComponent(name)}`);
      text = r.text || "";
      fv.innerHTML = r.missing ? `<span class="faint">${task.workdir ? "This file isn't available (yet), or the work directory has been cleaned up." : "This task has no work directory yet."}</span>`
        : text.trim() ? (r.truncated ? `<span class="faint">… showing the last 200 KB</span>\n` : "") + esc(text) : `<span class="faint">Empty.</span>`;
    } catch (e) { fv.innerHTML = `<span class="faint">${esc(e.message)}</span>`; }
  }
  $$("[data-file]", d.box).forEach((b) => b.onclick = () => show(b.dataset.file));
  $$("[data-copy]", d.box).forEach((b) => b.onclick = () => copy(b.dataset.copy, "Path copied"));
  $("#fv-copy", d.box).onclick = () => copy(text, "Copied");
  show(cur);
  return d;
}
