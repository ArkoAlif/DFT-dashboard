// view3d.js -- small crystal viewer (canvas, no libraries, works offline)
"use strict";
class CrystalView {
  constructor(canvas, onPick) {
    this.cv = canvas; this.ctx = canvas.getContext("2d"); this.onPick = onPick || (() => {});
    this.R = CrystalView.start(); this.zoom = 1; this.pick = []; this.opt = { cell: "conv", n: [1, 1, 1], bonds: true, labels: false, moments: false };
    let last = null, moved = 0;
    canvas.addEventListener("pointerdown", e => { last = [e.clientX, e.clientY]; moved = 0; canvas.setPointerCapture(e.pointerId); });
    canvas.addEventListener("pointermove", e => {
      if (!last) return;
      const dx = e.clientX - last[0], dy = e.clientY - last[1]; last = [e.clientX, e.clientY]; moved += Math.abs(dx) + Math.abs(dy);
      this.turn(dx * 0.008, dy * 0.008);
    });
    canvas.addEventListener("pointerup", e => { if (last && moved < 5) this.click(e); last = null; });
    canvas.addEventListener("pointercancel", () => { last = null; });
    canvas.addEventListener("wheel", e => { e.preventDefault(); this.setZoom(this.zoom * Math.exp(-e.deltaY * 0.001)); }, { passive: false });
    canvas.addEventListener("keydown", e => {
      const k = { ArrowLeft: [-0.12, 0], ArrowRight: [0.12, 0], ArrowUp: [0, -0.12], ArrowDown: [0, 0.12] }[e.key];
      if (k) { e.preventDefault(); this.turn(...k); }
      if (e.key === "+" || e.key === "=") this.setZoom(this.zoom * 1.15);
      if (e.key === "-") this.setZoom(this.zoom / 1.15);
    });
    this.ro = new ResizeObserver(() => { if (canvas.isConnected) this.draw(); else this.ro.disconnect(); });
    this.ro.observe(canvas);
  }
  static mul(A, B) { return A.map(r => [0, 1, 2].map(j => r[0] * B[0][j] + r[1] * B[1][j] + r[2] * B[2][j])); }
  static rot(ax, ay) {
    const c = Math.cos(ax), s = Math.sin(ax), C = Math.cos(ay), S = Math.sin(ay);
    return CrystalView.mul([[1, 0, 0], [0, C, -S], [0, S, C]], [[c, 0, s], [0, 1, 0], [-s, 0, c]]);
  }
  static start() { return CrystalView.mul(CrystalView.rot(-0.42, 0.28), [[0, 1, 0], [0, 0, 1], [1, 0, 0]]); }   // c points up
  setZoom(z) { this.zoom = Math.max(0.3, Math.min(6, z)); this.draw(); }
  turn(ax, ay) { this.R = CrystalView.mul(CrystalView.rot(ax, ay), this.R); this.draw(); }
  look(axis) {
    const L = this.cell().L, u = v => { const n = Math.hypot(...v); return v.map(x => x / n); };
    const z = u(L[axis]), dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    let x = L[(axis + 1) % 3]; x = u(x.map((v, i) => v - dot(x, z) * z[i]));
    const y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]];
    this.R = [x, y, z]; this.draw();
  }
  home() { this.R = CrystalView.start(); this.zoom = 1; this.draw(); }
  cell() { return this.data[this.opt.cell] || this.data.own; }
  load(data) { this.data = data; if (!data[this.opt.cell]) this.opt.cell = "own"; this.build(); }
  set(o) { Object.assign(this.opt, o); this.build(); }
  build() {
    this.pick = []; this.onPick([]);
    const c = this.cell(), L = c.L, n = this.opt.n, E = window.ELEMENTS, at = [];
    const cart = f => [0, 1, 2].map(j => f[0] * L[0][j] + f[1] * L[1][j] + f[2] * L[2][j]);
    const room = c.el.length * n[0] * n[1] * n[2] <= 1500;
    const own = c === this.data.own, mom = own && this.data.moments;
    c.x.forEach((x, i) => {
      const list = x.map((v, k) => { v = v > 0.9995 ? 0 : v; const o = []; for (let m = 0; m < n[k]; m++) o.push(v + m); if (v < 5e-4 && room) o.push(v + n[k]); return o; });
      for (const a of list[0]) for (const b of list[1]) for (const d of list[2])
        at.push({ el: c.el[i], i, f: [a, b, d], p: cart([a, b, d]), m: mom ? mom[i] : null });
    });
    this.center = cart(n.map(v => v / 2)); this.atoms = at;
    this.extent = 1;
    for (let k = 0; k < 8; k++) {
      const p = cart([k & 1 ? n[0] : 0, k & 2 ? n[1] : 0, k & 4 ? n[2] : 0]);
      this.extent = Math.max(this.extent, Math.hypot(...p.map((v, j) => v - this.center[j])));
    }
    this.lines = [];
    const T = (a, b) => this.lines.push([cart(a), cart(b)]);
    for (let k = 0; k < 3; k++) { const u = (k + 1) % 3, w = (k + 2) % 3;
      for (let i = 0; i <= n[u]; i++) for (let j = 0; j <= n[w]; j++) { const a = [0, 0, 0], b = [0, 0, 0]; a[u] = b[u] = i; a[w] = b[w] = j; b[k] = n[k]; T(a, b); } }
    // bonds: nearest neighbours only, and not longer than the atomic radii allow
    this.bonds = [];
    if (at.length <= 1200) {
      const near = {}, pairs = [];
      for (let i = 0; i < at.length; i++) for (let j = i + 1; j < at.length; j++) {
        const a = at[i], b = at[j], d = Math.hypot(a.p[0] - b.p[0], a.p[1] - b.p[1], a.p[2] - b.p[2]);
        if (d < 0.4 || d > 5) continue;
        near[a.el] = Math.min(near[a.el] || 9, d); near[b.el] = Math.min(near[b.el] || 9, d);
        if (d < 1.25 * (E[a.el][1] + E[b.el][1])) pairs.push([i, j, d]);
      }
      this.bonds = pairs.filter(([i, j, d]) => d <= 1.1 * Math.max(near[at[i].el], near[at[j].el]));
    }
    this.draw();
  }
  project(p) {
    const q = p.map((v, i) => v - this.center[i]), R = this.R;
    const v = R.map(r => r[0] * q[0] + r[1] * q[1] + r[2] * q[2]);
    const f = 1 / (1 - v[2] / (this.extent * 9));
    return [this.w / 2 + v[0] * this.s * f, this.h / 2 - v[1] * this.s * f, v[2], f];
  }
  draw() {
    if (!this.data || !this.atoms) return;
    const dpr = window.devicePixelRatio || 1, c = this.ctx;
    this.w = this.cv.clientWidth; this.h = this.cv.clientHeight;
    if (!this.w || !this.h) return;
    const W = Math.round(this.w * dpr), H = Math.round(this.h * dpr);
    if (this.cv.width !== W || this.cv.height !== H) { this.cv.width = W; this.cv.height = H; }
    c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, this.w, this.h);
    this.s = 0.43 * Math.min(this.w, this.h) / this.extent * this.zoom;
    const css = getComputedStyle(this.cv), line = css.getPropertyValue("--dim").trim(), ink = css.getPropertyValue("--ink").trim(), acc = css.getPropertyValue("--accent").trim();
    const items = [], E = window.ELEMENTS;
    for (const a of this.atoms) { a.q = this.project(a.p); a.r = 0.3 * E[a.el][1] * this.s * a.q[3]; items.push([a.q[2], 0, a]); }
    if (this.opt.bonds) for (const [i, j] of this.bonds) {
      const a = this.atoms[i].q, b = this.atoms[j].q; items.push([(a[2] + b[2]) / 2 - 0.05, 1, this.atoms[i], this.atoms[j]]);
    }
    for (const [a, b] of this.lines) for (let k = 0; k < 6; k++) {
      const m = t => a.map((v, i) => v + (b[i] - v) * t), p = this.project(m(k / 6)), q = this.project(m((k + 1) / 6)); items.push([(p[2] + q[2]) / 2, 2, p, q]);
    }
    items.sort((a, b) => a[0] - b[0]);
    const fade = z => 0.55 + 0.45 * (z / this.extent + 1) / 2;
    for (const it of items) {
      c.globalAlpha = 1;
      if (it[1] === 2) { c.globalAlpha = 0.35 + 0.4 * (it[0] / this.extent + 1) / 2; c.strokeStyle = line; c.lineWidth = 1; c.beginPath(); c.moveTo(it[2][0], it[2][1]); c.lineTo(it[3][0], it[3][1]); c.stroke(); }
      else if (it[1] === 1) {
        const a = it[2].q, b = it[3].q, m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]; c.lineCap = "butt"; c.lineWidth = Math.max(1.5, 0.12 * this.s); c.globalAlpha = fade(it[0]) * 0.85;
        for (const [p, e] of [[a, it[2].el], [b, it[3].el]]) { c.strokeStyle = E[e][0]; c.beginPath(); c.moveTo(p[0], p[1]); c.lineTo(m[0], m[1]); c.stroke(); }
      } else {
        const a = it[2], [x, y] = a.q, r = Math.max(2, a.r), g = c.createRadialGradient(x - r * 0.35, y - r * 0.4, r * 0.08, x, y, r);
        g.addColorStop(0, "#fff"); g.addColorStop(0.28, E[a.el][0]); g.addColorStop(1, CrystalView.dark(E[a.el][0], 0.42));
        c.fillStyle = g; c.beginPath(); c.arc(x, y, r, 0, 7); c.fill();
        if (this.pick.includes(a)) { c.strokeStyle = acc; c.lineWidth = 3; c.beginPath(); c.arc(x, y, r + 3, 0, 7); c.stroke(); }
        if (this.opt.moments && a.m && Math.abs(a.m) > 0.05) {
          const l = (r + 6 + 7 * Math.min(4, Math.abs(a.m))) * Math.sign(a.m); c.strokeStyle = c.fillStyle = ink; c.lineWidth = 2.5; c.beginPath(); c.moveTo(x, y + l * 0.8); c.lineTo(x, y - l); c.stroke();
          const h = 7 * Math.sign(l); c.beginPath(); c.moveTo(x, y - l - h); c.lineTo(x - 5, y - l + h * 0.4); c.lineTo(x + 5, y - l + h * 0.4); c.fill();
        }
        if (this.opt.labels) { c.font = "600 11px Segoe UI, sans-serif"; c.textAlign = "center"; c.lineWidth = 3; c.strokeStyle = "rgba(0,0,0,.65)"; c.strokeText(a.el, x, y + 4); c.fillStyle = "#fff"; c.fillText(a.el, x, y + 4); }
      }
    }
    c.globalAlpha = 1;
    // axes
    const o = [38, this.h - 38], L = this.cell().L; c.font = "12px Segoe UI, sans-serif"; c.textAlign = "center";
    L.forEach((v, i) => { const n = Math.hypot(...v), d = this.R.map(r => (r[0] * v[0] + r[1] * v[1] + r[2] * v[2]) / n);
      c.strokeStyle = line; c.fillStyle = ink; c.lineWidth = 1.5; c.beginPath(); c.moveTo(...o); c.lineTo(o[0] + 22 * d[0], o[1] - 22 * d[1]); c.stroke();
      if (Math.hypot(d[0], d[1]) > 0.15) c.fillText("abc"[i], o[0] + 31 * d[0], o[1] - 31 * d[1] + 4); });
  }
  static dark(hex, f) { return "rgb(" + [1, 3, 5].map(i => Math.round(parseInt(hex.slice(i, i + 2), 16) * f)).join(",") + ")"; }
  click(e) {
    const b = this.cv.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top;
    const hit = this.atoms.filter(a => Math.hypot(a.q[0] - x, a.q[1] - y) <= Math.max(8, a.r)).sort((a, b) => b.q[2] - a.q[2])[0];
    if (!hit) this.pick = []; else if (this.pick.includes(hit)) this.pick = this.pick.filter(a => a !== hit); else this.pick = [...this.pick.slice(this.pick.length > 2 ? 3 : 0), hit];
    this.draw(); this.onPick(this.pick);
  }
}
