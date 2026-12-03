// Live pipeline graph: layered left-to-right layout, status overlay, pan & zoom.
import { esc, shortProcess } from "../ui.js";

const NODE_W = 196, NODE_H = 54, SRC_W = 150, SRC_H = 30, GAP_X = 74, GAP_Y = 22;

export function processNodeFor(dag, process, cache) {
  if (cache.has(process)) return cache.get(process);
  const short = shortProcess(process);
  let best = null, bestScore = -1;
  for (const n of dag.nodes) {
    if (n.kind !== "process" || n.label !== short) continue;
    const fqn = n.fqn || n.label;
    const score = process === fqn || process.endsWith(":" + fqn) || fqn.endsWith(":" + process) ? fqn.length : 0;
    if (score > bestScore) { best = n.id; bestScore = score; }
  }
  cache.set(process, best);
  return best;
}

function layout(dag, dir = "LR") {
  const nodes = dag.nodes.map((n) => ({ ...n, w: n.kind === "process" ? NODE_W : SRC_W, h: n.kind === "process" ? NODE_H : SRC_H }));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const preds = new Map(nodes.map((n) => [n.id, []]));
  const succs = new Map(nodes.map((n) => [n.id, []]));
  const edges = dag.edges.filter((e) => byId.has(e.from) && byId.has(e.to));
  edges.forEach((e) => { preds.get(e.to).push(e.from); succs.get(e.from).push(e.to); });
  // longest-path layering (Kahn order)
  const indeg = new Map(nodes.map((n) => [n.id, preds.get(n.id).length]));
  const queue = nodes.filter((n) => !indeg.get(n.id)).map((n) => n.id);
  const layer = new Map(queue.map((id) => [id, 0]));
  while (queue.length) {
    const id = queue.shift();
    for (const s of succs.get(id)) {
      layer.set(s, Math.max(layer.get(s) || 0, layer.get(id) + 1));
      indeg.set(s, indeg.get(s) - 1);
      if (!indeg.get(s)) queue.push(s);
    }
  }
  nodes.forEach((n) => { if (!layer.has(n.id)) layer.set(n.id, 0); });
  // pull inputs right next to their first consumer
  nodes.filter((n) => n.kind === "source").forEach((n) => {
    const s = succs.get(n.id).map((x) => layer.get(x));
    if (s.length) layer.set(n.id, Math.max(0, Math.min(...s) - 1));
  });
  const L = Math.max(0, ...layer.values()) + 1;
  const layers = Array.from({ length: L }, () => []);
  nodes.forEach((n) => layers[layer.get(n.id)].push(n.id));
  const pos = new Map();
  const reindex = () => layers.forEach((ids) => ids.forEach((id, i) => pos.set(id, i)));
  reindex();
  const mean = (arr) => (arr.length ? arr.reduce((a, b) => a + pos.get(b), 0) / arr.length : null);
  for (let sweep = 0; sweep < 6; sweep++) {
    const down = sweep % 2 === 0;
    const range = down ? [...layers.keys()].slice(1) : [...layers.keys()].reverse().slice(1);
    for (const li of range) {
      const ids = layers[li];
      const key = new Map(ids.map((id) => [id, mean(down ? preds.get(id) : succs.get(id)) ?? pos.get(id)]));
      ids.sort((a, b) => key.get(a) - key.get(b));
      reindex();
    }
  }
  // coordinates: layers run left-to-right (LR) or top-to-bottom (TB)
  if (dir === "TB") {
    const GX = 22, GY = 56;
    const widths = layers.map((ids) => ids.reduce((a, id) => a + byId.get(id).w + GX, -GX));
    const maxW = Math.max(...widths, NODE_W);
    let y = 0;
    layers.forEach((ids, li) => {
      let x = (maxW - widths[li]) / 2;
      const rowH = Math.max(...ids.map((id) => byId.get(id).h));
      ids.forEach((id) => { const n = byId.get(id); n.x = x; n.y = y + (rowH - n.h) / 2; x += n.w + GX; });
      y += rowH + GY;
    });
    return { nodes, edges, byId, width: maxW, height: y - GY, dir };
  }
  const colX = [];
  let x = 0;
  for (let li = 0; li < L; li++) {
    colX.push(x);
    const w = Math.max(...layers[li].map((id) => byId.get(id).w), SRC_W);
    x += w + GAP_X;
  }
  const heights = layers.map((ids) => ids.reduce((a, id) => a + byId.get(id).h + GAP_Y, -GAP_Y));
  const maxH = Math.max(...heights, NODE_H);
  layers.forEach((ids, li) => {
    let y = (maxH - heights[li]) / 2;
    const colW = Math.max(...ids.map((id) => byId.get(id).w));
    ids.forEach((id) => {
      const n = byId.get(id);
      n.x = colX[li] + (colW - n.w) / 2;
      n.y = y;
      y += n.h + GAP_Y;
    });
  });
  return { nodes, edges, byId, width: x - GAP_X, height: maxH, dir };
}

function aggregate(dag, tasks, cache) {
  const agg = new Map();
  for (const t of tasks) {
    const id = processNodeFor(dag, t.process || "", cache);
    if (!id) continue;
    const a = agg.get(id) || { total: 0, COMPLETED: 0, CACHED: 0, RUNNING: 0, SUBMITTED: 0, FAILED: 0, ABORTED: 0, tasks: [] };
    a.total++;
    a[t.status] = (a[t.status] || 0) + 1;
    a.tasks.push(t);
    agg.set(id, a);
  }
  return agg;
}

function nodeState(a) {
  if (!a) return "pending";
  if (a.FAILED) return "failed";
  if (a.RUNNING || a.SUBMITTED) return "running";
  if (a.CACHED && !a.COMPLETED) return "cached";
  return "done";
}

function countText(a) {
  if (!a) return "waiting";
  const done = a.COMPLETED + a.CACHED;
  const parts = [`${done}/${a.total} done`];
  if (a.RUNNING) parts.push(`${a.RUNNING} running`);
  if (a.SUBMITTED) parts.push(`${a.SUBMITTED} queued`);
  if (a.FAILED) parts.push(`${a.FAILED} failed`);
  return parts.join(", ");
}

const clip = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

// Synthesize a graph (no edges) when Nextflow hasn't produced a DAG yet.
export function dagFromTasks(tasks) {
  const seen = new Map();
  [...tasks].sort((a, b) => (a.submit || 0) - (b.submit || 0)).forEach((t) => {
    if (!seen.has(t.process)) seen.set(t.process, { id: "p" + seen.size, label: shortProcess(t.process), fqn: t.process, kind: "process", scope: "" });
  });
  const nodes = [...seen.values()];
  // stack in rows of 4 left-to-right in submission order (no dependency info available)
  return { nodes, edges: [], synthetic: true };
}

export function createDag(container, { onSelect } = {}) {
  container.innerHTML = `<svg role="img" aria-label="Pipeline graph"><g class="vp"><g class="edges"></g><g class="nodes"></g></g></svg>
    <div class="dag-tools"><button class="small" data-fit>Fit</button><button class="small" data-zin aria-label="Zoom in">+</button><button class="small" data-zout aria-label="Zoom out">−</button></div>
    <div class="dag-legend"><span><i class="dot t-done"></i>Done</span><span><i class="dot t-running"></i>Running</span><span><i class="dot t-cached"></i>Cached</span><span><i class="dot t-failed"></i>Failed</span><span><i class="dot" style="background:var(--line)"></i>Not started</span></div>`;
  const svg = container.querySelector("svg");
  const gEdges = svg.querySelector(".edges"), gNodes = svg.querySelector(".nodes");
  let L = null, dagKey = "", vb = { x: 0, y: 0, w: 1000, h: 600 }, selected = null;
  const cache = new Map();

  const applyVB = () => svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
  function fit() {
    if (!L) return;
    container.style.height = `${Math.round(Math.max(360, Math.min(window.innerHeight * 0.68, L.height + 140)))}px`;
    const r = svg.getBoundingClientRect();
    const pad = 40, W = L.width + pad * 2, H = L.height + pad * 2;
    const scale = Math.max(W / Math.max(r.width, 1), H / Math.max(r.height, 1), 0.6);
    vb = { w: r.width * scale, h: r.height * scale, x: 0, y: 0 };
    vb.x = (L.width - vb.w) / 2;
    vb.y = (L.height - vb.h) / 2;
    applyVB();
  }
  function zoom(f, cx = vb.x + vb.w / 2, cy = vb.y + vb.h / 2) {
    const nw = Math.min(Math.max(vb.w * f, 200), 20000), k = nw / vb.w;
    vb = { x: cx - (cx - vb.x) * k, y: cy - (cy - vb.y) * k, w: nw, h: vb.h * k };
    applyVB();
  }
  svg.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = svg.getBoundingClientRect();
    zoom(e.deltaY > 0 ? 1.12 : 1 / 1.12, vb.x + ((e.clientX - r.left) / r.width) * vb.w, vb.y + ((e.clientY - r.top) / r.height) * vb.h);
  }, { passive: false });
  let drag = null;
  svg.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".dag-node")) return;
    drag = { x: e.clientX, y: e.clientY, vx: vb.x, vy: vb.y };
    svg.classList.add("dragging");
    svg.setPointerCapture(e.pointerId);
  });
  svg.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const r = svg.getBoundingClientRect();
    vb.x = drag.vx - ((e.clientX - drag.x) / r.width) * vb.w;
    vb.y = drag.vy - ((e.clientY - drag.y) / r.height) * vb.h;
    applyVB();
  });
  svg.addEventListener("pointerup", () => { drag = null; svg.classList.remove("dragging"); });
  container.querySelector("[data-fit]").addEventListener("click", fit);
  container.querySelector("[data-zin]").addEventListener("click", () => zoom(1 / 1.25));
  container.querySelector("[data-zout]").addEventListener("click", () => zoom(1.25));

  function update(dag, tasks) {
    if (!dag || !dag.nodes.length) return;
    const key = dag.nodes.map((n) => n.id + n.label).join("|") + dag.edges.length;
    let fresh = false;
    if (key !== dagKey) {
      dagKey = key;
      cache.clear();
      if (dag.synthetic) {
        // grid for edge-less graphs
        L = { nodes: [], edges: [], byId: new Map() };
        const cols = Math.max(1, Math.min(4, Math.ceil(Math.sqrt(dag.nodes.length * 2))));
        dag.nodes.forEach((n, i) => {
          const m = { ...n, w: NODE_W, h: NODE_H, x: (i % cols) * (NODE_W + GAP_X / 2), y: Math.floor(i / cols) * (NODE_H + GAP_Y) };
          L.nodes.push(m); L.byId.set(m.id, m);
        });
        L.width = Math.min(cols, dag.nodes.length) * (NODE_W + GAP_X / 2);
        L.height = Math.ceil(dag.nodes.length / cols) * (NODE_H + GAP_Y);
      } else {
        // pick the orientation that lets the graph be drawn largest in this box
        const r = svg.getBoundingClientRect();
        const lr = layout(dag, "LR"), tb = layout(dag, "TB");
        const fitScale = (g) => Math.min((r.width || 800) / (g.width + 80), (Math.min(window.innerHeight * 0.68, 900)) / (g.height + 80));
        L = fitScale(tb) > fitScale(lr) * 1.15 ? tb : lr;
      }
      fresh = true;
    }
    const agg = aggregate(dag, tasks, cache);
    const states = new Map(L.nodes.map((n) => [n.id, n.kind === "process" ? nodeState(agg.get(n.id)) : "src"]));
    gEdges.innerHTML = L.edges.map((e) => {
      const a = L.byId.get(e.from), b = L.byId.get(e.to);
      if (L.dir === "TB") {
        const x1 = a.x + a.w / 2, y1 = a.y + a.h, x2 = b.x + b.w / 2, y2 = b.y, dy = Math.max(24, (y2 - y1) / 2);
        return `<path class="dag-edge${states.get(e.to) === "running" ? " hot" : ""}" d="M${x1},${y1} C${x1},${y1 + dy} ${x2},${y2 - dy} ${x2},${y2}"/>`;
      }
      const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2, dx = Math.max(30, (x2 - x1) / 2);
      const hot = states.get(e.to) === "running" ? " hot" : "";
      return `<path class="dag-edge${hot}" d="M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}"/>`;
    }).join("");
    gNodes.innerHTML = L.nodes.map((n) => {
      if (n.kind !== "process") {
        return `<g class="dag-source" transform="translate(${n.x},${n.y})"><title>${esc(n.label)}</title><rect width="${n.w}" height="${n.h}" rx="15"/><text x="${n.w / 2}" y="${n.h / 2 + 4}" text-anchor="middle">${esc(clip(n.label, 20))}</text></g>`;
      }
      const a = agg.get(n.id), st = states.get(n.id);
      let bands = "";
      if (a && a.total) {
        let bx = 14;
        const bw = n.w - 26;
        for (const [k, cls] of [["COMPLETED", "t-done"], ["CACHED", "t-cached"], ["RUNNING", "t-running"], ["SUBMITTED", "t-queued"], ["FAILED", "t-failed"], ["ABORTED", "t-aborted"]]) {
          if (!a[k]) continue;
          const w = (a[k] / a.total) * bw;
          bands += `<rect class="${cls}" x="${bx}" y="${n.h - 9}" width="${Math.max(w - 1, 1)}" height="3" rx="1" style="fill:var(--${cls === "t-done" ? "done" : cls === "t-cached" ? "cached" : cls === "t-running" ? "running" : cls === "t-queued" ? "queued" : cls === "t-failed" ? "failed" : "aborted"})"/>`;
          bx += w;
        }
      }
      return `<g class="dag-node st-${st}${selected === n.id ? " sel" : ""}" data-id="${n.id}" transform="translate(${n.x},${n.y})" tabindex="0" role="button" aria-label="${esc(n.label)}: ${esc(countText(a))}">
        <title>${esc(n.fqn || n.label)}</title>
        <rect class="glow" x="-4" y="-4" width="${n.w + 8}" height="${n.h + 8}" rx="9" fill="none" stroke="var(--running)" stroke-width="3" opacity="0"/>
        <rect class="body" width="${n.w}" height="${n.h}" rx="6"/>
        <rect class="edge" width="5" height="${n.h}" rx="2"/>
        <text class="n" x="14" y="20">${esc(clip(n.label, 22))}</text>
        <text class="c" x="14" y="36">${esc(countText(a))}</text>${bands}</g>`;
    }).join("");
    gNodes.querySelectorAll(".dag-node").forEach((g) => {
      const pick = () => { selected = g.dataset.id; onSelect && onSelect(L.byId.get(selected), agg.get(selected)); update(dag, tasks); };
      g.addEventListener("click", pick);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    if (fresh) requestAnimationFrame(fit);
    return agg;
  }
  return { update, fit, clearSelection: () => { selected = null; } };
}
