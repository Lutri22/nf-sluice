// Pipelines: list on the left, the selected pipeline (runs, presets, resources, settings) on the right.
import { api, html, esc, $, $$, ic, glyph, clock, ago, toast, modal, confirmDialog, copy, duration, runDuration, money, originLabel, features } from "../ui.js";
import { renderTuning } from "../components/tuningview.js";
import { session, refreshPipelines } from "../app.js";

const TABS = [["runs", "Runs"], ["presets", "Presets"], ["resources", "Resources"], ["settings", "Settings"]];

export async function mount(root, { args, params }) {
  let selected = args[0] || null, tab = args[1] || "runs", pipes = await refreshPipelines();
  root.innerHTML = String(html`<div class="split ${selected ? "has-detail" : ""}">
    <section class="list-pane" aria-label="Pipelines">
      <header class="pane-head"><h1>Pipelines</h1><button class="icon-btn op-only" id="add" title="Add a pipeline" aria-label="Add a pipeline">${ic("plus")}</button></header>
      <div class="pipe-list" id="list"></div>
    </section>
    <section class="detail-pane" id="detail"></section></div>`);
  const listEl = $("#list", root), detailEl = $("#detail", root);

  function drawList() {
    listEl.innerHTML = pipes.length ? pipes.map((p) => String(html`<a class="pipe-item ${p.id === selected ? "selected" : ""}" href="#/pipelines/${p.id}" data-id="${p.id}">
      <span class="pick-icon">${ic("pipeline", { size: 18 })}</span>
      <span class="ri-main"><span class="ri-top"><b>${p.name}</b>${p.last_run ? glyph(p.last_run.status, { size: 14 }) : ""}</span>
      <span class="ri-sub mono">${p.repo}</span></span></a>`)).join("")
      : `<div class="list-empty"><p>No pipelines yet.</p></div>`;
  }

  async function drawDetail() {
    root.querySelector(".split").classList.toggle("has-detail", !!selected);
    $$(".pipe-item", listEl).forEach((a) => a.classList.toggle("selected", a.dataset.id === selected));
    const p = pipes.find((x) => x.id === selected);
    if (!p) {
      detailEl.innerHTML = String(html`<div class="detail-empty"><div class="hero-empty">${ic("pipeline", { size: 30, cls: "faint" })}
        <h2>${pipes.length ? "Pick a pipeline" : "Add your first pipeline"}</h2>
        <p class="muted">Any Nextflow pipeline in Git works: nf-core pipelines like <code>nf-core/rnaseq</code>, or your own repositories.</p>
        <button class="primary op-only" id="add2">${ic("plus")} Add a pipeline</button></div></div>`);
      const a2 = $("#add2", detailEl); a2 && (a2.onclick = () => addPipeline());
      return;
    }
    detailEl.innerHTML = String(html`<article class="pipe">
      <header class="run-head">
        <a class="back" href="#/pipelines" aria-label="Back to pipelines">${ic("left")}</a>
        <div class="run-ident"><div class="run-title"><h1>${p.name}</h1>${p.default_revision ? html`<span class="tag mono">${ic("branch", { size: 13 })}${p.default_revision}</span>` : ""}</div>
          <p class="run-meta"><span class="mono">${p.repo}</span><span>${p.run_count} runs</span>${p.credential ? html`<span title="This private repository is read with the Git credential named here">${ic("shield", { size: 13 })} ${p.credential}</span>` : ""}</p></div>
        <div class="run-actions"><a class="btn primary op-only" href="#/new/${p.id}">${ic("play", { size: 16 })} New run</a></div>
      </header>
      ${p.description ? html`<p class="lede">${p.description}</p>` : ""}
      <nav class="tabs" role="tablist">${TABS.map(([k, l]) => html`<button role="tab" data-tab="${k}" aria-selected="${k === tab}">${l}</button>`)}</nav>
      <div class="tab-body" id="ptab"></div></article>`);
    $$("[data-tab]", detailEl).forEach((b) => b.onclick = () => { tab = b.dataset.tab; history.replaceState(null, "", `#/pipelines/${p.id}/${tab}`); $$("[data-tab]", detailEl).forEach((x) => x.setAttribute("aria-selected", x === b)); drawTab(p); });
    drawTab(p);
  }

  async function drawTab(p) {
    const el = $("#ptab", detailEl);
    el.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span></div>`;
    if (tab === "runs") {
      const runs = await api(`/api/runs?pipeline_id=${p.id}&limit=50`);
      el.innerHTML = runs.length ? String(html`<div class="table-wrap"><table><thead><tr><th>Run</th><th>Started</th><th class="num">Duration</th>${features.costs ? html`<th class="num">Cost</th>` : ""}</tr></thead><tbody>
        ${runs.map((r) => html`<tr class="clickable" data-href="#/runs/${r.id}"><td><span class="with-glyph">${glyph(r.status, { size: 16 })}<span><b class="mono small">${r.run_name}</b><span class="sub">${originLabel(r.origin)}</span></span></span></td>
          <td class="small">${clock(r.created_at)}</td><td class="num small">${duration(runDuration(r))}</td>${features.costs ? html`<td class="num small">${money(r.cost?.estimate)}</td>` : ""}</tr>`)}</tbody></table></div>`)
        : `<div class="empty-block"><p class="muted">No runs yet.</p></div>`;
      $$("tr[data-href]", el).forEach((tr) => tr.onclick = () => (location.hash = tr.dataset.href));
    } else if (tab === "presets") {
      const presets = await api(`/api/pipelines/${p.id}/presets`);
      el.innerHTML = presets.length ? String(html`<div class="preset-list">${presets.map((x) => html`<div class="preset">
          <div class="preset-main"><b>${x.name}</b><span class="muted small">${Object.keys(x.params).length} parameters${x.profile ? `, profile ${x.profile}` : ""}. Saved by ${(x.updated_by || "").split("@")[0]} ${ago(x.updated_at)}</span>
            <code class="preset-params">${Object.entries(x.params).map(([k, v]) => `--${k} ${typeof v === "object" ? JSON.stringify(v) : v}`).join("  ")}</code></div>
          <div class="actions"><a class="btn small op-only" href="#/new/${p.id}?preset=${x.id}">${ic("play", { size: 15 })} Use</a><button class="icon-btn sm op-only" data-del="${x.id}" aria-label="Delete preset">${ic("trash", { size: 16 })}</button></div></div>`)}</div>`)
        : String(html`<div class="empty-block"><p class="muted">Presets save a set of parameters you use often, like a reference genome and aligner. Create one from the launch form's Presets menu.</p><a class="btn op-only" href="#/new/${p.id}">Open launch form</a></div>`);
      $$("[data-del]", el).forEach((b) => b.onclick = async () => {
        if (!(await confirmDialog({ title: "Delete this preset?", body: "Runs that used it keep their parameters.", confirm: "Delete", danger: true }))) return;
        await api(`/api/presets/${b.dataset.del}`, { method: "DELETE" }); toast("Preset deleted"); drawTab(p);
      });
    } else if (tab === "resources") {
      try {
        const t = await api(`/api/pipelines/${p.id}/tuning?last=10`);
        el.innerHTML = `<section class="card wide"><div id="tune"></div>${t.applied ? `<p class="faint small pad-top">${ic("check", { size: 14 })} Suggestions have been applied to this pipeline's settings. New suggestions reflect runs since then.</p>` : ""}</section>`;
        renderTuning($("#tune", el), t, { pipelineId: p.id, scopeText: t.runs ? `Across the last ${t.runs} successful run${t.runs > 1 ? "s" : ""}.` : "", onApplied: () => drawTab(p) });
      } catch (e) { el.innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    } else if (tab === "settings") {
      el.innerHTML = String(html`<form class="card narrow-form" id="pf">
        <div class="field"><label for="p-repo">Repository</label><input id="p-repo" value="${p.repo}" spellcheck="false"></div>
        <div class="grid-2"><div class="field"><label for="p-name">Name</label><input id="p-name" value="${p.name}"></div>
          <div class="field"><label for="p-rev">Default revision</label><input id="p-rev" value="${p.default_revision}" placeholder="Latest release"></div></div>
        <div class="field"><label for="p-desc">Description</label><input id="p-desc" value="${p.description}"></div>
        <div class="field"><label for="p-prof">Default profile</label><input id="p-prof" value="${p.default_profile}" placeholder="e.g. docker"></div>
        <div class="field"><label for="p-cfg">Extra Nextflow config for every run</label><textarea id="p-cfg" rows="8">${p.extra_config}</textarea><p class="hint">Resource suggestions you apply are kept here between the nf-sluice tuning markers.</p></div>
        <div class="form-foot"><button type="button" class="link-danger admin-only" id="p-del">Remove pipeline</button><span class="spacer"></span><button class="primary op-only">Save settings</button></div></form>`);
      $("#pf", el).onsubmit = async (e) => {
        e.preventDefault();
        try {
          await api(`/api/pipelines/${p.id}`, { method: "PUT", body: { repo: $("#p-repo", el).value, name: $("#p-name", el).value, description: $("#p-desc", el).value,
            default_revision: $("#p-rev", el).value, default_profile: $("#p-prof", el).value, extra_config: $("#p-cfg", el).value, default_params: p.default_params || {} } });
          toast("Settings saved"); pipes = await refreshPipelines(); drawList(); drawDetail();
        } catch (err) { toast(err.message, "error"); }
      };
      $("#p-del", el).onclick = async () => {
        if (!(await confirmDialog({ title: `Remove ${p.name}?`, body: "Its runs stay in the history. Schedules and triggers for it stop working.", confirm: "Remove", danger: true }))) return;
        await api(`/api/pipelines/${p.id}`, { method: "DELETE" }); toast("Pipeline removed"); pipes = await refreshPipelines(); location.hash = "#/pipelines";
      };
    }
  }

  function addPipeline() {
    const m = modal(html`<div class="dialog-head"><h2>Add a pipeline</h2><button class="icon-btn" data-close aria-label="Close">${ic("x")}</button></div>
      <form id="af"><div class="field"><label for="a-repo">Repository</label><input id="a-repo" placeholder="nf-core/rnaseq" spellcheck="false" autofocus required>
        <p class="hint">GitHub <code>owner/repo</code>, any Git URL, or a path on this machine. Private repositories need a token on the server.</p></div>
        <div class="chips mb">${["nf-core/rnaseq", "nf-core/sarek", "nf-core/fetchngs", "nf-core/scrnaseq"].map((r) => html`<button type="button" class="chip" data-r="${r}">${r}</button>`)}</div>
        <div class="field"><label for="a-name">Name <span class="faint">(optional)</span></label><input id="a-name" placeholder="Taken from the repository"></div>
        <div class="dialog-foot"><button type="button" data-close>Cancel</button><button class="primary" id="a-go">Add pipeline</button></div></form>`);
    $$("[data-r]", m.box).forEach((b) => b.onclick = () => { $("#a-repo", m.box).value = b.dataset.r; });
    $("#af", m.box).onsubmit = async (e) => {
      e.preventDefault();
      const btn = $("#a-go", m.box);
      btn.disabled = true; btn.textContent = "Reading repository…";
      try {
        const p = await api("/api/pipelines", { method: "POST", body: { repo: $("#a-repo", m.box).value, name: $("#a-name", m.box).value } });
        m.close(); toast(`Added ${p.name}`); pipes = await refreshPipelines(); location.hash = `#/pipelines/${p.id}`;
      } catch (err) { toast(err.message, "error"); btn.disabled = false; btn.textContent = "Add pipeline"; }
    };
  }

  $("#add", root).onclick = () => addPipeline();
  drawList();
  await drawDetail();
  if (params.add) { history.replaceState(null, "", "#/pipelines"); addPipeline(); }
  return {
    async update({ args: a, params: p2 }) {
      if (p2.add) return false;
      selected = a[0] || null; tab = a[1] || "runs";
      await drawDetail();
    },
  };
}
