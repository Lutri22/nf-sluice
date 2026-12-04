// New run: choose a pipeline, fill in its schema-driven form, check, then launch now,
// on a schedule, or whenever new data lands in a bucket.
import { api, html, esc, $, $$, ic, icon, toast, when, clock, glyph, menu, drawer, promptDialog, humanCron, plural } from "../ui.js";
import { renderSchemaForm, renderJsonForm } from "../components/schemaform.js";
import { pickPath, buildSamplesheet } from "../components/picker.js";
import { session, refreshPipelines } from "../app.js";

const CRON_PRESETS = [["0 2 * * *", "Nightly"], ["0 6 * * 1-5", "Weekday mornings"], ["0 3 * * 1", "Mondays"], ["0 */6 * * *", "Every 6 hours"]];

export async function mount(root, { args, params: q }) {
  if (!args[0]) return chooser(root, q);
  return composer(root, args[0], q);
}

// ------------------------------------------------------------------ step 1
async function chooser(root, q) {
  const pipes = await refreshPipelines();
  const suffix = q.mode ? `?mode=${q.mode}` : "";
  const title = q.mode === "schedule" ? "Schedule a pipeline" : q.mode === "trigger" ? "Run a pipeline when new data arrives" : "New run";
  root.innerHTML = String(html`<div class="page narrow">
    <header class="page-head"><div><h1>${title}</h1><p class="muted">Which pipeline?</p></div></header>
    ${pipes.length > 6 ? html`<label class="search-field big">${ic("search")}<input type="search" id="pq" placeholder="Find a pipeline" aria-label="Find a pipeline" autofocus></label>` : ""}
    <div class="pick-list" id="pl">${pipes.map((p) => html`<a class="pick" href="#/new/${p.id}${suffix}" data-name="${(p.name + " " + p.repo).toLowerCase()}">
      <span class="pick-icon">${ic("pipeline")}</span>
      <span class="pick-main"><b>${p.name}</b><small>${p.description || p.repo}</small></span>
      <span class="pick-meta">${p.last_run ? html`${glyph(p.last_run.status, { size: 14 })} ${clock(p.last_run.created_at)}` : html`<span class="faint">Never run</span>`}</span>
      ${ic("right", { cls: "faint" })}</a>`)}
      <a class="pick add" href="#/pipelines?add=1"><span class="pick-icon">${ic("plus")}</span><span class="pick-main"><b>Add a pipeline</b><small>From GitHub (nf-core or your own) or any Git URL</small></span></a>
    </div></div>`);
  const pq = $("#pq", root);
  pq && (pq.oninput = () => $$(".pick[data-name]", root).forEach((a) => (a.hidden = !a.dataset.name.includes(pq.value.toLowerCase()))));
}

// ------------------------------------------------------------------ step 2
async function composer(root, pid, q) {
  const pipeline = (session.pipelines.length ? session.pipelines : await refreshPipelines()).find((p) => p.id === pid)
    || (await refreshPipelines()).find((p) => p.id === pid);
  if (!pipeline) throw new Error("That pipeline doesn't exist (any more).");
  const cfg = session.me.config;
  let seed = { params: { ...(pipeline.default_params || {}) }, revision: pipeline.default_revision, profile: pipeline.default_profile || "", extra_config: "", labels: [] };
  let mode = q.mode || "now", editing = null, presetName = null;
  if (q.from) {
    const r = await api(`/api/runs/${q.from}`);
    seed = { params: r.params || {}, revision: r.revision, profile: r.profile || "", extra_config: r.extra_config || "", labels: r.labels || [] };
  } else if (q.schedule) {
    editing = (await api("/api/schedules")).find((s) => s.id === q.schedule);
    if (editing) { mode = "schedule"; seed = { ...seed, ...editing }; }
  } else if (q.trigger) {
    editing = (await api("/api/triggers")).find((t) => t.id === q.trigger);
    if (editing) { mode = "trigger"; seed = { ...seed, ...editing }; }
  }
  let presets = await api(`/api/pipelines/${pid}/presets`).catch(() => []);
  if (q.preset) {
    const p = presets.find((x) => x.id === q.preset);
    if (p) { seed = { ...seed, params: { ...seed.params, ...p.params }, profile: p.profile || seed.profile, revision: p.revision || seed.revision }; presetName = p.name; }
  }

  root.innerHTML = String(html`<div class="composer">
    <header class="composer-head">
      <a class="back" href="#/new" aria-label="Choose another pipeline">${ic("left")}</a>
      <div class="ch-title"><h1>${editing ? (mode === "schedule" ? "Edit schedule" : "Edit trigger") : pipeline.name}</h1>
        <p class="muted small mono">${editing ? pipeline.name + ", " : ""}${pipeline.repo}</p></div>
      <div class="ch-tools">
        <label class="rev">${ic("branch", { size: 16 })}<select id="rev" aria-label="Revision"><option value="${seed.revision || ""}">${seed.revision || "Default branch"}</option></select></label>
        <button id="b-presets">${ic("preset", { size: 16 })} <span id="preset-label">${presetName || "Presets"}</span>${ic("down", { size: 14 })}</button>
        <button class="icon-btn" id="b-reload" title="Re-read the schema from Git" aria-label="Reload schema">${ic("refresh")}</button>
      </div>
    </header>
    <div class="composer-body">
      <nav class="section-nav" id="snav" aria-label="Sections"></nav>
      <div class="composer-form">
        <div id="params"><div class="loading"><span class="dots"><i></i><i></i><i></i></span></div></div>
        <section class="form-section" id="sec-_options" data-group="_options">
          <header><h2>Run options</h2></header>
          <div class="field"><div class="f-head"><label>Profiles</label><code class="f-flag">-profile</code></div><div class="chips" id="profiles"></div>
            <input id="profile" value="${seed.profile}" placeholder="Comma-separated, e.g. docker,test" spellcheck="false" class="mt"></div>
          <div class="field"><div class="f-head"><label for="labels">Labels</label></div><input id="labels" value="${(seed.labels || []).join(", ")}" placeholder="project-x, urgent"><p class="hint">Make runs easy to find later.</p></div>
          <div class="field"><div class="f-head"><label for="xcfg">Extra Nextflow config</label><code class="f-flag">-c</code></div>
            <textarea id="xcfg" placeholder="process { withName: 'STAR_ALIGN' { cpus = 16 } }">${seed.extra_config || ""}</textarea>
            <p class="hint">Added after nf-sluice's executor settings and the pipeline's saved config.</p></div>
          ${cfg.email_notify ? html`<label class="switch"><input type="checkbox" id="notify-me" checked><span></span>Email me when it finishes</label>` : ""}
        </section>
        <section class="form-section when-section" id="sec-_when" data-group="_when"></section>
      </div>
    </div>
    <footer class="action-bar">
      <div class="seg" role="group" aria-label="When to run">
        <button type="button" data-mode="now">${ic("play", { size: 15 })} Now</button>
        <button type="button" data-mode="schedule">${ic("calendar", { size: 15 })} Schedule</button>
        <button type="button" data-mode="trigger">${ic("cloud", { size: 15 })} On new data</button>
      </div>
      <span class="ab-summary muted small">${cfg.executor === "google-batch" ? `Google Batch, ${cfg.region}${cfg.spot ? ", spot VMs" : ""}`
        : cfg.hpc ? `${cfg.executor.toUpperCase()}${cfg.queue ? `, queue ${cfg.queue}` : ""}` : `Executor: ${cfg.executor}`}</span>
      <span class="spacer"></span>
      <button id="b-check">${ic("shield", { size: 16 })} Check</button>
      <button class="primary op-only" id="b-go"></button>
    </footer>
  </div>`);

  let form = null, meta = null, lastReport = null;

  // ---- when / mode
  function drawWhen() {
    const el = $("#sec-_when", root);
    el.hidden = mode === "now";
    $$("[data-mode]", root).forEach((b) => b.setAttribute("aria-pressed", b.dataset.mode === mode));
    $("#b-go", root).innerHTML = icon(mode === "now" ? "play" : mode === "schedule" ? "calendar" : "cloud", { size: 16 }) + " " +
      ({ now: "Launch run", schedule: q.schedule ? "Save schedule" : "Create schedule", trigger: q.trigger ? "Save trigger" : "Create trigger" }[mode]);
    if (mode === "schedule") {
      const s = mode === "schedule" && editing && q.schedule ? editing : {};
      el.innerHTML = String(html`<header><h2>Schedule</h2><p class="muted">The run starts automatically with the parameters above.</p></header>
        <div class="grid-2"><div class="field"><label for="s-name">Name</label><input id="s-name" value="${s.name || `${pipeline.name} nightly`}"></div>
          <div class="field"><label for="s-tz">Time zone</label><input id="s-tz" value="${s.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone}"></div></div>
        <div class="field"><div class="f-head"><label for="s-cron">When</label><code class="f-flag">cron</code></div>
          <div class="chips mb">${CRON_PRESETS.map(([c, l]) => html`<button type="button" class="chip" data-cron="${c}">${l}</button>`)}</div>
          <input id="s-cron" class="mono" value="${s.cron || "0 2 * * *"}" spellcheck="false"><p class="hint" id="s-next"></p></div>
        <label class="switch"><input type="checkbox" id="s-skip" ${s.skip_if_running === false ? "" : "checked"}><span></span>Skip if the previous run is still going</label>`);
      $$("[data-cron]", el).forEach((b) => b.onclick = () => { $("#s-cron", el).value = b.dataset.cron; previewCron(); });
      ["#s-cron", "#s-tz"].forEach((s2) => $(s2, el).addEventListener("input", previewCron));
      previewCron();
    } else if (mode === "trigger") {
      const t = editing && q.trigger ? editing : {};
      el.innerHTML = String(html`<header><h2>Start when new data arrives</h2><p class="muted">nf-sluice watches a folder. When new FASTQs land, it builds a samplesheet that follows this pipeline's schema and starts a run.</p></header>
        <div class="grid-2"><div class="field"><label for="t-name">Name</label><input id="t-name" value="${t.name || `${pipeline.name} on new data`}"></div>
          <div class="field"><label for="t-param">Pass the data as</label><input id="t-param" class="mono" value="${t.input_param || "input"}"></div></div>
        <div class="field"><label for="t-watch">Folder to watch</label><div class="path-input"><span class="pi-icon">${ic("folder", { size: 16 })}</span><input id="t-watch" value="${t.watch_uri || ""}" placeholder="gs://sequencer-output/runs/" spellcheck="false"><button type="button" class="small" id="t-browse">Browse</button></div></div>
        <div class="field"><label>Start</label><div class="seg" id="t-mode">
          <button type="button" data-v="per_folder" aria-pressed="${(t.mode || "per_folder") === "per_folder"}">One run per new subfolder</button>
          <button type="button" data-v="batch" aria-pressed="${t.mode === "batch"}">One run per batch of files</button></div></div>
        <div class="grid-3">
          <div class="field"><label for="t-pat">Data files</label><input id="t-pat" class="mono" value="${t.pattern || "*.fastq.gz"}"></div>
          <div class="field"><label for="t-sentinel">Wait for file</label><input id="t-sentinel" class="mono" value="${t.sentinel ?? "CopyComplete.txt"}" placeholder="optional"></div>
          <div class="field"><label for="t-settle">Or quiet for (min)</label><input id="t-settle" type="number" min="0" value="${t.settle_seconds != null ? Math.round(t.settle_seconds / 60) : 10}"></div></div>
        <label class="switch"><input type="checkbox" id="t-sheet" ${t.build_samplesheet === false ? "" : "checked"}><span></span>Build a samplesheet (otherwise pass the folder path)</label>
        ${!(editing && q.trigger) ? html`<label class="switch"><input type="checkbox" id="t-ignore" checked><span></span>Ignore files that are already there</label>` : ""}`);
      $("#t-browse", el).onclick = async () => { const u = await pickPath({ kind: "dir", start: $("#t-watch", el).value }); if (u) $("#t-watch", el).value = u; };
      $$("#t-mode button", el).forEach((b) => b.onclick = () => $$("#t-mode button", el).forEach((x) => x.setAttribute("aria-pressed", x === b)));
    }
    drawNav();
  }
  async function previewCron() {
    const out = $("#s-next", root);
    if (!out) return;
    try {
      const r = await api("/api/schedules/preview", { method: "POST", body: { cron: $("#s-cron", root).value, timezone: $("#s-tz", root).value } });
      out.textContent = `${humanCron($("#s-cron", root).value)}. Next: ${r.next.slice(0, 3).map((t) => when(t)).join(", ")}`;
      out.classList.remove("err-text");
    } catch (e) { out.textContent = e.message; out.classList.add("err-text"); }
  }
  $$("[data-mode]", root).forEach((b) => b.onclick = () => { mode = b.dataset.mode; drawWhen(); if (mode !== "now") $("#sec-_when", root).scrollIntoView({ behavior: "smooth", block: "start" }); });

  // ---- section nav
  function drawNav(errCounts = {}) {
    const groups = form ? form.groups : [];
    const items = [...groups.map((g) => [g.key, g.title || g.key]), ["_options", "Run options"], ...(mode !== "now" ? [["_when", mode === "schedule" ? "Schedule" : "New data"]] : [])];
    $("#snav", root).innerHTML = items.map(([k, l]) => `<a href="#" data-sec="${esc(k)}">${esc(l)}${errCounts[k] ? `<span class="bubble">${errCounts[k]}</span>` : ""}</a>`).join("");
    $$("[data-sec]", root).forEach((a) => a.onclick = (e) => { e.preventDefault(); $(`#sec-${CSS.escape(a.dataset.sec)}`, root)?.scrollIntoView({ behavior: "smooth", block: "start" }); });
  }

  // ---- revisions, schema
  api(`/api/pipelines/${pid}/revisions`).then((r) => {
    const sel = $("#rev", root), cur = sel.value;
    sel.innerHTML = String(html`${r.tags.length ? html`<optgroup label="Releases">${r.tags.map((t) => html`<option ${t.name === cur ? "selected" : ""}>${t.name}</option>`)}</optgroup>` : ""}
      <optgroup label="Branches">${r.branches.map((b) => html`<option ${b.name === cur ? "selected" : ""}>${b.name}</option>`)}</optgroup>`);
    if (cur && ![...sel.options].some((o) => o.value === cur)) sel.insertAdjacentHTML("afterbegin", `<option selected>${esc(cur)}</option>`);
  }).catch(() => {});

  async function loadMeta(revision, values, refresh = false) {
    const box = $("#params", root);
    box.innerHTML = `<div class="loading"><span class="dots"><i></i><i></i><i></i></span><span class="muted small">Reading ${esc(revision || "the default branch")}…</span></div>`;
    try {
      meta = await api(`/api/pipelines/${pid}/meta?revision=${encodeURIComponent(revision || "")}${refresh ? "&refresh=true" : ""}`);
    } catch (e) {
      meta = { profiles: [], input_schemas: {} };
      form = renderJsonForm(box, values);
      box.insertAdjacentHTML("afterbegin", `<div class="notice error">${icon("alert")}<p>${esc(e.message)}</p></div>`);
      drawNav(); return;
    }
    const opts = {
      inputSchemas: meta.input_schemas || {},
      skipRequired: () => (mode === "trigger" ? [$("#t-param", root)?.value || "input"] : []),
      onBrowse: async (name, kind) => { const cur = form.collect()[name] || ""; const u = await pickPath({ kind, start: cur.replace(/[^/]*$/, "") }); if (u) form.set(name, u); },
      onSheet: async (name) => { const u = await buildSamplesheet({ name: pipeline.name, sheetSchema: (meta.input_schemas || {})[name] }); if (u) form.set(name, u); },
    };
    form = meta.schema ? renderSchemaForm(box, meta.schema, values, opts) : renderJsonForm(box, values);
    if (meta.schema_error) box.insertAdjacentHTML("afterbegin", `<div class="notice warn">${icon("info")}<p>${esc(meta.schema_error)}</p></div>`);
    const prof = $("#profiles", root);
    const active = () => $("#profile", root).value.split(",").map((s) => s.trim()).filter(Boolean);
    prof.innerHTML = meta.profiles.length ? meta.profiles.map((p) => `<button type="button" class="chip" data-p="${esc(p)}" aria-pressed="${active().includes(p)}">${esc(p)}</button>`).join("") : `<span class="faint small">No profiles in nextflow.config</span>`;
    $$("[data-p]", prof).forEach((b) => b.onclick = () => {
      let a = active();
      a = a.includes(b.dataset.p) ? a.filter((x) => x !== b.dataset.p) : [...a, b.dataset.p];
      $("#profile", root).value = a.join(",");
      $$("[data-p]", prof).forEach((x) => x.setAttribute("aria-pressed", a.includes(x.dataset.p)));
    });
    drawNav();
  }
  const values = () => { try { return form ? form.collect() : seed.params; } catch { return seed.params; } };
  $("#rev", root).onchange = (e) => loadMeta(e.target.value, values());
  $("#b-reload", root).onclick = async () => { await loadMeta($("#rev", root).value, values(), true); toast("Schema reloaded from Git"); };

  // ---- presets
  $("#b-presets", root).onclick = (e) => menu(e.currentTarget, [
    ...presets.map((p) => ({ label: p.name, icon: "preset", run: () => applyPreset(p) })),
    ...(presets.length ? [{ divider: true }] : []),
    { label: "Save these settings as a preset…", icon: "plus", run: savePreset, hidden: session.me.role === "viewer" },
    { label: "Manage presets", icon: "settings", run: () => (location.hash = `#/pipelines/${pid}/presets`), hidden: !presets.length },
  ]);
  async function applyPreset(p) {
    presetName = p.name;
    $("#preset-label", root).textContent = p.name;
    if (p.profile) $("#profile", root).value = p.profile;
    if (p.revision && p.revision !== $("#rev", root).value) $("#rev", root).value = p.revision;
    await loadMeta($("#rev", root).value, { ...values(), ...p.params });
    toast(`Applied “${p.name}”`);
  }
  async function savePreset() {
    let params;
    try { params = form.collect(); } catch { toast("Fix the JSON in Other parameters first", "error"); return; }
    for (const k of Object.keys(params)) if (/^(input|outdir)$/.test(k)) delete params[k];  // run-specific
    const name = await promptDialog({ title: "Save as preset", label: "Preset name", value: presetName || "", hint: `Saves ${plural(Object.keys(params).length, "parameter")} and the profile. Input and output paths are left out because they change every run.` });
    if (!name) return;
    try {
      await api(`/api/pipelines/${pid}/presets`, { method: "POST", body: { name, params, profile: $("#profile", root).value.trim(), revision: "" } });
      presets = await api(`/api/pipelines/${pid}/presets`);
      presetName = name; $("#preset-label", root).textContent = name;
      toast(`Preset “${name}” saved`);
    } catch (e) { toast(e.message, "error"); }
  }

  // ---- check + submit
  const inputParam = () => (mode === "trigger" ? ($("#t-param", root)?.value.trim() || "input") : null);

  async function check() {
    const quick = form.quickCheck();
    if (!quick.ok && mode !== "trigger") return { ok: false, local: true, errors: [], warnings: [], count: quick.count };
    let params;
    try { params = form.collect(); } catch { return { ok: false, local: true, errors: [], warnings: [], count: 1 }; }
    const rep = await api("/api/runs/validate", { method: "POST", body: { pipeline_id: pid, revision: $("#rev", root).value, params, profile: $("#profile", root).value.trim(), skip: inputParam() ? [inputParam()] : [] } });
    form.clearErrors();
    const perGroup = {};
    const groupOf = (name) => (form.groups.find((g) => g.properties && g.properties[name]) || {}).key;
    const sheetErrs = {};
    for (const e of rep.errors) {
      if (e.row || /samplesheet/i.test(e.message)) { sheetErrs[e.param] = (sheetErrs[e.param] || 0) + 1; continue; }
      if (e.param && form.markError(e.param, e.message)) { const g = groupOf(e.param); if (g) perGroup[g] = (perGroup[g] || 0) + 1; }
    }
    for (const [param, n] of Object.entries(sheetErrs)) {
      if (form.markError(param, `The samplesheet has ${plural(n, "problem")}. Open the check for details.`)) { const g = groupOf(param); if (g) perGroup[g] = (perGroup[g] || 0) + n; }
    }
    drawNav(perGroup);
    lastReport = rep;
    return rep;
  }

  function showReport(rep, { onLaunch } = {}) {
    const groups = {};
    rep.errors.forEach((e) => { const k = e.row ? `Samplesheet (--${e.param})` : "Parameters"; (groups[k] = groups[k] || []).push(e); });
    const d = drawer(html`<header class="drawer-head"><div>
        <div class="check-badge ${rep.ok ? "ok" : "bad"}">${ic(rep.ok ? "check_circle" : "alert", { size: 22 })}</div>
        <h2>${rep.ok ? (rep.warnings.length ? "Ready, with a few things to look at" : "Ready to launch") : `${plural(rep.errors.length, "problem")} to fix`}</h2>
        <p class="muted small">Checked against the pipeline's own JSON schemas: ${plural(rep.checked.params || 0, "parameter")}${rep.checked.samplesheet_rows ? `, ${plural(rep.checked.samplesheet_rows, "samplesheet row")}` : ""}${rep.checked.files ? `, ${plural(rep.checked.files, "file")} looked up` : ""}.</p></div>
        <button class="icon-btn" data-close aria-label="Close">${ic("x")}</button></header>
      ${Object.entries(groups).map(([g, es]) => html`<h3 class="check-group">${g}</h3><ul class="check-list">${es.map((e) => html`<li><button data-focus="${e.param}">${ic("x", { size: 14, cls: "bad" })}<span>${e.param && !e.row ? html`<code>--${e.param}</code> ` : ""}${e.row ? html`<b>Row ${e.row}</b>${e.column ? html` <code>${e.column}</code>` : ""}: ` : ""}${e.message}</span></button></li>`)}</ul>`)}
      ${rep.warnings.length ? html`<h3 class="check-group">Worth a look</h3><ul class="check-list">${rep.warnings.map((w) => html`<li><button data-focus="${w.param}">${ic("info", { size: 14, cls: "warn" })}<span>${w.param ? html`<code>--${w.param}</code> ` : ""}${w.message}</span></button></li>`)}</ul>` : ""}
      <div class="drawer-foot">
        ${!rep.ok && session.me.role !== "viewer" && onLaunch ? html`<button class="link-danger" id="anyway">Launch anyway</button>` : ""}
        <span class="spacer"></span>
        ${rep.ok && onLaunch ? html`<button data-close>Not yet</button><button class="primary" id="go2">${ic("play", { size: 16 })} ${mode === "now" ? "Launch run" : "Save"}</button>` : html`<button class="primary" data-close>Fix them</button>`}
      </div>`, { label: "Pre-run check" });
    $$("[data-focus]", d.box).forEach((b) => b.onclick = () => { if (b.dataset.focus) { d.close(); form.focus(b.dataset.focus); } });
    const go2 = $("#go2", d.box);
    go2 && (go2.onclick = () => { d.close(); onLaunch(false); });
    const any = $("#anyway", d.box);
    any && (any.onclick = () => { d.close(); onLaunch(true); });
  }

  $("#b-check", root).onclick = async () => {
    const btn = $("#b-check", root);
    btn.disabled = true;
    try {
      const rep = await check();
      if (rep.local) toast(`${plural(rep.count, "field")} need${rep.count === 1 ? "s" : ""} attention`, "error");
      else showReport(rep);
    } catch (e) { toast(e.message, "error"); }
    btn.disabled = false;
  };

  $("#b-go", root).onclick = async () => {
    const btn = $("#b-go", root);
    btn.disabled = true;
    try {
      const rep = await check();
      if (rep.local) { toast(`${plural(rep.count, "field")} need${rep.count === 1 ? "s" : ""} attention`, "error"); return; }
      if (!rep.ok || rep.warnings.length) showReport(rep, { onLaunch: submit });
      else await submit(false);
    } catch (e) { toast(e.message, "error"); }
    finally { btn.disabled = false; }
  };

  async function submit(force) {
    let params;
    try { params = form.collect(); } catch { toast("Other parameters isn't valid JSON", "error"); return; }
    const base = { pipeline_id: pid, revision: $("#rev", root).value, profile: $("#profile", root).value.trim(), params };
    try {
      if (mode === "now") {
        const run = await api("/api/runs", { method: "POST", body: { ...base, extra_config: $("#xcfg", root).value, skip_validation: !!force,
          labels: $("#labels", root).value.split(",").map((s) => s.trim()).filter(Boolean), notify_me: !!$("#notify-me", root)?.checked, preset: presetName } });
        if (force) toast("Launched without passing the check");
        location.hash = `#/runs/${run.id}`;
        refreshPipelines();
      } else if (mode === "schedule") {
        const body = { ...base, name: $("#s-name", root).value, cron: $("#s-cron", root).value, timezone: $("#s-tz", root).value, skip_if_running: $("#s-skip", root).checked, enabled: editing ? editing.enabled !== false : true };
        await api(q.schedule ? `/api/schedules/${q.schedule}` : "/api/schedules", { method: q.schedule ? "PUT" : "POST", body });
        toast(q.schedule ? "Schedule saved" : "Schedule created");
        location.hash = "#/automations";
      } else {
        const ip = inputParam();
        delete params[ip];
        const body = { ...base, name: $("#t-name", root).value, watch_uri: $("#t-watch", root).value.trim(), pattern: $("#t-pat", root).value.trim(),
          mode: $("#t-mode [aria-pressed=true]", root)?.dataset.v || "per_folder", sentinel: $("#t-sentinel", root).value.trim(),
          settle_seconds: Math.round(parseFloat($("#t-settle", root).value || "0") * 60), input_param: ip, build_samplesheet: $("#t-sheet", root).checked,
          ignore_existing: $("#t-ignore", root) ? $("#t-ignore", root).checked : false, samplesheet_extra: editing?.samplesheet_extra || {}, enabled: editing ? editing.enabled !== false : true };
        await api(q.trigger ? `/api/triggers/${q.trigger}` : "/api/triggers", { method: q.trigger ? "PUT" : "POST", body });
        toast(q.trigger ? "Trigger saved" : "Now watching for new data");
        location.hash = "#/automations";
      }
    } catch (e) {
      toast(e.message, "error");
      if (e.report) showReport(e.report, { onLaunch: submit });
    }
  }

  drawWhen();
  await loadMeta(seed.revision, seed.params || {});
}
