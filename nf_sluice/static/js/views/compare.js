// Two runs side by side: what was different (settings, parameters) and what changed (time, memory, cost).
import { api, html, ic, glyph, duration, money, bytes, originLabel, ago, features } from "../ui.js";

const fmt = (v) => (v === null || v === undefined || v === "" ? html`<span class="faint">—</span>`
  : typeof v === "object" ? html`<code>${JSON.stringify(v)}</code>` : html`<code>${String(v)}</code>`);

function delta(a, b) {
  if (typeof a !== "number" || typeof b !== "number" || !a) return "";
  const pct = Math.round(((b - a) / a) * 100);
  if (Math.abs(pct) < 5) return html`<span class="delta">±${Math.abs(pct)}%</span>`;
  return html`<span class="delta ${pct > 0 ? "up" : "down"}">${pct > 0 ? "+" : ""}${pct}%</span>`;
}

function card(r, side) {
  return html`<a class="card cmp-run" href="#/runs/${r.id}">
    <span class="cmp-side">${side}</span>
    <span class="with-glyph">${glyph(r.status, { size: 18 })}<b class="mono small">${r.run_name}</b></span>
    <span class="muted small">${r.revision ? html`${ic("branch", { size: 12 })} ${r.revision} · ` : ""}${originLabel(r.origin)} · ${ago(r.created_at)}</span>
    <span class="small">${duration(r.duration != null ? r.duration * 1000 : null)}${features.costs ? html` · ${money(r.cost)}` : ""}${r.spot === false ? " · standard VMs" : r.spot ? " · spot VMs" : ""}</span></a>`;
}

export async function mount(root, { args }) {
  const [a, b] = args;
  root.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
  let d;
  try { d = await api(`/api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`); }
  catch (e) { root.innerHTML = String(html`<div class="page"><div class="notice error">${ic("alert")}<div><b>Couldn't compare these runs.</b><p>${e.message}</p></div></div></div>`); return; }
  const diffTable = (rows, empty) => rows.length
    ? html`<div class="table-wrap"><table><thead><tr><th>Name</th><th>A</th><th>B</th></tr></thead><tbody>
        ${rows.map((r) => html`<tr><td class="mono small">${r.key}</td><td>${fmt(r.a)}</td><td>${fmt(r.b)}</td></tr>`)}</tbody></table></div>`
    : html`<p class="muted small">${empty}</p>`;
  root.innerHTML = String(html`<div class="page cmp">
    <header class="page-head"><div><h1>Compare runs</h1>
      <p class="muted">${d.same_pipeline ? d.a.pipeline_name : html`${d.a.pipeline_name} and ${d.b.pipeline_name}`}. Percentages show B relative to A.</p></div>
      <a class="btn" href="#/compare/${b}/${a}">${ic("refresh", { size: 15 })} Swap</a></header>
    <div class="cmp-head">${card(d.a, "A")}${card(d.b, "B")}</div>
    <section class="card"><h2>Settings that differ</h2>${diffTable(d.settings, "Same release, profile and extra config.")}</section>
    <section class="card"><h2>Parameters that differ</h2>${diffTable(d.params, "The parameters are identical.")}</section>
    <section class="card"><h2>Per process</h2>
      <div class="table-wrap"><table><thead><tr><th>Process</th><th class="num">Tasks A / B</th><th class="num">Median time A → B</th><th class="num">Peak memory A → B</th><th class="num">Failed A / B</th></tr></thead><tbody>
      ${d.processes.map((p) => { const x = p.a || {}, y = p.b || {}; return html`<tr>
        <td><b>${p.process}</b>${!p.a ? html` <span class="tag">only in B</span>` : !p.b ? html` <span class="tag">only in A</span>` : ""}</td>
        <td class="num">${x.tasks ?? "—"} / ${y.tasks ?? "—"}${y.cached ? html` <small class="faint">(${y.cached} cached)</small>` : ""}</td>
        <td class="num nowrap">${duration(x.median_realtime)} → ${duration(y.median_realtime)}${delta(x.median_realtime, y.median_realtime)}</td>
        <td class="num nowrap">${x.max_peak_rss ? bytes(x.max_peak_rss) : "—"} → ${y.max_peak_rss ? bytes(y.max_peak_rss) : "—"}${delta(x.max_peak_rss, y.max_peak_rss)}</td>
        <td class="num">${x.failed ?? "—"} / ${y.failed ?? "—"}</td></tr>`; })}
      </tbody></table></div></section>
  </div>`);
}
