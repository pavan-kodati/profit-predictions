// Charts for the Sensex watcher pages. Data arrives as JSON in data attributes; all text is inserted as text, never HTML.
(() => {
  const NS = "http://www.w3.org/2000/svg";
  const add = (parent, tag, attrs, text) => {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text !== undefined) n.textContent = text;
    parent.append(n);
    return n;
  };
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const num = (v, d = 0) => v.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
  const clock = (t) => {
    const [h, m] = t.split(":").map(Number);
    return (h > 12 ? h - 12 : h) + ":" + String(m).padStart(2, "0") + (h >= 12 ? " pm" : " am");
  };
  const step = (span, n) => {
    const raw = span / n, p = 10 ** Math.floor(Math.log10(raw));
    return [1, 2, 5, 10].map((k) => k * p).find((s) => s >= raw);
  };

  const start = (box, label) => {
    box.replaceChildren();
    const W = box.clientWidth, H = box.clientHeight;
    const svg = add(box, "svg", { role: "img", "aria-label": label });
    const tip = el("div", "chart-tip");
    tip.hidden = true;
    box.append(tip);
    const show = (x, ...lines) => {
      tip.replaceChildren(el("b", "num", lines[0]), ...lines.slice(1).map((t) => el("div", "", t)));
      tip.hidden = false;
      tip.style.left = Math.max(0, Math.min(W - tip.offsetWidth - 4, x + 10)) + "px";
    };
    return { W, H, svg, tip, show };
  };

  const hover = (box, c, count, x, text) => {
    const cross = add(c.svg, "line", { class: "cross", y1: 12, y2: c.H - 24, visibility: "hidden" });
    box.onpointermove = (ev) => {
      const px = ev.clientX - box.getBoundingClientRect().left;
      let i = 0;
      for (let k = 1; k < count; k++) if (Math.abs(x(k) - px) < Math.abs(x(i) - px)) i = k;
      cross.setAttribute("x1", x(i));
      cross.setAttribute("x2", x(i));
      cross.setAttribute("visibility", "visible");
      c.show(x(i), ...text(i));
    };
    box.onpointerleave = () => { c.tip.hidden = true; cross.setAttribute("visibility", "hidden"); };
  };

  const grid = (c, lo, hi, L, R, Y, n) => {
    const s = step(hi - lo, n);
    for (let v = Math.ceil(lo / s) * s; v <= hi; v += s) {
      add(c.svg, "line", { class: "grid-line", x1: L, x2: c.W - R, y1: Y(v), y2: Y(v) });
      add(c.svg, "text", { x: L - 6, y: Y(v) + 4, "text-anchor": "end" }, num(Math.round(v * 100) / 100 || 0));
    }
  };

  const candles = (box, d) => {
    const c = start(box, "Sensex candles"), rows = d.candles, L = 52, R = 10, T = 12, B = 24;
    if (!c.W || !rows.length) return;
    const pad = 0.12 * (Math.max(...rows.map((r) => r[2])) - Math.min(...rows.map((r) => r[3])) || 10);
    const lo = Math.min(...rows.map((r) => r[3])) - pad * 1.6, hi = Math.max(...rows.map((r) => r[2])) + pad;
    const st = (c.W - L - R) / Math.max(rows.length, 20);
    const X = (i) => L + st * (i + 0.5), Y = (v) => T + ((hi - v) / (hi - lo)) * (c.H - T - B);
    const w = Math.max(2.5, Math.min(12, st - 3));
    grid(c, lo, hi, L, R, Y, 4);
    if (d.marks.length) add(c.svg, "line", { class: "call-line", x1: X(d.marks[2]), x2: X(d.marks[2]), y1: T, y2: c.H - B });
    rows.forEach(([, o, h, l, k], i) => {
      const cls = k >= o ? "c-up" : "c-down";
      add(c.svg, "line", { class: cls, x1: X(i), x2: X(i), y1: Y(h), y2: Y(l) });
      add(c.svg, "rect", { class: cls, x: X(i) - w / 2, y: Y(Math.max(o, k)), width: w, height: Math.max(1.5, Math.abs(Y(o) - Y(k))), rx: 1 });
    });
    add(c.svg, "path", { class: "avg-line", d: rows.map((r, i) => (i ? "L" : "M") + X(i).toFixed(1) + " " + Y(r[5]).toFixed(1)).join("") });
    const taken = [];
    d.marks.forEach((i, n) => {
      let y = Math.min(c.H - B - 10, Y(rows[i][3]) + 18);
      while (taken.some(([a, b]) => Math.abs(a - X(i)) < 20 && Math.abs(b - y) < 20)) y -= 20;
      taken.push([X(i), y]);
      add(c.svg, "circle", { class: "mark", cx: X(i), cy: y, r: 9 });
      add(c.svg, "text", { class: "mark-text", x: X(i), y: y + 4, "text-anchor": "middle" }, n + 1);
    });
    const ends = [...new Set([0, d.marks.length ? d.marks[2] : Math.floor(rows.length / 2), rows.length - 1])];
    ends.filter((i, k) => !k || X(i) - X(ends[k - 1]) > 64).forEach((i) =>
      add(c.svg, "text", { x: Math.max(L + 18, Math.min(c.W - R - 24, X(i))), y: c.H - 6, "text-anchor": "middle" }, clock(rows[i][0])));
    hover(box, c, rows.length, X, (i) => {
      const [t, o, , , k, e] = rows[i];
      return ["Sensex " + num(k), clock(t) + (k >= o ? ", rose " : ", fell ") + num(Math.abs(k - o)), "Average line " + num(e)];
    });
  };

  const price = (box, d) => {
    const c = start(box, "Option price since the call"), L = 44, R = 92, T = 12, B = 24, p = d.points;
    if (!c.W) return;
    const secs = (t) => t.split(":").reduce((a, x) => a * 60 + Number(x), 0);
    const all = [...p.map((x) => x[1]), ...d.lines.map((x) => x[1])], lo = Math.min(...all) - 2, hi = Math.max(...all) + 2;
    const t0 = secs(p[0][0]), t1 = Math.max(secs(p[p.length - 1][0]), t0 + 60);
    const X = (i) => L + ((secs(p[i][0]) - t0) / (t1 - t0)) * (c.W - L - R), Y = (v) => T + ((hi - v) / (hi - lo)) * (c.H - T - B);
    grid(c, lo, hi, L, R, Y, 4);
    d.lines.forEach(([name, v]) => {
      add(c.svg, "line", { class: name === "Buy" ? "plan-line" : "plan-line dash", x1: L, x2: c.W - R, y1: Y(v), y2: Y(v) });
      add(c.svg, "text", { class: "strong", x: c.W - R + 6, y: Y(v) + 4 }, name + " " + num(v, 1));
    });
    add(c.svg, "path", { class: "avg-line", d: p.map((x, i) => (i ? "L" : "M") + X(i).toFixed(1) + " " + Y(x[1]).toFixed(1)).join("") });
    add(c.svg, "circle", { class: "mark", cx: X(p.length - 1), cy: Y(p[p.length - 1][1]), r: 5 });
    add(c.svg, "text", { x: L + 18, y: c.H - 6, "text-anchor": "middle" }, clock(p[0][0]));
    add(c.svg, "text", { x: c.W - R - 18, y: c.H - 6, "text-anchor": "middle" }, clock(p[p.length - 1][0]));
    hover(box, c, p.length, X, (i) => ["Price " + num(p[i][1], 2), clock(p[i][0])]);
  };

  // Running totals, one line per strategy. The legend and the tables carry the names, so colour is never the only sign.
  const race = (box, d) => {
    const c = start(box, "Running profit or loss of each strategy"), L = 60, R = 14, T = 12, B = 24, n = d.days.length;
    if (!c.W) return;
    const all = d.lines.flatMap((x) => x[1]), pad = 0.06 * (Math.max(...all) - Math.min(...all) || 100);
    const lo = Math.min(...all) - pad, hi = Math.max(...all) + pad;
    const X = (i) => L + (i / Math.max(1, n - 1)) * (c.W - L - R), Y = (v) => T + ((hi - v) / (hi - lo)) * (c.H - T - B);
    grid(c, lo, hi, L, R, Y, 5);
    add(c.svg, "line", { class: "zero-line", x1: L, x2: c.W - R, y1: Y(0), y2: Y(0) });
    d.lines.forEach(([, v], k) => {
      add(c.svg, "path", { class: "race s" + (k + 1), d: v.map((y, i) => (i ? "L" : "M") + X(i).toFixed(1) + " " + Y(y).toFixed(1)).join("") });
      add(c.svg, "circle", { class: "race-end s" + (k + 1), cx: X(n - 1), cy: Y(v[n - 1]), r: 4 });
    });
    const every = Math.ceil((n * 56) / (c.W - L - R));
    d.days.forEach((t, i) => { if ((n - 1 - i) % every === 0) add(c.svg, "text", { x: Math.min(X(i), c.W - R - 14), y: c.H - 6, "text-anchor": "middle" }, t); });
    const words = (v) => (v < 0 ? "-₹" : "+₹") + num(Math.abs(v));
    hover(box, c, n, X, (i) => [d.days[i], ...d.lines.map((x) => [words(x[1][i]), x[0]]).map((x) => x.join("  "))]);
    const legend = document.querySelector("[data-race-legend]");
    if (legend) legend.replaceChildren(...d.lines.map(([name], k) => { const s = el("span"); s.append(el("i", "k-line s" + (k + 1)), name); return s; }));
  };

  const KINDS = { candles, price, race };
  const draw = () => document.querySelectorAll("[data-chart]").forEach((box) => KINDS[box.dataset.chart](box, JSON.parse(box.dataset.json)));

  // While the market is open, refresh the page's content every 15 seconds without losing the place on the page.
  const refresh = async () => {
    const old = document.getElementById("watch");
    if (!old || old.dataset.live !== "1") return;
    if (!document.hidden) {
      try {
        const r = await fetch(location.href, { headers: { Accept: "text/html" } });
        if (r.redirected) { location.reload(); return; }
        const fresh = r.ok && new DOMParser().parseFromString(await r.text(), "text/html").getElementById("watch");
        if (fresh) { old.replaceWith(fresh); draw(); }
      } catch { /* offline for a moment: try again next time */ }
    }
    setTimeout(refresh, 15000);
  };

  document.addEventListener("DOMContentLoaded", () => { draw(); setTimeout(refresh, 15000); });
  addEventListener("resize", draw);
})();
