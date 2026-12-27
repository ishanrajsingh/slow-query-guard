// Draws one forecast. Used by the report and the live demo. Returns a function that marks a point.
const ms = v => v >= 1000 ? Number((v / 1000).toPrecision(2)).toLocaleString("en") + " s" : (v >= 100 ? Math.round(v) : Number(v.toPrecision(2))) + " ms";
const dayText = (start, d, o) => new Date(new Date(start).getTime() + d * 864e5).toLocaleDateString("en-GB", o || { day: "numeric", month: "short", year: "numeric" });

function el(name, attrs, parent, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const k in attrs) node.setAttribute(k, attrs[k]);
  if (text !== undefined) node.textContent = text;
  if (parent) parent.append(node);
  return node;
}
function drawChart(box, r, start, H = 340) {
  const fmt = (d, o) => dayText(start, d, o);
  box.replaceChildren();
  const W = Math.max(280, box.clientWidth), L = 64, R = 16, T = 24, B = 32;
  const last = r.points.at(-1)[0];
  // Keep the limit readable: later, much slower values run off the top of the chart.
  const top = Math.min(Math.max(...r.points.map(p => p[3]), r.limit_ms * 1.25), r.limit_ms * 4);
  const x = d => L + (W - L - R) * d / last, y = v => H - B - (H - T - B) * v / top;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: 0, "aria-label": `${r.query}: ${ms(r.points[0][1])} now, ${ms(r.points.at(-1)[1])} in two years, limit ${ms(r.limit_ms)}. Arrow keys read values.` });
  const raw = top / 4, mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw);
  for (let v = 0; v <= top; v += step) {
    el("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "var(--line)" }, svg);
    el("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, svg, v ? ms(v) : "0");
  }
  const ticks = W < 560 ? 2 : 4;
  for (let i = 0; i <= ticks; i++) el("text", { x: x(last * i / ticks), y: H - 8, "text-anchor": i === 0 ? "start" : i === ticks ? "end" : "middle" }, svg, i ? fmt(last * i / ticks, { month: "short", year: "numeric" }) : "Now");
  const path = (ps, k) => ps.map((p, i) => (i ? "L" : "M") + x(p[0]) + " " + y(p[k])).join("");
  el("rect", { x: L, y: T, width: W - L - R, height: H - T - B }, el("clipPath", { id: "plot" }, svg));
  const plot = el("g", { "clip-path": "url(#plot)" }, svg);
  el("path", { d: path(r.points, 3) + path([...r.points].reverse(), 2).replace("M", "L") + "Z", fill: "var(--series)", opacity: .12 }, plot);
  el("line", { x1: L, x2: W - R, y1: y(r.limit_ms), y2: y(r.limit_ms), stroke: "var(--soft)", "stroke-width": 1.5, "stroke-dasharray": "6 4" }, svg);
  const right = r.likely_day !== null && r.likely_day < last / 2;
  el("text", { x: right ? W - R - 6 : L + 6, y: y(r.limit_ms) + (right ? 18 : -7), "text-anchor": right ? "end" : "start" }, svg, "Limit " + ms(r.limit_ms));
  el("path", { d: path(r.points, 1), fill: "none", stroke: "var(--series)", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, plot);
  if (r.likely_day !== null) el("circle", { cx: x(r.likely_day), cy: y(Math.max(r.limit_ms, r.today_ms)), r: 5, fill: "var(--series)", stroke: "var(--bg)", "stroke-width": 2 }, svg);
  const hair = el("line", { y1: T, y2: H - B, stroke: "var(--soft)", visibility: "hidden" }, svg);
  const tip = document.createElement("div"); tip.id = "tip"; tip.hidden = true;
  let at = -1;
  const show = i => {
    at = Math.max(0, Math.min(r.points.length - 1, i));
    const p = r.points[at]; hair.setAttribute("x1", x(p[0])); hair.setAttribute("x2", x(p[0])); hair.setAttribute("visibility", "visible");
    const strong = document.createElement("b"); strong.textContent = ms(p[1]);
    tip.replaceChildren(strong, fmt(p[0]) + ` · ${ms(p[2])} to ${ms(p[3])} · limit ${ms(r.limit_ms)}`);
    tip.hidden = false;
    const px = x(p[0]) / W * box.clientWidth;
    tip.style.left = Math.max(0, Math.min(box.clientWidth - tip.offsetWidth, px < box.clientWidth / 2 ? px + 12 : px - tip.offsetWidth - 12)) + "px";
  };
  const hide = () => { tip.hidden = true; hair.setAttribute("visibility", "hidden"); };
  svg.addEventListener("pointermove", e => { const b = svg.getBoundingClientRect(), d = ((e.clientX - b.left) / b.width * W - L) / (W - L - R) * last; show(r.points.reduce((m, p, i) => Math.abs(p[0] - d) < Math.abs(r.points[m][0] - d) ? i : m, 0)); });
  svg.addEventListener("pointerleave", hide); svg.addEventListener("blur", hide);
  svg.addEventListener("keydown", e => { const s = { ArrowRight: 1, ArrowLeft: -1 }[e.key]; if (s) { e.preventDefault(); show(at + s); } });
  box.append(svg, tip);
  return show;
}
