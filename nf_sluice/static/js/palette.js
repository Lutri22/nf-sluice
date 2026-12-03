// Command palette (⌘K): jump to runs and pipelines, or run an action.
import { api, esc, icon, glyph, ago } from "./ui.js";
import { session } from "./app.js";

export async function openPalette() {
  if (document.querySelector(".palette-overlay")) return;
  const wrap = document.createElement("div");
  wrap.className = "overlay palette-overlay";
  wrap.style.zIndex = 70;
  wrap.innerHTML = `<div class="palette" role="dialog" aria-label="Search">
    <div class="palette-input">${icon("search")}<input placeholder="Search runs, pipelines, actions…" aria-label="Search" autocomplete="off"><kbd>Esc</kbd></div>
    <div class="palette-list" role="listbox"></div></div>`;
  document.body.append(wrap);
  const input = wrap.querySelector("input"), list = wrap.querySelector(".palette-list");
  const close = () => { wrap.remove(); document.removeEventListener("keydown", onKey, true); };
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) close(); });
  input.focus();

  const canOp = session.me.role !== "viewer";
  const actions = [
    canOp && { kind: "Action", label: "New run", icon: "plus", go: "#/new" },
    canOp && { kind: "Action", label: "Add a pipeline", icon: "pipeline", go: "#/pipelines?add=1" },
    canOp && { kind: "Action", label: "Schedule a pipeline", icon: "calendar", go: "#/new?mode=schedule" },
    canOp && { kind: "Action", label: "Watch a bucket for new data", icon: "cloud", go: "#/new?mode=trigger" },
    { kind: "Go to", label: "Runs", icon: "runs", go: "#/runs" },
    { kind: "Go to", label: "Failed runs", icon: "alert", go: "#/runs?filter=failed" },
    { kind: "Go to", label: "Pipelines", icon: "pipeline", go: "#/pipelines" },
    { kind: "Go to", label: "Automations", icon: "automation", go: "#/automations" },
    { kind: "Go to", label: "Notification settings", icon: "bell", go: "#/settings/notifications" },
  ].filter(Boolean);
  let runs = [];
  api("/api/runs?limit=200").then((r) => { runs = r; draw(); }).catch(() => {});
  let items = [], sel = 0;

  function draw() {
    const q = input.value.trim().toLowerCase();
    const match = (s) => !q || s.toLowerCase().includes(q);
    const pipes = session.pipelines.filter((p) => match(p.name + " " + p.repo)).slice(0, 6).flatMap((p) => [
      canOp && { kind: "Launch", label: `New run of ${p.name}`, icon: "play", go: `#/new/${p.id}` },
      { kind: "Pipeline", label: p.name, sub: p.repo, icon: "pipeline", go: `#/pipelines/${p.id}` },
    ]).filter(Boolean);
    const rs = runs.filter((r) => match(`${r.pipeline_name} ${r.run_name} ${r.created_by} ${(r.labels || []).join(" ")} ${r.status}`)).slice(0, q ? 8 : 5)
      .map((r) => ({ kind: "Run", label: r.pipeline_name, sub: `${r.run_name}, ${ago(r.created_at)}`, status: r.status, go: `#/runs/${r.id}` }));
    items = [...actions.filter((a) => match(a.label)), ...pipes, ...rs];
    sel = Math.min(sel, Math.max(0, items.length - 1));
    const groupOf = (k) => (k === "Run" ? "Runs" : k === "Pipeline" || k === "Launch" ? "Pipelines" : k === "Go to" ? "Go to" : "Actions");
    let lastGroup = "";
    list.innerHTML = items.length ? items.map((it, i) => {
      const g = groupOf(it.kind);
      const head = g !== lastGroup ? `<div class="palette-group">${g}</div>` : "";
      lastGroup = g;
      return `${head}<button role="option" data-i="${i}" aria-selected="${i === sel}">${it.status ? glyph(it.status, { size: 16 }) : icon(it.icon, { size: 16 })}<span>${esc(it.label)}${it.sub ? `<small>${esc(it.sub)}</small>` : ""}</span></button>`;
    }).join("") : `<div class="palette-empty">Nothing matches “${esc(input.value)}”.</div>`;
    list.querySelectorAll("button").forEach((b) => {
      b.onclick = () => pick(+b.dataset.i);
      b.onmousemove = () => { if (sel !== +b.dataset.i) { sel = +b.dataset.i; mark(); } };
    });
  }
  const mark = () => list.querySelectorAll("button").forEach((b) => {
    b.setAttribute("aria-selected", +b.dataset.i === sel);
    if (+b.dataset.i === sel) b.scrollIntoView({ block: "nearest" });
  });
  const pick = (i) => { const it = items[i]; if (!it) return; close(); location.hash = it.go; };
  function onKey(e) {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(items.length - 1, sel + 1); mark(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(0, sel - 1); mark(); }
    else if (e.key === "Enter") { e.preventDefault(); pick(sel); }
  }
  document.addEventListener("keydown", onKey, true);
  input.addEventListener("input", () => { sel = 0; draw(); });
  draw();
}
