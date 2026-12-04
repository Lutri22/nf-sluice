// Resource right-sizing table (requested vs used) with suggested config.
import { api, html, $, ic, bytes, money, copy, toast, confirmDialog, features } from "../ui.js";

const VERDICT = {
  "at-risk": ["risk", "Close to its memory limit"],
  oversized: ["save", "More than it needs"],
  ok: ["ok", "About right"],
  "not-enough-data": ["na", "Not enough data"],
};

function meter(used, req, fmt) {
  if (used == null || !req) return html`<span class="faint">—</span>`;
  const pct = Math.min(100, (used / req) * 100);
  return html`<span class="meter" title="${fmt(used)} of ${fmt(req)}"><span class="meter-bar"><i style="width:${pct}%" class="${pct > 90 ? "hot" : pct < 45 ? "cool" : ""}"></i></span><span class="meter-txt">${fmt(used)} <small>of ${fmt(req)}</small></span></span>`;
}

export function renderTuning(el, t, { pipelineId, onApplied, scopeText } = {}) {
  const rows = t.processes;
  if (!rows.length) {
    el.innerHTML = `<div class="empty-block"><p class="muted">Resource suggestions appear after tasks have finished.</p></div>`;
    return;
  }
  const fmtCpu = (v) => `${Number(v).toFixed(v < 10 ? 1 : 0)}`;
  const picks = rows.filter((r) => r.suggested);
  el.innerHTML = String(html`
    <div class="tune-summary">
      <div>
        <h3>${picks.length ? (t.saving > 0 ? (features.costs
          ? html`Could save about <b>${money(t.saving / Math.max(1, t.runs))}</b> (${t.saving_pct}%) per ${t.runs > 1 ? "run on average" : "run"}`
          : html`Could reserve about <b>${t.saving_pct}%</b> less CPU and memory per ${t.runs > 1 ? "run on average" : "run"}`)
          : "Some processes need more memory") : "Resources look about right"}</h3>
        <p class="muted small">${scopeText || ""} Based on CPU use (95th percentile) and peak memory of every finished task, with 25% memory headroom.</p>
      </div>
    </div>
    <div class="table-wrap"><table class="tune">
      <thead><tr><th>Process</th><th class="num">Tasks</th><th>CPU used</th><th>Memory used</th><th>Suggestion</th><th class="num">Saving</th></tr></thead>
      <tbody>${rows.map((r) => {
        const [cls, label] = VERDICT[r.verdict] || VERDICT.ok;
        const s = r.suggested;
        const runs = Math.max(1, t.runs);
        return html`<tr>
          <td><b>${r.process}</b><span class="verdict v-${cls}">${label}</span></td>
          <td class="num">${r.tasks}</td>
          <td>${meter(r.used.cpu_p95, r.requested.cpus, fmtCpu)}</td>
          <td>${meter(r.used.mem_peak, r.requested.memory, bytes)}</td>
          <td>${s ? html`<span class="suggest">${s.cpus !== r.requested.cpus ? html`${s.cpus} CPU${s.cpus > 1 ? "s" : ""}` : ""}${s.cpus !== r.requested.cpus && s.memory !== r.requested.memory ? ", " : ""}${s.memory !== r.requested.memory ? bytes(s.memory) : ""}</span>` : html`<span class="faint">${r.notes[0] && r.verdict !== "ok" ? r.notes[0] : "Keep"}</span>`}
</td>
          <td class="num nowrap">${r.verdict === "oversized" ? (features.costs ? money(r.saving / runs) : html`<span class="faint">less</span>`) : r.verdict === "at-risk" ? html`<span class="faint">safer</span>` : ""}</td></tr>
          ${r.notes.length && s ? html`<tr class="note-row"><td colspan="6">${ic("info", { size: 14 })} ${r.notes.join(" ")}</td></tr>` : ""}`;
      })}</tbody></table></div>
    ${t.config ? html`<div class="snippet">
      <div class="snippet-head"><b>Suggested config</b><span class="muted small">Overrides the pipeline's own settings for these processes.</span>
        <span class="spacer"></span><button class="small" id="tc-copy">${ic("copy", { size: 15 })} Copy</button>
        ${pipelineId ? html`<button class="small primary op-only" id="tc-apply">${ic("check", { size: 15 })} Use for future runs</button>` : ""}</div>
      <pre class="code">${t.config}</pre></div>` : ""}`);
  const c = $("#tc-copy", el);
  c && (c.onclick = () => copy(t.config, "Config copied"));
  const a = $("#tc-apply", el);
  a && (a.onclick = async () => {
    const ok = await confirmDialog({ title: "Use these settings for future runs?", body: "They're saved in the pipeline's extra config, replacing any earlier suggestions you applied. You can edit or remove them in the pipeline's settings.", confirm: "Save to pipeline" });
    if (!ok) return;
    try { await api(`/api/pipelines/${pipelineId}/tuning/apply`, { method: "POST", body: { config: t.config } }); toast("Saved. Future runs use the new resources."); onApplied && onApplied(); }
    catch (e) { toast(e.message, "error"); }
  });
}
