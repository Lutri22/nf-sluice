// Build a launch form from nextflow_schema.json (nf-core / nf-schema, draft-07 or 2020-12).
import { html, raw, ic, $, $$ } from "../ui.js";

const PATH_FORMATS = new Set(["file-path", "directory-path", "path", "file-path-pattern"]);

export function groupsOf(schema) {
  const defs = schema.$defs || schema.definitions || {};
  const order = (schema.allOf || []).map((r) => (r.$ref || "").split("/").pop()).filter((k) => defs[k]);
  Object.keys(defs).forEach((k) => { if (!order.includes(k)) order.push(k); });
  const groups = order.map((k) => ({ key: k, ...defs[k] })).filter((g) => Object.keys(g.properties || {}).length);
  if (schema.properties && Object.keys(schema.properties).length) {
    groups.push({ key: "_top", title: "Other parameters", properties: schema.properties, required: schema.required || [] });
  }
  return groups;
}

const pretty = (name) => name.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

function fieldHtml(name, spec, required, value, sheetSchema) {
  const id = `prm-${name}`;
  const v = value !== undefined ? value : "";
  const def = spec.default;
  const head = html`<div class="f-head"><label for="${id}">${pretty(name)}${required ? html`<span class="req" aria-label="required">*</span>` : ""}</label><code class="f-flag">--${name}</code></div>`;
  const desc = spec.description ? html`<p class="hint">${spec.description}</p>` : "";
  const help = spec.help_text ? html`<details class="help"><summary>More about this</summary><div>${spec.help_text}</div></details>` : "";
  const err = html`<p class="err" hidden></p>`;
  if (spec.type === "boolean") {
    const checked = value !== undefined ? !!value : !!def;
    return html`<div class="field f-bool" data-param="${name}" data-type="boolean" data-default="${def ? "true" : "false"}">
      <label class="switch"><input type="checkbox" id="${id}" ${checked ? "checked" : ""}><span></span><b>${pretty(name)}</b></label><code class="f-flag">--${name}</code>${desc}${help}</div>`;
  }
  let input;
  if (spec.enum) {
    if (spec.enum.length <= 4 && spec.enum.every((o) => String(o).length < 16)) {
      const cur = v !== "" ? String(v) : "";
      input = html`<div class="seg seg-field" role="radiogroup" aria-labelledby="${id}">${spec.enum.map((o) => html`<button type="button" role="radio" data-val="${o}" aria-pressed="${String(o) === cur || (!cur && String(o) === String(def))}" ${String(o) === String(def) && !cur ? raw('data-default="1"') : ""}>${o}</button>`)}</div><input type="hidden" id="${id}" value="${v}">`;
    } else {
      input = html`<select id="${id}"><option value="">${def !== undefined ? `Default: ${def}` : "Not set"}</option>${spec.enum.map((o) => html`<option value="${o}" ${String(o) === String(v) ? "selected" : ""}>${o}</option>`)}</select>`;
    }
  } else if (spec.type === "integer" || spec.type === "number") {
    input = html`<input type="number" id="${id}" value="${v}" placeholder="${def ?? ""}" ${spec.minimum !== undefined ? raw(`min="${spec.minimum}"`) : ""} ${spec.maximum !== undefined ? raw(`max="${spec.maximum}"`) : ""} step="${spec.type === "integer" ? 1 : "any"}">`;
  } else if (PATH_FORMATS.has(spec.format)) {
    const isSheet = !!sheetSchema || spec.mimetype === "text/csv";
    input = html`<div class="path-input"><span class="pi-icon">${ic(spec.format === "directory-path" ? "folder" : "file", { size: 16 })}</span><input id="${id}" value="${v}" placeholder="${def ?? (spec.format === "directory-path" ? "gs://bucket/folder/" : "gs://bucket/path/file")}" spellcheck="false">
      <button type="button" class="small" data-browse="${name}" data-kind="${spec.format === "directory-path" ? "dir" : "file"}">Browse</button>
      ${isSheet ? html`<button type="button" class="small accent" data-sheet="${name}">${ic("sparkle", { size: 15 })} Build from FASTQs</button>` : ""}</div>`;
  } else {
    input = html`<input id="${id}" value="${v}" placeholder="${def ?? ""}" spellcheck="false">`;
  }
  return html`<div class="field" data-param="${name}" data-type="${spec.type || "string"}">${head}${input}${desc}${help}${err}</div>`;
}

export function renderSchemaForm(container, schema, values = {}, { onBrowse, onSheet, skipRequired = [], inputSchemas = {} } = {}) {
  const groups = groupsOf(schema);
  const known = new Set();
  const specOf = new Map(), requiredOf = new Set();
  groups.forEach((g) => {
    Object.entries(g.properties || {}).forEach(([k, s]) => { specOf.set(k, s); known.add(k); });
    (g.required || []).forEach((k) => requiredOf.add(k));
  });
  const extra = Object.fromEntries(Object.entries(values).filter(([k]) => !known.has(k)));
  container.innerHTML = String(html`${groups.map((g) => {
    const props = Object.entries(g.properties || {});
    const visible = props.filter(([, s]) => !s.hidden);
    const hidden = props.filter(([, s]) => s.hidden);
    const hasHiddenValue = hidden.some(([k]) => values[k] !== undefined);
    return html`<section class="form-section" id="sec-${g.key}" data-group="${g.key}">
      <header><h2>${g.title || pretty(g.key)}</h2>${g.description ? html`<p class="muted">${g.description}</p>` : ""}</header>
      ${visible.map(([k, s]) => fieldHtml(k, s, (g.required || []).includes(k), values[k], inputSchemas[k]))}
      ${hidden.length ? html`<details class="more-params" ${hasHiddenValue ? "open" : ""}><summary>${hidden.length} advanced ${hidden.length === 1 ? "parameter" : "parameters"}</summary>
        ${hidden.map(([k, s]) => fieldHtml(k, s, (g.required || []).includes(k), values[k], inputSchemas[k]))}</details>` : ""}
    </section>`;
  })}
  <section class="form-section" id="sec-_extra" data-group="_extra">
    <header><h2>Other parameters</h2><p class="muted">Anything the schema doesn't list, as JSON.</p></header>
    <div class="field"><textarea id="extra-params" aria-label="Extra parameters as JSON" placeholder='{"custom_param": "value"}'>${Object.keys(extra).length ? JSON.stringify(extra, null, 2) : ""}</textarea><p class="err" hidden></p></div>
  </section>`);

  $$("[data-browse]", container).forEach((b) => b.addEventListener("click", () => onBrowse && onBrowse(b.dataset.browse, b.dataset.kind)));
  $$("[data-sheet]", container).forEach((b) => b.addEventListener("click", () => onSheet && onSheet(b.dataset.sheet)));
  $$(".seg-field", container).forEach((seg) => {
    const hidden = seg.nextElementSibling;
    seg.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
      const already = b.getAttribute("aria-pressed") === "true" && hidden.value === b.dataset.val;
      hidden.value = already ? "" : b.dataset.val;
      seg.querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", hidden.value ? x === b : !!x.dataset.default));
      hidden.dispatchEvent(new Event("input", { bubbles: true }));
    }));
  });

  function collect() {
    const out = {};
    $$("[data-param]", container).forEach((f) => {
      const name = f.dataset.param, type = f.dataset.type;
      const inp = type === "boolean" ? f.querySelector("input") : f.querySelector("input[type=hidden], select, input");
      if (type === "boolean") {
        if (inp.checked !== (f.dataset.default === "true")) out[name] = inp.checked;
        return;
      }
      const raw = inp.value.trim();
      if (raw === "") return;
      if (type === "integer" && /^-?\d+$/.test(raw)) out[name] = parseInt(raw, 10);
      else if (type === "number" && !isNaN(parseFloat(raw))) out[name] = parseFloat(raw);
      else out[name] = raw;
    });
    const ex = $("#extra-params", container).value.trim();
    if (ex) Object.assign(out, JSON.parse(ex));
    return out;
  }

  function clearErrors() {
    $$(".field", container).forEach((f) => { f.classList.remove("has-error"); const e = f.querySelector(".err"); if (e) { e.hidden = true; e.textContent = ""; } });
  }
  function markError(name, msg) {
    const f = name === "_extra" ? $("#sec-_extra .field", container) : $(`[data-param="${CSS.escape(name)}"]`, container);
    if (!f) return false;
    f.classList.add("has-error");
    const e = f.querySelector(".err");
    if (e) { e.hidden = false; e.textContent = e.textContent ? e.textContent + " " + msg : msg; }
    const det = f.closest("details");
    if (det) det.open = true;
    return true;
  }

  // Fast checks in the browser; the server's pre-run check is the full one.
  function quickCheck() {
    clearErrors();
    let params;
    try { params = collect(); } catch { markError("_extra", "This isn't valid JSON."); return { ok: false, count: 1 }; }
    let n = 0;
    const skip = typeof skipRequired === "function" ? skipRequired() : skipRequired;
    specOf.forEach((spec, name) => {
      const v = params[name];
      if (requiredOf.has(name) && (v === undefined || v === "") && spec.default === undefined && !skip.includes(name)) { markError(name, "Required."); n++; }
      else if (typeof v === "string" && spec.pattern && !new RegExp(spec.pattern).test(v)) { markError(name, spec.errorMessage || "This doesn't look right."); n++; }
    });
    return { ok: !n, count: n, params };
  }

  function focus(name) {
    const f = $(`[data-param="${CSS.escape(name)}"]`, container);
    if (!f) return;
    const det = f.closest("details");
    if (det) det.open = true;
    f.scrollIntoView({ behavior: "smooth", block: "center" });
    const inp = f.querySelector("input:not([type=hidden]), select, button");
    inp && setTimeout(() => inp.focus({ preventScroll: true }), 300);
  }

  function set(name, value) {
    const f = $(`[data-param="${CSS.escape(name)}"]`, container);
    if (!f) return false;
    if (f.dataset.type === "boolean") f.querySelector("input").checked = !!value;
    else {
      const inp = f.querySelector("input[type=hidden], select, input");
      inp.value = value;
      const seg = f.querySelector(".seg-field");
      seg && seg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.val === String(value)));
    }
    f.classList.add("flash");
    setTimeout(() => f.classList.remove("flash"), 1200);
    return true;
  }
  return { collect, quickCheck, markError, clearErrors, focus, set, groups, has: (n) => specOf.has(n) };
}

export function renderJsonForm(container, values = {}) {
  container.innerHTML = String(html`<section class="form-section" id="sec-_extra"><header><h2>Parameters</h2>
    <p class="muted">This pipeline has no <code>nextflow_schema.json</code>, so parameters are entered as JSON.</p></header>
    <div class="field"><textarea id="extra-params" style="min-height:240px">${JSON.stringify(values, null, 2)}</textarea><p class="err" hidden></p></div></section>`);
  const collect = () => JSON.parse($("#extra-params", container).value || "{}");
  return {
    collect, groups: [], has: () => false, focus() {}, clearErrors() {},
    markError(_, m) { const e = $(".err", container); e.hidden = false; e.textContent = m; return true; },
    quickCheck() { try { return { ok: true, params: collect() }; } catch { this.markError("", "This isn't valid JSON."); return { ok: false, count: 1 }; } },
    set(name, value) { const v = collect(); v[name] = value; $("#extra-params", container).value = JSON.stringify(v, null, 2); return true; },
  };
}
