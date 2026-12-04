// Task timeline (Gantt) on canvas: queued time faint, run time solid.
import { duration, shortProcess, esc } from "../ui.js";

const ROW = 16, LABEL_W = 230, TOP = 28;
// Colours come from the theme's CSS variables, so the canvas follows light and dark mode
function palette() {
  const css = getComputedStyle(document.documentElement);
  const v = (name) => css.getPropertyValue(name).trim();
  return {
    status: { COMPLETED: v("--done"), CACHED: v("--cached"), RUNNING: v("--running"), SUBMITTED: v("--queued"),
              FAILED: v("--failed"), ABORTED: v("--aborted") },
    faint: v("--ink-3"), line: v("--line"), stripe: v("--sunk"), ink: v("--ink"),
  };
}

export function createTimeline(container) {
  container.innerHTML = `<canvas></canvas>`;
  const canvas = container.querySelector("canvas");
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.hidden = true;
  document.body.append(tip);
  let rows = [], t0 = 0, t1 = 1, plotW = 600;

  function draw(tasks) {
    const now = Date.now();
    rows = tasks.filter((t) => t.submit || t.start).sort((a, b) => (a.submit || a.start) - (b.submit || b.start) || a.task_id - b.task_id);
    if (!rows.length) {
      container.innerHTML = `<div class="empty-state"><p>Tasks appear here as soon as Nextflow submits them.</p></div>`;
      return;
    }
    if (!container.contains(canvas)) { container.innerHTML = ""; container.append(canvas); }
    t0 = Math.min(...rows.map((t) => t.submit || t.start));
    t1 = Math.max(...rows.map((t) => t.complete || now), t0 + 1000);
    const cssW = Math.max(container.clientWidth, 700);
    const cssH = TOP + rows.length * ROW + 10;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = cssW * dpr; canvas.height = cssH * dpr;
    canvas.style.width = cssW + "px"; canvas.style.height = cssH + "px";
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, cssW, cssH);
    plotW = cssW - LABEL_W - 16;
    const X = (t) => LABEL_W + ((t - t0) / (t1 - t0)) * plotW;
    const font = getComputedStyle(document.body).fontFamily;
    const P = palette();
    // axis
    ctx.font = `11.5px ${font}`;
    ctx.fillStyle = P.faint;
    ctx.strokeStyle = P.line;
    const span = t1 - t0;
    const step = [1e3, 5e3, 15e3, 3e4, 6e4, 3e5, 6e5, 18e5, 36e5, 72e5, 216e5, 432e5, 864e5].find((s) => span / s <= 10) || 864e5;
    for (let t = 0; t <= span; t += step) {
      const x = X(t0 + t);
      ctx.beginPath(); ctx.moveTo(x, TOP - 6); ctx.lineTo(x, cssH); ctx.stroke();
      ctx.fillText(duration(t), x + 3, 14);
    }
    // rows
    let lastProc = null;
    rows.forEach((t, i) => {
      const y = TOP + i * ROW;
      if (i % 2) { ctx.fillStyle = P.stripe; ctx.fillRect(0, y, cssW, ROW); }
      ctx.fillStyle = t.process !== lastProc ? P.ink : P.faint;
      ctx.font = `${t.process !== lastProc ? 600 : 400} 12px ${font}`;
      const label = (t.process !== lastProc ? shortProcess(t.process) : "") + (t.tag ? ` ${t.tag}` : "");
      ctx.fillText(label.length > 34 ? label.slice(0, 33) + "…" : label, 10, y + 12);
      lastProc = t.process;
      const color = P.status[t.status] || P.faint;
      if (t.submit && t.start) {
        ctx.fillStyle = color + "40";
        ctx.fillRect(X(t.submit), y + 4, Math.max(X(t.start) - X(t.submit), 1), ROW - 8);
      }
      const s = t.start || t.submit;
      ctx.fillStyle = color;
      ctx.fillRect(X(s), y + 3, Math.max(X(t.complete || now) - X(s), 2), ROW - 6);
    });
  }

  canvas.addEventListener("mousemove", (e) => {
    const r = canvas.getBoundingClientRect();
    const i = Math.floor((e.clientY - r.top - TOP) / ROW);
    const t = rows[i];
    if (!t || e.clientX - r.left < LABEL_W) { tip.hidden = true; return; }
    tip.hidden = false;
    tip.style.left = Math.min(e.clientX + 14, window.innerWidth - 370) + "px";
    tip.style.top = e.clientY + 14 + "px";
    const q = t.start && t.submit ? t.start - t.submit : null;
    const run = t.start ? (t.complete || Date.now()) - t.start : null;
    tip.innerHTML = `<b>${esc(t.name || t.process)}</b><br>${esc(t.status)} · queued ${duration(q)} · ran ${duration(run)}${t.cpus ? ` · ${t.cpus} CPU` : ""}${t.machine_type ? `<br>${esc(t.machine_type)}` : ""}`;
  });
  canvas.addEventListener("mouseleave", () => { tip.hidden = true; });
  return { draw, destroy: () => tip.remove() };
}
