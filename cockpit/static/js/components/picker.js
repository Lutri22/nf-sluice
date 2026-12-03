// Bucket / folder browser and the schema-aware FASTQ samplesheet builder.
import { api, html, esc, $, $$, modal, bytes, toast, ic, icon } from "../ui.js";
import { session } from "../app.js";

function crumbs(uri) {
  if (!uri) return [];
  const roots = session.me.config.storage_roots.concat(session.me.config.staging_uri ? [session.me.config.staging_uri] : []);
  const root = roots.filter((r) => uri.startsWith(r.replace(/\/$/, ""))).sort((a, b) => b.length - a.length)[0] || "";
  const rest = uri.slice(root.replace(/\/$/, "").length).split("/").filter(Boolean);
  const out = [{ label: (root || uri).replace(/\/$/, ""), uri: root || uri }];
  let acc = root.replace(/\/$/, "");
  rest.forEach((p) => { acc += "/" + p; out.push({ label: p, uri: acc + (uri.startsWith("gs://") ? "/" : "") }); });
  return out;
}

export function pickPath({ kind = "file", start = "", title } = {}) {
  return new Promise((resolve) => {
    let chosen = null, cur = start, entries = [];
    const m = modal(html`<div class="dialog-head"><h2>${title || (kind === "dir" ? "Choose a folder" : "Choose a file")}</h2><button class="icon-btn" data-close aria-label="Close">${ic("x")}</button></div>
      <nav class="crumbs" id="pk-crumbs" aria-label="Location"></nav>
      <label class="search-field">${ic("search", { size: 16 })}<input type="search" id="pk-filter" placeholder="Filter this folder" aria-label="Filter"></label>
      <div class="files" id="pk-list" role="listbox"></div>
      <div class="dialog-foot"><span class="faint small grow mono" id="pk-sel"></span>
        <button data-close>Cancel</button>${kind === "dir" ? html`<button class="primary" id="pk-here">Use this folder</button>` : html`<button class="primary" id="pk-ok" disabled>Use file</button>`}</div>`,
    { wide: true, onClose: () => resolve(chosen), label: "Storage browser" });
    async function open(uri) {
      cur = uri;
      $("#pk-list", m.box).innerHTML = `<div class="empty-block"><span class="dots"><i></i><i></i><i></i></span></div>`;
      try {
        const r = await api(`/api/storage/list?uri=${encodeURIComponent(uri)}`);
        entries = r.entries; cur = r.uri; draw();
      } catch (e) { $("#pk-list", m.box).innerHTML = `<div class="notice error">${icon("alert")}<p>${esc(e.message)}</p></div>`; }
      $("#pk-crumbs", m.box).innerHTML = [`<button data-u="">${icon("folder", { size: 15 })} Storage</button>`, ...crumbs(cur).map((c) => `<span class="sep">/</span><button data-u="${esc(c.uri)}">${esc(c.label)}</button>`)].join("");
      $$("#pk-crumbs [data-u]", m.box).forEach((b) => (b.onclick = () => open(b.dataset.u)));
      $("#pk-sel", m.box).textContent = kind === "dir" ? cur : "";
    }
    function draw() {
      const q = $("#pk-filter", m.box).value.toLowerCase();
      const rows = entries.filter((e) => !q || e.name.toLowerCase().includes(q));
      $("#pk-list", m.box).innerHTML = rows.length ? rows.map((e) => `<div class="f" role="option" data-uri="${esc(e.uri)}" data-type="${e.type}" tabindex="0">
        ${icon(e.type === "dir" ? "folder" : "file", { size: 16 })}<span class="fn">${esc(e.name)}</span>
        <span class="sz">${e.type === "file" ? bytes(e.size) : ""}</span><span class="sz">${e.updated ? new Date(e.updated * 1000).toLocaleDateString() : ""}</span></div>`).join("")
        : `<div class="empty-block"><p class="muted">${cur ? "This folder is empty." : "No buckets are set up for browsing yet. An admin can add them with COCKPIT_STORAGE_ROOTS."}</p></div>`;
      $$("#pk-list .f", m.box).forEach((el) => {
        const act = () => {
          if (el.dataset.type === "dir") return open(el.dataset.uri);
          if (kind !== "file") return;
          $$("#pk-list .f", m.box).forEach((x) => x.classList.toggle("sel", x === el));
          chosen = el.dataset.uri;
          $("#pk-sel", m.box).textContent = chosen;
          $("#pk-ok", m.box).disabled = false;
        };
        el.onclick = act;
        el.ondblclick = () => { if (kind === "file" && el.dataset.type === "file") { chosen = el.dataset.uri; m.close(); } };
        el.onkeydown = (e) => { if (e.key === "Enter") act(); };
      });
    }
    $("#pk-filter", m.box).addEventListener("input", draw);
    const here = $("#pk-here", m.box);
    here && (here.onclick = () => { chosen = cur; m.close(); });
    const ok = $("#pk-ok", m.box);
    ok && (ok.onclick = () => m.close());
    open(cur);
  });
}

// Samplesheet builder. sheetSchema = the pipeline's schema_input.json (optional):
// it decides the extra columns, their allowed values/defaults, and what counts as valid.
export function buildSamplesheet({ start = "", name = "samplesheet", sheetSchema = null } = {}) {
  const props = sheetSchema?.items?.properties || {};
  const required = new Set(sheetSchema?.items?.required || []);
  const extraCols = Object.entries(props).filter(([k]) => !["sample", "fastq_1", "fastq_2"].includes(k));
  const ordered = Object.keys(props).length ? Object.keys(props) : null;
  const check = (col, value) => {
    const spec = props[col];
    if (!spec) return "";
    if (!value) return required.has(col) ? "Required" : "";
    if (spec.pattern && !new RegExp(spec.pattern).test(value)) return spec.errorMessage || `Doesn't match ${spec.pattern}`;
    if (spec.enum && !spec.enum.includes(value)) return spec.errorMessage || `Must be one of ${spec.enum.join(", ")}`;
    return "";
  };
  return new Promise((resolve) => {
    let saved = null, rows = [];
    const m = modal(html`<div class="dialog-head"><div><h2>Build a samplesheet</h2>
        <p class="muted small">Pick the folder with your FASTQ files. Read 1 and read 2 are paired by file name; extra lanes become extra rows for the same sample.</p></div>
        <button class="icon-btn" data-close aria-label="Close">${ic("x")}</button></div>
      <div class="ss-top">
        <div class="field grow"><label for="ss-dir">FASTQ folder</label><div class="path-input"><span class="pi-icon">${ic("folder", { size: 16 })}</span><input id="ss-dir" value="${start}" placeholder="gs://sequencer-output/run_42/" spellcheck="false"><button type="button" class="small" id="ss-browse">Browse</button></div></div>
        <div class="field"><label for="ss-pat">Files</label><input id="ss-pat" value="*.f*q.gz" spellcheck="false" style="width:130px"></div>
        <button class="primary ss-find" id="ss-scan">${ic("search", { size: 16 })} Find FASTQs</button>
      </div>
      ${extraCols.length ? html`<div class="ss-cols"><p class="small muted">Columns this pipeline expects${sheetSchema?.title ? ` (${sheetSchema.title})` : ""}. Values apply to every row.</p><div class="ss-col-grid">
        ${extraCols.map(([k, s]) => html`<div class="field"><label for="ssc-${k}">${k}${required.has(k) ? html`<span class="req">*</span>` : ""}</label>
          ${s.enum ? html`<select id="ssc-${k}" data-col="${k}">${!required.has(k) ? html`<option value="">Leave empty</option>` : ""}${s.enum.map((o) => html`<option ${String(o) === String(s.default ?? "") ? "selected" : ""}>${o}</option>`)}</select>`
            : html`<input id="ssc-${k}" data-col="${k}" value="${s.default ?? ""}">`}
          ${s.description ? html`<p class="hint">${s.description}</p>` : ""}</div>`)}</div></div>` : html`<div class="field"><label for="ss-extra">Extra columns</label><input id="ss-extra" placeholder="strandedness=auto" spellcheck="false"><p class="hint">Comma-separated column=value pairs added to every row.</p></div>`}
      <div id="ss-out"></div>
      <div class="dialog-foot"><span class="grow small" id="ss-state"></span><button data-close>Cancel</button><button class="primary" id="ss-save" disabled>Save samplesheet</button></div>`,
    { wide: true, onClose: () => resolve(saved), label: "Samplesheet builder" });
    const out = $("#ss-out", m.box);
    $("#ss-browse", m.box).onclick = async () => {
      const u = await pickPath({ kind: "dir", start: $("#ss-dir", m.box).value });
      if (u) { $("#ss-dir", m.box).value = u; scan(); }
    };
    function extras() {
      if (extraCols.length) return Object.fromEntries($$("[data-col]", m.box).map((el) => [el.dataset.col, el.value]).filter(([, v]) => v !== ""));
      return Object.fromEntries(($("#ss-extra", m.box)?.value || "").split(",").map((p) => p.split("=").map((x) => x.trim())).filter((p) => p[0] && p.length === 2));
    }
    function validateAll() {
      let bad = 0;
      const ex = extras();
      rows.forEach((r, i) => {
        if (!r) return;
        for (const col of ["sample", "fastq_1", "fastq_2"]) {
          const msg = check(col, r[col]);
          const cell = $(`tr[data-i="${i}"] [data-cell="${col}"]`, out);
          cell && cell.classList.toggle("bad", !!msg);
          cell && (cell.title = msg || cell.dataset.full || "");
          if (msg) bad++;
        }
      });
      const colErr = extraCols.map(([k]) => check(k, ex[k])).filter(Boolean);
      const n = rows.filter(Boolean).length;
      $("#ss-state", m.box).innerHTML = !n ? "" : bad || colErr.length
        ? `<span class="n-fail">${icon("alert", { size: 15 })} ${bad + colErr.length} problem${bad + colErr.length > 1 ? "s" : ""} to fix</span>`
        : `<span class="n-ok">${icon("check", { size: 15 })} ${n} rows look valid for this pipeline</span>`;
      $("#ss-save", m.box).disabled = !n;
    }
    async function scan() {
      const uri = $("#ss-dir", m.box).value.trim();
      if (!uri) return;
      out.innerHTML = `<div class="empty-block"><span class="dots"><i></i><i></i><i></i></span></div>`;
      try {
        const r = await api("/api/storage/samplesheet/preview", { method: "POST", body: { uri, pattern: $("#ss-pat", m.box).value } });
        rows = r.rows;
        out.innerHTML = String(html`${r.warnings.map((w) => html`<div class="notice warn">${ic("info")}<p>${w}</p></div>`)}
          <p class="small"><b>${r.rows.length} rows</b> from ${r.files} files (${bytes(r.total_bytes)}): ${r.paired} paired-end, ${r.single} single-end.</p>
          ${rows.length ? html`<div class="sheet-wrap"><table class="sheet"><thead><tr><th>sample</th><th>fastq_1</th><th>fastq_2</th><th></th></tr></thead><tbody>
            ${rows.map((row, i) => html`<tr data-i="${i}">
              <td data-cell="sample"><input value="${row.sample}" aria-label="Sample name for row ${i + 1}"></td>
              <td data-cell="fastq_1" data-full="${row.fastq_1}"><span class="path">${row.fastq_1.split("/").pop()}</span></td>
              <td data-cell="fastq_2" data-full="${row.fastq_2}"><span class="path">${row.fastq_2 ? row.fastq_2.split("/").pop() : "—"}</span></td>
              <td><button class="icon-btn sm" data-rm="${i}" aria-label="Remove row">${ic("x", { size: 15 })}</button></td></tr>`)}
          </tbody></table></div>` : ""}`);
        $$("td[data-cell=sample] input", out).forEach((inp) => inp.addEventListener("input", () => { rows[+inp.closest("tr").dataset.i].sample = inp.value; validateAll(); }));
        $$("[data-rm]", out).forEach((b) => b.onclick = () => { rows[+b.dataset.rm] = null; b.closest("tr").remove(); validateAll(); });
        validateAll();
      } catch (e) { out.innerHTML = `<div class="notice error">${ic("alert")}<p>${esc(e.message)}</p></div>`; }
    }
    $$("[data-col]", m.box).forEach((el) => el.addEventListener("change", validateAll));
    $("#ss-scan", m.box).onclick = scan;
    $("#ss-save", m.box).onclick = async () => {
      const ex = extras();
      const kept = rows.filter(Boolean);
      const cols = ordered ? ordered.filter((c) => ["sample", "fastq_1"].includes(c) || (c === "fastq_2" && kept.some((r) => r.fastq_2)) || ex[c] !== undefined) : null;
      try {
        const r = await api("/api/storage/samplesheet", { method: "POST", body: { rows: kept, extra: ex, name, columns: cols } });
        saved = r.uri;
        toast(`Samplesheet saved with ${r.rows} rows`);
        m.close();
      } catch (e) { toast(e.message, "error"); }
    };
    if (start) scan();
  });
}
