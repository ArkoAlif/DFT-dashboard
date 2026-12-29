"use strict";
let S = null, view = null, sortKey = "name", sortDir = 1, lastVisit = 0, busyText = "";
const $ = s => document.querySelector(s), main = $("#main");
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const enc = encodeURIComponent, has = v => v !== null && v !== undefined;
const f = (v, n = 2, unit = "") => has(v) ? Number(v).toFixed(n).replace(/^-(0(\.0*)?)$/, "$1") + unit : "";
const formula = s => esc(s).replace(/([A-Za-z])(\d+)/g, "$1<sub>$2</sub>");
const HEAD = { pre: "PRE", relax: "RELAX", eos: "EOS", scf: "SCF", dos: "DOS", band: "BAND", elastic: "ELASTIC", soc: "SOC", phonon: "PHONON" };
const LONG = { pre: "pre-check" };
const SYM = { done: "●", running: "►", failed: "▲", partial: "◊", unfinished: "◊", ready: "○", missing: "○", skip: "·" };
const WORD = { done: "done", running: "running", failed: "to fix", partial: "half finished", unfinished: "unfinished when copied", ready: "inputs only", missing: "missing", skip: "not needed" };
const st = s => `<span class="st ${s}" title="${WORD[s]}" aria-label="${WORD[s]}">${SYM[s]}</span>`;
const ago = t => { const s = Date.now() / 1000 - t; if (!t || t < 1e6) return "date unknown"; if (s < 90) return "just now"; if (s < 5400) return Math.round(s / 60) + " min ago"; if (s < 172800) return Math.round(s / 3600) + " h ago"; return Math.round(s / 86400) + " days ago"; };
const day = t => t > 1e6 ? new Date(t * 1000).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric" }) : "Date unknown";
const api = async (u, body) => {
  const r = await fetch(u, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : undefined), j = await r.json();
  if (!r.ok) throw new Error(j.error || r.status); return j;
};
const toast = t => { const e = $("#toast"); e.textContent = t; e.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => e.hidden = true, 4500); };
const mat = k => S.materials.find(m => m.key === k);
const when = (x, live) => x.state === "running" ? "running when collected, " + ago(x.seen) : x.state === "unfinished" ? "last output " + ago(x.time) : ago(x.time);

/* ------------------------------------------------------------------ pages */
const PAGES = [["home", "Home"], ["materials", "Materials"], ["structures", "Structures"], ["compare", "Compare"], ["checks", "Checks"], ["timeline", "Timeline"], ["summary", "Summary"]];
function nav(page) {
  const on = page === "m" ? "materials" : page === "s" ? "structures" : page, n = { materials: S.materials.length, structures: S.structures.length, checks: S.materials.reduce((a, m) => a + m.warn.filter(w => w.level !== "info").length, 0) || "" };
  $("#nav").innerHTML = `<div class="brand"><b>◆</b> DFT Mission<br>&nbsp;&nbsp;Control</div>` + PAGES.map(([p, t]) => `<a href="#${p}" ${p === on ? 'class="on" aria-current="page"' : ""}>${t}<small>${n[p] ?? ""}</small></a>`).join("")
    + `<div class="mach">${S.machines.map(m => `<div><b>${esc(m.name)}</b>${m.runs} runs, ${m.running ? m.running + (m.live ? " running" : " unfinished") : "idle"}<br>${m.live ? "collected" : "newest file"} ${ago(m.time)}</div>`).join("")}</div>`;
}
const flat = () => S.materials.flatMap(m => S.stages.map(s => ({ m, s, x: m.stages[s] })));

function home() {
  if (!S.runs && !S.materials.length) return empty();
  const all = flat(), n = (...k) => all.filter(a => k.includes(a.x.state)).length, need = S.materials.reduce((a, m) => a + m.total, 0);
  const pct = need ? S.materials.reduce((a, m) => a + m.pct * m.total, 0) / need : 0;
  const fix = all.filter(a => a.x.state === "failed"), open = all.filter(a => ["running", "unfinished"].includes(a.x.state));
  const next = S.materials.filter(m => !m.element && m.todo.some(t => !t.after)), fresh = S.log.filter(l => l.new > lastVisit && l.state !== "ready").slice(0, 8);
  const recent = fresh.length ? fresh : S.log.filter(l => l.state !== "ready").slice(0, 6);
  const warn = S.materials.flatMap(m => m.warn.filter(w => w.level === "serious").map(w => ({ m, w })));
  const it = (m, s, x, text) => `<a class="item" href="#m/${enc(m.key)}"><span class="r"><b>${formula(m.name)}</b><span class="mono ${x.state}">${LONG[s] || s}</span></span><span class="soft">${esc(text)}</span><span class="dim">${esc(x.machine)} · ${when(x)}</span></a>`;
  return `${probs()}<section class="box hero"><div><div class="big">${Math.floor(pct * 100)}%</div><div class="dim">of all stages done</div></div>
    <div><div class="bar"><i style="width:${pct * 100}%"></i></div><div class="counts">${[["done", n("done")], ["running", n("running")], ["failed", n("failed")], ["partial", n("partial", "unfinished")], ["missing", n("missing", "ready")]].map(([s, c]) => `<span>${st(s)} <b>${c}</b> <span class="dim">${WORD[s]}</span></span>`).join("")}</div></div></section>
  <div class="cols">
   <section class="box"><h2>Needs you</h2><div class="list">${fix.map(a => it(a.m, a.s, a.x, a.x.note)).join("")}${warn.map(({ m, w }) => `<a class="item" href="#m/${enc(m.key)}"><span class="r"><b>${formula(m.name)}</b><span class="failed mono">check</span></span><span class="soft">${esc(w.title)}: ${esc(w.text)}</span></a>`).join("") || (fix.length ? "" : `<p class="dim">Nothing is broken.</p>`)}</div></section>
   <section class="box"><h2>Not finished yet</h2><div class="list">${open.map(a => it(a.m, a.s, a.x, a.x.note) .replace("</a>", has(a.x.frac) ? `<span class="bar" style="margin-top:5px"><i style="width:${a.x.frac * 100}%;background:var(--running)"></i></span></a>` : "</a>")).join("") || `<p class="dim">No open runs in the collected data.</p>`}</div></section>
   <section class="box"><h2>Start next</h2><div class="list">${next.map(m => `<a class="item" href="#m/${enc(m.key)}"><b>${formula(m.name)}</b><span class="soft">${esc(m.todo.filter(t => !t.after).map(t => LONG[t.stage] || t.stage).join(", "))}</span></a>`).join("") || `<p class="dim">No stage is waiting to be started.</p>`}</div></section>
  </div>
  <section class="box"><h2>${fresh.length ? "New since your last visit" : "Latest results"}</h2><div class="list">${recent.map(logline).join("")}</div></section>
  <section><div class="top" style="margin-bottom:12px"><h2>Materials</h2><a class="push dim" href="#materials">open the full list</a></div><div class="box scroll">${table(S.materials.filter(m => !m.element).slice(0, 12))}</div></section>`;
}
const probs = () => S.problems.length ? `<section class="box"><h2>Data that could not be read</h2>${S.problems.map(p => `<div class="soft">${esc(p)}</div>`).join("")}</section>` : "";
const logline = l => `<a class="item" href="${l.run ? "#r/" + l.run : "#m/" + enc(l.key)}"><span class="r"><span>${st(l.state)} <b>${formula(l.name)}</b> <span class="mono soft">${LONG[l.stage] || l.stage}</span> <span class="dim">${esc(l.what)}</span></span><span class="dim">${esc(l.machine)} · ${ago(l.time)}</span></span><span class="soft">${esc(l.note)}</span></a>`;
const empty = () => `${probs()}<section class="box"><h1>Nothing in the inbox yet</h1><ol class="soft" style="line-height:2"><li>Copy <b class="mono">dft_collect.py</b> (folder to_other_PCs) to the machine with your runs.</li><li>Start it there: <b class="mono">python3 dft_collect.py</b></li><li>Copy the zip it writes into <b class="mono">${esc(S.inbox)}</b></li></ol><p class="dim">This page updates by itself.</p></section>`;

function table(ms) {
  return ms.length ? `<table><thead><tr><th>Material</th><th>Ground state</th>${S.stages.map(s => `<th class="c">${HEAD[s]}</th>`).join("")}<th class="num">Done</th></tr></thead><tbody>${ms.map(m => `<tr class="go" data-go="#m/${enc(m.key)}"><td><a class="mono" style="text-decoration:none;font-weight:600" href="#m/${enc(m.key)}">${formula(m.name)}</a></td>
   <td class="mono soft">${gs(m)}</td>${S.stages.map(s => `<td class="c" data-tip="${esc((LONG[s] || s) + ": " + WORD[m.stages[s].state] + (m.stages[s].note ? "\n" + m.stages[s].note : "") + (m.stages[s].machine ? "\n" + m.stages[s].machine : ""))}">${st(m.stages[s].state)}</td>`).join("")}<td class="num">${m.done}/${m.total}</td></tr>`).join("")}</tbody></table>` : `<p class="dim">No materials here.</p>`;
}
const gs = m => m.rank ? (m.rank.complete ? esc(m.rank.gs) : `<span class="dim">so far ${esc(m.rank.gs)}</span>`) : esc([m.res.phase?.label, m.res.mag].filter(Boolean).join(" "));
const legend = () => `<div class="legend">${["done", "running", "failed", "partial", "missing", "skip"].map(s => `<span>${st(s)} ${s === "partial" ? "half finished or unfinished when copied" : WORD[s]}</span>`).join("")}</div>`;
function materials() {
  const el = S.materials.filter(m => m.element);
  return `<div class="top"><h1>Materials</h1><span class="dim">${S.materials.length - el.length} compounds</span></div>${legend()}<section class="box scroll">${table(S.materials.filter(m => !m.element))}</section>
  ${el.length ? `<section><h2 style="margin-bottom:12px">Reference elements</h2><div class="box scroll">${table(el)}</div></section>` : ""}
  <p class="dim">Plan a material: type <span class="mono">/add Mn2OsGa</span> above. ${S.hidden.length ? "Hidden: " + esc(S.hidden.join(", ")) + ". Show one again with /add." : ""}</p>`;
}

/* ------------------------------------------------------------------ one material */
function kv(rows) { const r = rows.filter(x => has(x[1]) && x[1] !== ""); return r.length ? `<dl class="kv">${r.map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join("")}</dl>` : `<p class="dim">No finished run yet.</p>`; }
function gapText(g) { if (!g) return null; const v = x => has(x) ? f(x, 2, " eV") : "metallic"; return g.spin.length === 2 ? `${has(g.total) ? f(g.total, 2, " eV") : "none"}<br><span class="dim">up ${v(g.spin[0])}, down ${v(g.spin[1])}</span>` : v(g.total); }
function material(key) {
  const m = mat(key); if (!m) return `<p>This material is not in the data. <a href="#materials">Back to the list</a></p>`;
  const r = m.res, p = r.phase, e = r.elastic, cub = p && has(p.sg) && p.sg >= 195, uni = p && p.sg >= 75 && !cub;
  const notes = S.notes.filter(n => n.name === m.name).reverse(), pend = m.pre_rows.filter(x => x.state !== "done");
  return `<div class="top"><h1>${formula(m.name)}</h1><span class="mono accent">${gs(m)}</span><span class="dim">${m.done} of ${m.total} stages done · ${esc(m.machines.join(", "))}</span></div>
  <section class="box"><div class="stages">${S.stages.map(s => { const x = m.stages[s]; return `<button class="stage" type="button" data-stage="${s}" title="show the runs"><span class="ln">${st(x.state)}</span><b>${HEAD[s]}</b><small class="${x.state}">${WORD[x.state]}</small><small>${esc(x.note && x.state !== "done" || s === "pre" ? x.note : x.machine)}</small></button>`; }).join("")}</div><div id="runs"></div></section>
  <div class="detail"><div class="stack">
    <section class="box viewer"><div class="top"><h2>Structure</h2>${p ? `<span class="mono">${esc(p.label)}</span><span class="dim">${esc(p.about)}</span>` : ""}</div><div id="v1">${r.structure ? "" : '<p class="dim">No POSCAR in the collected data.</p>'}</div></section>
    ${m.rank || m.pre_rows.length ? `<section class="box"><div class="top"><h2>Phases and magnetic states</h2><span class="dim">${m.rank ? (m.rank.complete ? "all candidates finished" : "not complete yet, the order can change") : "no comparison yet"}</span></div>
    ${m.rank ? `<div class="scroll"><table><thead><tr><th>Started as</th><th>Ended as</th><th class="num">meV/atom</th><th class="num">M (μ<sub>B</sub>/f.u.)</th><th></th></tr></thead><tbody>${m.rank.rows.map((x, i) => `<tr class="go ${i === 0 && m.rank.complete ? "win" : ""}" data-go="#r/${x.run}"><td class="mono">${esc(x.start)}</td><td class="mono">${esc(x.final)}</td><td class="num">${f(x.dE, 2)}</td><td class="num">${f(x.M, 3)}</td><td class="dim">${x.same ? "same as " + esc(x.same) : ""}${x.how === "static" ? " static" : ""}</td></tr>`).join("")}</tbody></table></div>` : ""}
    ${pend.map(x => `<div class="item"><span class="r"><span class="mono">${esc(x.label)}</span><span class="${x.state}">${WORD[x.state]}</span></span><span class="dim">${esc(x.note)} · ${esc(x.machine)}</span></div>`).join("")}
    <p class="dim">The phase comes from the symmetry of the structure, the magnetic state from the converged atomic moments. Folder names are only shown under “Started as”.</p></section>` : ""}
  </div><div class="stack">
    ${m.warn.length ? `<section class="box"><h2>Checks</h2><div>${m.warn.map(w => `<div class="warn"><span class="${w.level}" aria-label="${w.level}">${w.level === "info" ? "i" : "▲"}</span><span><b>${esc(w.title)}</b><br><span class="soft">${esc(w.text)}</span></span></div>`).join("")}</div></section>` : `<section class="box"><h2>Checks</h2><p class="dim">No problem found in the finished runs.</p></section>`}
    <section class="box"><h2>Results</h2>${kv([["Space group", p?.sym ? `${esc(p.sym)} (${p.sg})` : null], ["Lattice", p?.a ? (cub ? `a = ${f(p.a, 4)} Å` : uni ? `a = ${f(p.a, 4)}, c = ${f(p.c, 4)} Å<br>c/a = ${f(p.c / p.a, 4)}${p.ca_cubic ? ` (cubic setting ${f(p.ca_cubic, 4)})` : ""}` : `${f(p.a, 4)}, ${f(p.b, 4)}, ${f(p.c, 4)} Å`) : null],
      ["Volume", has(r.vol_atom) ? f(r.vol_atom, 3, " Å³/atom") : null], ["Change by relaxing", has(r.dV) ? f(r.dV, 2, " % volume") : null], ["Total moment", has(r.M) ? f(r.M, 3, " μ<sub>B</sub>/f.u.") : null],
      ["Atomic moments", r.site_m ? Object.entries(r.site_m).map(([k, v]) => `${esc(k)} ${v.slice(0, 4).map(x => f(x, 2)).join(", ")}${v.length > 4 ? " …" : ""}`).join("<br>") : null], [`Band gap (${esc(r.gap?.source || "")} mesh)`, gapText(r.gap)], ["Type", r.half_metal ? "half-metal" : null],
      ["Energy", has(r.E_atom) ? f(r.E_atom, 5, " eV/atom") : null], ["Formation energy", has(r.Hf) ? f(r.Hf, 4, " eV/atom") : r.Hf_missing ? `<span class="dim">needs matching ${esc(r.Hf_missing.join(", "))}</span>` : null],
      ["Bulk modulus, EOS", has(r.eos?.B0) ? `${f(r.eos.B0, 1)} GPa, B′ ${f(r.eos.B0p, 2)}` : null], ["Bulk modulus, elastic", e ? f(e.B, 1, " GPa") : null], ["Shear, Young", e && has(e.G) ? `${f(e.G, 1)}, ${f(e.E, 1)} GPa` : null], ["Poisson, B/G", e && has(e.nu) ? `${f(e.nu, 3)}, ${f(e.pugh, 2)}` : null],
      ["Elastic stability", e ? (e.stable ? "stable" : '<span class="failed">unstable</span>') : null], ["Lowest phonon", has(r.phonon_min) ? f(r.phonon_min, 2, " THz") : null], ["Magnetic anisotropy", r.mae ? r.mae.map(([a, v]) => `[${esc(a)}] ${f(v, 1)} μeV/atom`).join("<br>") : null]])}
      ${e ? `<details style="margin-top:14px"><summary>Elastic tensor (GPa)</summary><div class="scroll"><table>${e.C.map(row => `<tr>${row.map(v => `<td class="num">${f(v, 1)}</td>`).join("")}</tr>`).join("")}</table></div><p class="dim">Order xx yy zz yz zx xy, ${esc(e.what)}</p></details>` : ""}
      ${r.settings ? `<details style="margin-top:10px"><summary>Settings</summary>${kv(Object.entries(r.settings).map(([k, v]) => [esc(k), esc(v)]))}</details>` : ""}</section>
    <section class="box"><h2>Notes</h2>${noteForm(m.name)}${notes.map(note).join("")}</section>
  </div></div>
  <div class="plots" id="plots"></div>`;
}
const noteForm = name => `<form class="noteform tools" data-name="${esc(name)}"><textarea aria-label="New note" rows="2" style="flex:1;min-width:200px" placeholder="What did you do or decide?"></textarea><button>Save note</button></form>`;
const note = n => `<div class="item"><span class="r"><span class="dim">${n.name ? formula(n.name) + " · " : ""}${day(n.time)}</span><button class="quiet" type="button" data-del="${esc(n.id)}">delete</button></span><span style="white-space:pre-wrap">${esc(n.text)}</span></div>`;
function runsOf(m, s) {
  if (s === "pre") return `<p class="dim" style="margin:14px 0 0">${m.pre_rows.length ? "See the candidates under “Phases and magnetic states”." : "No pre-check runs."} ${skipBtn(m, s)}</p>`;
  return `<div class="list" style="margin-top:14px"><div class="top"><h3>${s} runs</h3>${skipBtn(m, s)}</div>${m.units[s].map(u => { const k = u.state === "running" && !u.live ? "unfinished" : u.state; return `<a class="item" href="#r/${u.run}"><span class="r"><span>${st(k)} <span class="${k}">${WORD[k]}</span> <span class="mono">${esc(u.what)}</span> ${u.other ? '<span class="partial">not the ground state</span>' : ""}</span><span class="dim">${esc([u.machine, ...u.also].join(", "))} · ${ago(u.time)}</span></span><span class="soft">${esc(u.note)}${u.runs > 1 ? " · " + u.runs + " runs" : ""}</span><span class="path">${esc(u.unit)}</span></a>`; }).join("") || `<p class="dim">Nothing collected for this stage.</p>`}</div>`;
}
const skipBtn = (m, s) => m.stages[s].state === "skip" ? `<button type="button" data-plan="need" data-m="${esc(m.name)}" data-s="${s}">mark as needed</button>` : ["missing", "ready"].includes(m.stages[s].state) || s === "pre" ? `<button type="button" data-plan="skip" data-m="${esc(m.name)}" data-s="${s}">not needed</button>` : "";

/* ------------------------------------------------------------------ structure viewer */
async function mount(box, id, small) {
  let d; try { d = await api("/api/structure?id=" + enc(id)); } catch (e) { box.innerHTML = `<p class="failed">${esc(e.message)}</p>`; return; }
  if (!box.isConnected) return;
  if (!d.own) { box.innerHTML = '<p class="dim">This file could not be read as a structure.</p>'; return; }
  box.innerHTML = `<canvas tabindex="0" role="img" aria-label="Crystal structure of ${esc(d.title)}, ${esc(d.label)}. Drag to rotate, wheel to zoom, arrow keys turn it."></canvas><div class="legend" style="margin-top:8px"></div><div class="tools">
   ${[["conv", "conventional"], ["prim", "primitive"], ["own", "as calculated"]].filter(c => d[c[0]]).map(c => `<button type="button" data-cell="${c[0]}">${c[1]}</button>`).join("")}
   <button type="button" data-t="bonds">bonds</button><button type="button" data-t="labels">labels</button>${d.moments ? '<button type="button" data-t="moments">moments</button>' : ""}
   <button type="button" data-look="0">a</button><button type="button" data-look="1">b</button><button type="button" data-look="2">c</button><button type="button" data-look="home">reset</button>
   <label class="dim">cells <input class="f" type="number" min="1" max="4" value="1" aria-label="repeat along every axis"></label></div>
   <p class="mono soft pick" style="min-height:1.5em;margin:8px 0 0"></p>
   <details><summary>Sites and cell</summary><div class="cellinfo"></div></details>`;
  const cv = new CrystalView(box.querySelector("canvas"), pk => {
    const D = (a, b) => Math.hypot(...a.p.map((v, i) => v - b.p[i]));
    let t = pk.length ? "" : "Click atoms to measure: two for a distance, three for an angle.";
    if (pk.length === 1) t = `${pk[0].el}  (${pk[0].f.map(v => v.toFixed(3)).join(", ")})` + (pk[0].m !== null ? `  ${pk[0].m.toFixed(2)} μB` : "");
    if (pk.length === 2) t = `${pk[0].el} – ${pk[1].el}  ${D(pk[0], pk[1]).toFixed(3)} Å`;
    if (pk.length === 3) { const [a, b, c] = pk, x = D(a, b), y = D(b, c), z = D(a, c); t = `${a.el} – ${b.el} – ${c.el}  ${(Math.acos(Math.max(-1, Math.min(1, (x * x + y * y - z * z) / (2 * x * y)))) * 180 / Math.PI).toFixed(1)}°`; }
    box.querySelector(".pick").textContent = t;
  });
  if (!d.conv || d.conv.el.length > 200) cv.opt.cell = "own";
  const sync = () => {
    const c = cv.cell(), els = [...new Set(c.el)], V = Math.abs(det(c.L));
    box.querySelector(".legend").innerHTML = els.map(e => `<span><i class="ball" style="background:${ELEMENTS[e][0]}"></i>${esc(e)}</span>`).join("") + `<span>${c.el.length} atoms</span>`;
    box.querySelectorAll("[data-cell]").forEach(b => { b.classList.toggle("on", b.dataset.cell === cv.opt.cell); b.setAttribute("aria-pressed", b.dataset.cell === cv.opt.cell); });
    box.querySelectorAll("[data-t]").forEach(b => { b.classList.toggle("on", cv.opt[b.dataset.t]); b.setAttribute("aria-pressed", cv.opt[b.dataset.t]); });
    const len = c.L.map(v => Math.hypot(...v)), ang = [[1, 2], [0, 2], [0, 1]].map(([i, j]) => Math.acos(c.L[i].reduce((s, v, k) => s + v * c.L[j][k], 0) / len[i] / len[j]) * 180 / Math.PI);
    box.querySelector(".cellinfo").innerHTML = kv([["a, b, c", len.map(v => v.toFixed(4)).join(", ") + " Å"], ["α, β, γ", ang.map(v => v.toFixed(2)).join(", ") + "°"], ["Volume", V.toFixed(3) + " Å³"], ...(d.before && d.before.label !== d.label ? [["Before relaxing", esc(d.before.label + ", " + d.before.sym)]] : [])])
      + `<table style="margin-top:8px"><thead><tr><th>Element</th><th>Site</th><th>Site symmetry</th></tr></thead><tbody>${d.sites.map(s => `<tr><td class="mono">${esc(s.el)}</td><td class="mono">${esc(s.wyckoff)}</td><td class="mono">${esc(s.sym)}</td></tr>`).join("")}</tbody></table><p class="path">${esc(d.machine)}: ${esc(d.path)}</p>`;
  };
  box.addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.cell) cv.set({ cell: b.dataset.cell });
    if (b.dataset.t) cv.set(b.dataset.t === "moments" && !cv.opt.moments ? { moments: true, cell: "own" } : { [b.dataset.t]: !cv.opt[b.dataset.t] });
    if (b.dataset.look) b.dataset.look === "home" ? cv.home() : cv.look(+b.dataset.look);
    sync();
  });
  box.querySelector("input").addEventListener("input", e => { const n = Math.max(1, Math.min(4, +e.target.value || 1)); cv.set({ n: [n, n, n] }); });
  cv.load(d); sync(); box.view = cv;
}
const det = L => L[0][0] * (L[1][1] * L[2][2] - L[1][2] * L[2][1]) - L[0][1] * (L[1][0] * L[2][2] - L[1][2] * L[2][0]) + L[0][2] * (L[1][0] * L[2][1] - L[1][1] * L[2][0]);
function structures(a, b) {
  const opt = sel => `<option value="">choose a structure</option>` + S.structures.map(s => `<option value="${s.id}" ${s.id === sel ? "selected" : ""}>${esc(`${s.name}  ${s.label}  ${s.from}  (${s.machine})`)}</option>`).join("");
  const kinds = {}; S.structures.forEach(s => { (kinds[s.name] ||= {}); (kinds[s.name][s.label] ||= []).push(s); });
  a = a || S.structures[0]?.id;
  return `<div class="top"><h1>Structures</h1><span class="dim">every POSCAR and CONTCAR in the inbox, phases found from the symmetry</span></div>${S.structures.length ? "" : `<p class="dim">No structures yet. Loose POSCAR files work too: put them in a folder inside the inbox.</p>`}
  <div class="split">${[a, b].map((x, i) => `<section class="box viewer"><select data-slot="${i}" aria-label="Structure ${i + 1}" style="width:100%;margin-bottom:10px">${opt(x)}</select><div id="v${i + 1}" data-id="${x || ""}">${x ? "" : '<p class="dim">Choose a second structure to compare.</p>'}</div></section>`).join("")}</div>
  <section class="box scroll"><table><thead><tr><th>Formula</th><th>Phase</th><th>Space group</th><th>Files</th></tr></thead><tbody>${Object.entries(kinds).flatMap(([n, ph]) => Object.entries(ph).map(([l, ss], i) => `<tr class="go" data-go="#s/${ss[0].id}"><td class="mono">${i ? "" : formula(n)}</td><td class="mono"><a style="text-decoration:none" href="#s/${ss[0].id}">${esc(l)}</a></td><td class="mono soft">${esc(ss[0].sym)}</td><td class="dim">${ss.length}</td></tr>`)).join("")}</tbody></table></section>`;
}

/* ------------------------------------------------------------------ charts */
function chart(o) {
  const W = 560, H = o.h || 300, L = 58, R = o.right || 14, T = 12, B = 40, xs = o.series.flatMap(s => s.x), ys = o.series.flatMap(s => s.y).filter(has);
  let [x0, x1] = o.xr || [Math.min(...xs), Math.max(...xs)], [y0, y1] = o.yr || [Math.min(...ys), Math.max(...ys)];
  if (x0 === x1) { x0 -= 1; x1 += 1; } if (y0 === y1) { y0 -= 1; y1 += 1; }
  if (!o.yr) { const p = (y1 - y0) * 0.07; y0 -= p; y1 += p; } if (!o.xr && !o.tight) { const p = (x1 - x0) * 0.03; x0 -= p; x1 += p; }
  const X = v => L + (v - x0) / (x1 - x0) * (W - L - R), Y = v => H - B - (v - y0) / (y1 - y0) * (H - T - B), id = "c" + Math.random().toString(36).slice(2, 9);
  const nice = (a, b, n) => { const r = (b - a) / n, p = 10 ** Math.floor(Math.log10(r)), s = [1, 2, 5, 10].map(m => m * p).find(v => v >= r), out = []; for (let v = Math.ceil(a / s) * s; v <= b + s * 1e-6; v += s) out.push(+v.toPrecision(10)); return out; };
  let g = "";
  for (const v of nice(y0, y1, 5)) g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${L - 8}" y="${Y(v) + 4}" text-anchor="end">${o.yfmt ? o.yfmt(v) : v}</text>`;
  if (o.ticks) o.ticks.forEach(([v, t]) => g += `<line x1="${X(v)}" x2="${X(v)}" y1="${T}" y2="${H - B}" stroke="var(--line)"/><text x="${X(v)}" y="${H - B + 17}" text-anchor="middle">${esc(t)}</text>`);
  else for (const v of nice(x0, x1, 6).filter(v => !o.int || Number.isInteger(v))) g += `<text x="${X(v)}" y="${H - B + 17}" text-anchor="middle">${v}</text>`;
  if (has(o.hline)) g += `<line x1="${L}" x2="${W - R}" y1="${Y(o.hline)}" y2="${Y(o.hline)}" stroke="var(--dim)" stroke-dasharray="4 3"/>`;
  if (has(o.vline)) g += `<line x1="${X(o.vline)}" x2="${X(o.vline)}" y1="${T}" y2="${H - B}" stroke="var(--dim)" stroke-dasharray="4 3"/>`;
  const clip = `<clipPath id="${id}"><rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/></clipPath>`;
  let body = "";
  for (const s of o.series) {
    if (!s.dots) { let d = "", pen = false; const br = new Set(s.breaks || []); s.x.forEach((x, i) => { if (!has(s.y[i])) { pen = false; return; } if (br.has(i)) pen = false; d += (pen ? "L" : "M") + X(x).toFixed(1) + " " + Y(s.y[i]).toFixed(1); pen = true; }); body += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.w || 2}" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""} stroke-linejoin="round"/>`; }
    if (s.dots || s.x.length === 1) body += s.x.map((x, i) => `<circle cx="${X(x)}" cy="${Y(s.y[i])}" r="4.5" fill="${s.color}" stroke="var(--panel)" stroke-width="2"/>`).join("");
  }
  const named = o.series.filter((s, i, a) => s.name && a.findIndex(q => q.name === s.name) === i);
  const html = `<section class="box plot"><div class="top"><h2>${o.title}</h2><span class="dim">${o.sub || ""}</span><button type="button" class="push quiet noprint" data-csv="${id}">data</button></div>${named.length > 1 ? `<div class="legend" style="margin-top:8px">${named.map(s => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("")}</div>` : ""}
   <svg viewBox="0 0 ${W} ${H}" data-chart="${id}" role="img" aria-label="${o.title}, ${esc(o.ylabel)} against ${esc(o.xlabel)}">${clip}${g}<g clip-path="url(#${id})">${body}</g><line class="cross" y1="${T}" y2="${H - B}" stroke="var(--accent)" visibility="hidden"/><rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>
   <text x="${(L + W - R) / 2}" y="${H - 6}" text-anchor="middle">${esc(o.xlabel)}</text><text transform="translate(13 ${(T + H - B) / 2}) rotate(-90)" text-anchor="middle">${esc(o.ylabel)}</text></svg></section>`;
  chart.all[id] = { o, X, Y, L, R, W, H, x0, x1, y0, y1 }; return html;
}
chart.all = {};
document.addEventListener("pointermove", e => {
  const tip = $("#tip"), svg = e.target.closest?.("svg[data-chart]"), cell = e.target.closest?.("[data-tip]");
  document.querySelectorAll(".cross[visibility=visible]").forEach(c => c.setAttribute("visibility", "hidden"));
  if (!svg && !cell) { tip.hidden = true; return; }
  if (cell) tip.textContent = cell.dataset.tip;
  else {
    const c = chart.all[svg.dataset.chart]; if (!c) return;
    const b = svg.getBoundingClientRect(), px = (e.clientX - b.left) / b.width * c.W, py = (e.clientY - b.top) / b.height * c.H;
    if (px < c.L || px > c.W - c.R) { tip.hidden = true; return; }
    const v = c.x0 + (px - c.L) / (c.W - c.L - c.R) * (c.x1 - c.x0), near = s => s.x.reduce((k, x, i) => Math.abs(x - v) < Math.abs(s.x[k] - v) ? i : k, 0);
    let ss = c.o.series.filter(s => !s.quiet);
    if (c.o.nearest) { let best = null; for (const s of ss) { const i = near(s), d = Math.abs(c.Y(s.y[i]) - py); if (!best || d < best[0]) best = [d, s]; } ss = [best[1]]; }
    const i0 = near(ss[0]), x = c.X(ss[0].x[i0]), cr = svg.querySelector(".cross"); cr.setAttribute("x1", x); cr.setAttribute("x2", x); cr.setAttribute("visibility", "visible");
    tip.textContent = (c.o.nearest ? "" : `${c.o.xlabel}: ${+ss[0].x[i0].toPrecision(6)}\n`) + ss.map(s => `${s.name || c.o.ylabel}: ${c.o.tipfmt ? c.o.tipfmt(s.y[near(s)]) : +(+s.y[near(s)]).toPrecision(5)}`).join("\n");
  }
  tip.hidden = false; const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.min(innerWidth - w - 8, e.clientX + 14) + "px"; tip.style.top = Math.max(8, e.clientY - h - 12) + "px";
});
function csvOf(id) {
  const o = chart.all[id].o, rows = [["series", o.xlabel, o.ylabel]]; o.series.forEach((s, k) => s.x.forEach((x, i) => rows.push([s.name || "series " + (k + 1), x, s.y[i]])));
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob(["\ufeff" + rows.map(r => r.map(c => /[",\n]/.test(c) ? `"${String(c).replace(/"/g, '""')}"` : c).join(",")).join("\n")], { type: "text/csv" })); a.download = o.title.replace(/<[^>]+>|\W+/g, "_") + ".csv"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
async function plots(key) {
  const box = $("#plots"), m = mat(key); let d; try { d = await api("/api/plots?key=" + enc(key)); } catch (e) { box.innerHTML = `<p class="failed">${esc(e.message)}</p>`; return; }
  if (!box.isConnected) return;
  let h = "";
  if (d.dos) {
    const s = d.dos, sr = [], add = (n, a, c, w) => a.forEach((y, k) => sr.push({ name: n, x: s.e, y: k ? y.map(v => -v) : y, color: c, w }));
    add("total", s.total, "var(--s0)", 2); Object.entries(s.el).slice(0, 5).forEach(([e, a], i) => add(e, a, `var(--s${i + 1})`, 1.5));
    h += chart({ title: "Density of states", sub: esc(s.what) + (s.stage === "scf" ? ", from the SCF run" : "") + (s.spin ? ", spin down below zero" : ""), series: sr, xlabel: "E − E_F (eV)", ylabel: "states/eV/cell", vline: 0, hline: s.spin ? 0 : null, tight: true });
  }
  const [b0, b1] = [d.bands.find(b => !b.soc), d.bands.find(b => b.soc)], same = b0 && b1 && b0.ticks.map(t => t[1]).join() === b1.ticks.map(t => t[1]).join() && Math.abs(b0.x.at(-1) / b1.x.at(-1) - 1) < 0.03;
  if (same) {
    const k = b0.x.at(-1) / b1.x.at(-1), sr = [...b0.bands.flat().map(y => ({ name: "without SOC", x: b0.x, y, color: "var(--s1)", w: 1.4, breaks: b0.breaks })), ...b1.bands.flat().map(y => ({ name: "with SOC", x: b1.x.map(v => v * k), y, color: "var(--s2)", w: 1.4, breaks: b1.breaks }))];
    h += chart({ title: "Bands with and without SOC", sub: "each relative to its own E_F" + (b0.ef_from_scf && b1.ef_from_scf ? "" : ", E_F of a band run: check it"), series: sr, xlabel: "k-path", ylabel: "E − E_F (eV)", yr: [-3, 3], hline: 0, ticks: b0.ticks, tight: true, nearest: true, h: 360 });
  }
  for (const b of d.bands) {
    if (same && b.soc) continue;
    const sr = b.bands.flatMap((sp, k) => sp.map(y => ({ name: b.soc ? "with SOC" : b.bands.length > 1 ? (k ? "spin down" : "spin up") : "bands", x: b.x, y, color: `var(--s${k + 1})`, w: 1.4, breaks: b.breaks })));
    h += chart({ title: b.soc ? "Bands with SOC" : "Bands", sub: esc(b.what) + (b.ef_from_scf ? ", E_F from the SCF run" : ", E_F of the band run: check it"), series: sr, xlabel: "k-path", ylabel: "E − E_F (eV)", yr: [-6, 4], hline: 0, ticks: b.ticks, tight: true, nearest: true, h: 360 });
  }
  if (m.res.eos) {
    const e = m.res.eos, sr = []; if (e.fitV) sr.push({ name: "Birch-Murnaghan fit", x: e.fitV, y: e.fitE, color: "var(--s1)" }); sr.push({ name: "calculated", x: e.V, y: e.E, color: "var(--s2)", dots: true });
    h += chart({ title: "Equation of state", sub: has(e.B0) ? `V0 ${f(e.V0, 3)} Å³/atom, B0 ${f(e.B0, 1)} GPa, rms ${f(e.rms, 2)} meV` : "5 volumes needed for a fit", series: sr, xlabel: "V (Å³/atom)", ylabel: "E − E_min (meV/atom)", vline: e.V0 });
  }
  if (d.phonon) h += chart({ title: "Phonons", sub: d.phonon.min < -0.1 ? "imaginary modes drawn below zero" : "no imaginary modes", series: d.phonon.lines.map(([x, y]) => ({ name: "frequency", x, y, color: "var(--s1)", w: 1.4 })), xlabel: "q-path", ylabel: "frequency (THz)", hline: 0, ticks: d.phonon.ticks, tight: true, nearest: true, h: 340 });
  if (d.reports.length) h += `<section class="box"><h2>Reports from your scripts</h2>${d.reports.map(r => `<details style="margin-top:10px" data-text="${r.id}"><summary>${esc(r.name)}</summary><pre>loading</pre></details>`).join("")}</section>`;
  box.innerHTML = h;
}

/* ------------------------------------------------------------------ one run */
async function runPage(id) {
  let r; try { r = await api("/api/run?id=" + enc(id)); } catch (e) { main.innerHTML = `<p class="failed">${esc(e.message)}</p>`; return; }
  if (location.hash !== "#r/" + id) return;
  const m = S.materials.find(x => x.name === r.name), d = r.d, set = r.set;
  main.innerHTML = `<div class="top"><h1>${formula(r.name)} <span class="soft">${r.stage === "prep" ? "pre-check" : esc(r.stage)}</span></h1><span class="mono accent">${esc(r.what)}</span>${st(r.state)}<span class="${r.state}">${WORD[r.state]}</span>${m ? `<a class="btn push" href="#m/${enc(m.key)}">back to ${formula(m.name)}</a>` : ""}</div>
  <p class="path" style="margin:0">${esc(r.machine)}: ${esc(r.path)}${r.also.length ? " · same run also on " + esc(r.also.join(", ")) : ""}</p>
  <div class="detail"><section class="box viewer"><h2>Structure</h2><div id="v1"></div></section><div class="stack"><section class="box"><h2>Numbers</h2>${kv([["State", esc(r.note)], ["Last output", ago(r.time)], ["E0", has(r.E) ? f(r.E, 6, " eV") : null], ["Per atom", has(r.E) && r.n ? f(r.E / r.n, 6, " eV") : null], ["Total moment", has(r.M) ? f(r.M, 4, " μ<sub>B</sub>/cell") : null], ["Fermi energy", has(d.efermi) ? f(d.efermi, 4, " eV") : null], ["Pressure", has(d.pressure) ? f(d.pressure, 2, " kB") : null], ["Wall time", has(d.seconds) ? (d.seconds > 5400 ? f(d.seconds / 3600, 1, " h") : f(d.seconds / 60, 1, " min")) : null]])}</section>
  <section class="box"><h2>Settings</h2>${kv([["VASP", esc(d.vasp)], ["Irreducible k-points", d.nk], ["k-spacing", has(r.k) ? f(r.k, 3, " 1/Å") : null], ["ISMEAR", d.ismear], ...Object.entries(set).map(([k, v]) => [esc(k), esc(v)])])}</section></div></div>
  <div class="plots">${r.scf.length > 1 ? chart({ title: "Electronic convergence", sub: "last ionic step", series: [{ x: r.scf.map((_, i) => i + 1), y: r.scf.map(v => Math.log10(v)), color: "var(--s1)" }], xlabel: "iteration", ylabel: "|dE| (eV)", yfmt: v => "1e" + v, tipfmt: v => (10 ** v).toExponential(1), int: true }) : ""}
  ${r.ionic.length > 1 ? chart({ title: "Energy during relaxation", sub: "relative to the last step", series: [{ x: r.ionic.map((_, i) => i + 1), y: r.ionic, color: "var(--s1)" }], xlabel: "ionic step", ylabel: "meV/atom", int: true }) : ""}
  <section class="box"><h2>INCAR</h2><pre>${esc(r.incar || "not collected")}</pre></section><section class="box"><h2>KPOINTS</h2><pre>${esc(r.kpoints || "not collected")}</pre></section></div>`;
  mount($("#v1"), id);
}

/* ------------------------------------------------------------------ checks */
const warnRow = w => `<div class="warn"><span class="${w.level}" aria-label="${w.level}">${w.level === "info" ? "i" : "▲"}</span><span><b>${esc(w.title)}</b><br><span class="soft">${esc(w.text)}</span></span></div>`;
const consTable = m => { const K = ["ENCUT", "k-spacing", "functional", "+U", "vdW", "POTCAR"]; return m.consistency.length ? `<div class="scroll"><table><thead><tr><th>Stage</th><th class="num">Runs</th>${K.map(k => `<th>${k === "ENCUT" ? "ENCUT (eV)" : k === "k-spacing" ? "k-spacing (1/Å)" : k}</th>`).join("")}</tr></thead><tbody>${m.consistency.map(r => `<tr><td class="mono">${LONG[r.stage] || r.stage}</td><td class="num">${r.runs}</td>${K.map(k => `<td class="mono ${r.cells[k].bad ? "partial" : "soft"}">${r.cells[k].bad ? "▲ " : ""}${esc(r.cells[k].text) || "–"}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : '<p class="dim">No finished run yet.</p>'; };
function checks() {
  const ms = S.materials.filter(m => m.consistency.length || m.warn.length), n = l => ms.reduce((a, m) => a + m.warn.filter(w => w.level === l).length, 0), odd = m => m.consistency.some(r => Object.values(r.cells).some(c => c.bad));
  const rank = m => m.warn.some(w => w.level === "serious") ? 0 : m.warn.some(w => w.level === "warning") || odd(m) ? 1 : 2; ms.sort((a, b) => rank(a) - rank(b));
  return `<div class="top"><h1>Checks</h1><span class="failed">${n("serious")} serious</span><span class="partial">${n("warning")} warnings</span><span class="running">${n("info")} notes</span></div>
  ${ms.map(m => `<section class="box"><div class="top"><a class="mono" style="text-decoration:none;font-weight:600;font-size:15px" href="#m/${enc(m.key)}">${formula(m.name)}</a><span class="mono accent">${gs(m)}</span></div><div style="margin-top:8px">${m.warn.map(warnRow).join("") || '<p class="dim">No problem found.</p>'}</div><details ${odd(m) ? "open" : ""} style="margin-top:8px"><summary>${odd(m) ? "Settings differ between runs" : "Settings agree in all finished runs"}</summary>${consTable(m)}</details></section>`).join("") || '<p class="dim">No finished runs to check yet.</p>'}
  <p class="dim">▲ marks a setting that differs from most runs of the same material. A denser k-mesh for DOS or SOC is normal, so the k-spacing is only marked inside the pre-check and the EOS, where energies are compared.</p>`;
}

/* ------------------------------------------------------------------ compare, timeline, summary */
const COLS = [["name", "Material", m => m.name], ["ph", "Phase", m => m.res.phase?.label], ["mag", "Magnetic", m => m.res.mag], ["a", "a (Å)", m => m.res.phase?.a, 3], ["ca", "c/a", m => m.res.phase?.a ? m.res.phase.c / m.res.phase.a : null, 3], ["M", "M (μB/f.u.)", m => m.res.M, 3],
  ["gap", "Gap (eV)", m => m.res.gap ? m.res.gap.total ?? 0 : null, 2], ["next", "To next state (meV/atom)", m => m.rank?.complete ? m.rank.margin : null, 2], ["Hf", "ΔH_f (eV/atom)", m => m.res.Hf, 3], ["B", "B (GPa)", m => m.res.elastic?.B ?? m.res.eos?.B0, 0], ["G", "G (GPa)", m => m.res.elastic?.G, 0], ["ph0", "Lowest phonon (THz)", m => m.res.phonon_min, 2], ["done", "Done", m => m.pct * 100, 0]];
function compare() {
  const col = COLS.find(c => c[0] === sortKey), ms = S.materials.filter(m => !m.element).sort((a, b) => { const x = col[2](a), y = col[2](b); if (!has(x) || !has(y)) return has(y) - has(x); return (x > y ? 1 : x < y ? -1 : 0) * sortDir; });
  return `<div class="top"><h1>Compare</h1><span class="dim">ground state of every material, click a heading to sort</span><a class="btn push" href="/results.csv">Download CSV</a></div>
  <section class="box scroll"><table><thead><tr>${COLS.map(c => `<th class="${c[3] !== undefined ? "num" : ""}" ${c[0] === sortKey ? `aria-sort="${sortDir > 0 ? "ascending" : "descending"}"` : ""}><button type="button" data-sort="${c[0]}">${c[1]}${c[0] === sortKey ? (sortDir > 0 ? " ↑" : " ↓") : ""}</button></th>`).join("")}</tr></thead><tbody>${ms.map(m => `<tr class="go" data-go="#m/${enc(m.key)}">${COLS.map(c => { const v = c[2](m); return c[0] === "name" ? `<td><a class="mono" style="text-decoration:none" href="#m/${enc(m.key)}">${formula(v)}</a></td>` : c[3] !== undefined ? `<td class="num">${has(v) ? f(v, c[3]) + (c[0] === "done" ? "%" : "") : '<span class="skip">–</span>'}</td>` : `<td class="mono">${esc(v) || '<span class="skip">–</span>'}</td>`; }).join("")}</tr>`).join("")}</tbody></table></section>
  <p class="dim">c/a uses the conventional cell; for L21-tet and XA-tet the cubic value is √2. Gap 0 means metallic. The B column shows the elastic value if there is one, otherwise the EOS value. ΔH_f appears only when your own element runs have the same ENCUT, functional and POTCAR.</p>`;
}
function groupDays(log) { const g = []; for (const l of log) { const d = day(l.time); if (!g.length || g.at(-1)[0] !== d) g.push([d, []]); g.at(-1)[1].push(l); } return g; }
function timeline() {
  const mix = [...S.log.filter(l => l.state !== "ready"), ...S.notes.map(n => ({ note: n, time: n.time }))].sort((a, b) => b.time - a.time);
  return `<div class="top"><h1>Timeline</h1><span class="dim">everything you did, by the time of the last output</span></div><section class="box">${noteForm("")}</section>
  <section>${groupDays(mix).map(([d, ls]) => `<div class="day"><b>${d}</b><div class="list" style="margin:0">${ls.map(l => l.note?.text ? note(l.note) : logline(l)).join("")}</div></div>`).join("") || '<p class="dim">Nothing yet.</p>'}</section>`;
}
let span = 7;
function summary() {
  const now = Date.now() / 1000, t0 = now - span * 86400, done = S.log.filter(l => l.time > t0 && l.state === "done"), by = {}, cap = (a, n) => a.length > n ? [...a.slice(0, n), `and ${a.length - n} more`] : a;
  done.forEach(l => (by[l.name] ||= new Set()).add(l.stage));
  const all = S.materials.filter(m => !m.element), need = all.reduce((a, m) => a + m.total, 0), got = all.reduce((a, m) => a + m.done, 0);
  const order = s => S.stages.filter(x => s.has(x)).map(x => LONG[x] || x).join(", "), mats = Object.keys(by).map(n => S.materials.find(m => m.name === n)).filter(m => m && !m.element), els = Object.keys(by).filter(n => S.materials.find(m => m.name === n)?.element);
  const prob = cap([...flat().filter(a => a.x.state === "failed").map(a => `<b>${formula(a.m.name)}</b> ${LONG[a.s] || a.s}: ${esc(a.x.note)}`), ...S.materials.flatMap(m => m.warn.filter(w => w.level === "serious").map(w => `<b>${formula(m.name)}</b> ${esc(w.title.toLowerCase())}: ${esc(w.text)}`))], 5);
  const next = cap(all.filter(m => m.todo.some(t => !t.after)).map(m => `<b>${formula(m.name)}</b> ${m.todo.filter(t => !t.after).map(t => LONG[t.stage] || t.stage).join(", ")}`), 7), notes = cap(S.notes.filter(n => n.time > t0).reverse().map(n => `${n.name ? `<b>${formula(n.name)}</b> ` : ""}${esc(n.text.length > 160 ? n.text.slice(0, 160) + " …" : n.text)}`), 4);
  const ul = (a, none) => a.length ? `<ul>${a.map(x => `<li>${x}</li>`).join("")}</ul>` : `<p class="dim">${none}</p>`, rows = mats.slice(0, 12);
  return `<div class="top noprint"><h1>Summary</h1><span class="dim">one page to print or save as PDF</span><span class="push">${[7, 14, 30].map(d => `<button type="button" data-span="${d}" class="${d === span ? "on" : ""}">${d} days</button>`).join(" ")} <button type="button" data-print>Print or PDF</button></span></div>
  <article class="box report"><div class="top"><h1>DFT progress report</h1><span class="dim push">${day(t0)} to ${day(now)}</span></div>
  <p>${done.length} calculation folder${done.length === 1 ? "" : "s"} finished for ${mats.length} compound${mats.length === 1 ? "" : "s"}. Overall, ${got} of ${need} planned stages are done.</p>
  <h2>Finished</h2>${rows.length ? `<table><thead><tr><th>Material</th><th>Finished stages</th><th>Ground state</th><th class="num">a (Å)</th><th class="num">M (μ<sub>B</sub>/f.u.)</th><th class="num">Next state (meV/atom)</th></tr></thead><tbody>${rows.map(m => `<tr><td class="mono">${formula(m.name)}</td><td>${order(by[m.name])}</td><td class="mono">${gs(m)}</td><td class="num">${f(m.res.phase?.a, 3)}</td><td class="num">${f(m.res.M, 2)}</td><td class="num">${m.rank?.complete && has(m.rank.margin) ? "+" + f(m.rank.margin, 1) : ""}</td></tr>`).join("")}</tbody></table>${mats.length > rows.length ? `<p class="dim">and ${mats.length - rows.length} more</p>` : ""}` : '<p class="dim">No compound finished a stage in this time.</p>'}${els.length ? `<p class="dim">Reference elements: ${esc(els.join(", "))}</p>` : ""}
  <div class="two"><div><h2>Open problems</h2>${ul(prob, "None.")}</div><div><h2>Next steps</h2>${ul(next, "Nothing waits to be started.")}</div></div>
  ${notes.length ? `<h2>Notes</h2>${ul(notes, "")}` : ""}</article>`;
}

/* ------------------------------------------------------------------ routing and events */
function show(keep) {
  if (!S) return;
  const [page, ...rest] = location.hash.slice(1).split("/"), a = rest.map(decodeURIComponent), y = scrollY; chart.all = {}; $("#tip").hidden = true;
  nav(page || "home"); view = location.hash;
  if (page === "r") { main.innerHTML = '<p class="dim">loading</p>'; runPage(a[0]); }
  else main.innerHTML = page === "m" ? material(a[0]) : page === "s" || page === "structures" ? structures(a[0], a[1]) : ({ materials, compare, checks, timeline, summary }[page] || home)();
  if (page === "m" && mat(a[0])) { const m = mat(a[0]); if (m.res.structure) mount($("#v1"), m.res.structure); plots(a[0]); }
  if (page === "s" || page === "structures") document.querySelectorAll("[id^=v][data-id]").forEach(b => b.dataset.id && mount(b, b.dataset.id));
  scrollTo(0, keep ? y : 0);
}
const act = async (u, b, ok) => { try { const r = await api(u, b); toast(ok || "OK: " + r.ok); await poll(true); } catch (e) { toast(e.message); } };
document.addEventListener("click", e => {
  const b = e.target.closest("button"), row = e.target.closest("tr[data-go]");
  if (b?.dataset.stage) { const box = $("#runs"), s = b.dataset.stage; if (box.dataset.s === s) { box.innerHTML = ""; box.dataset.s = ""; } else { box.dataset.s = s; box.innerHTML = runsOf(mat(decodeURIComponent(location.hash.split("/")[1])), s); } }
  else if (b?.dataset.plan) act("/api/plan", { cmd: b.dataset.plan, args: [b.dataset.m, b.dataset.s] });
  else if (b?.dataset.del) act("/api/note", { delete: b.dataset.del }, "Note deleted");
  else if (b?.dataset.sort) { sortDir = sortKey === b.dataset.sort ? -sortDir : 1; sortKey = b.dataset.sort; show(true); }
  else if (b?.dataset.span) { span = +b.dataset.span; show(true); }
  else if (b && "print" in b.dataset) print();
  else if (b?.dataset.csv) csvOf(b.dataset.csv);
  else if (row && !e.target.closest("a,button")) location.hash = row.dataset.go;
});
document.addEventListener("toggle", async e => { const d = e.target; if (d.dataset?.text && d.open && !d.dataset.ok) { d.dataset.ok = 1; const r = await fetch("/api/text?id=" + enc(d.dataset.text)); d.querySelector("pre").textContent = await r.text(); } }, true);
document.addEventListener("change", e => { if (e.target.dataset.slot) { const v = [...document.querySelectorAll("[data-slot]")].map(s => s.value).filter(Boolean); location.hash = "#s/" + v.join("/"); } });
document.addEventListener("submit", e => { if (!e.target.matches(".noteform")) return; e.preventDefault(); const t = e.target.querySelector("textarea"); if (t.value.trim()) { const v = t.value; t.value = ""; act("/api/note", { text: v, name: e.target.dataset.name }, "Note saved"); } });
addEventListener("hashchange", () => show());

/* command bar */
const q = $("#q"), hints = $("#hints"); let hi = 0, list = [];
const CMDS = [["/add", "plan a new material: /add Mn2OsGa"], ["/forget", "hide a material"], ["/skip", "stage not needed: /skip Mn2OsAl phonon"], ["/need", "stage needed again"], ["/refresh", "read the inbox again"], ["/csv", "download all results"], ...PAGES.map(([p, t]) => ["/" + p, "open " + t])];
function suggest() {
  const t = q.value, w = t.trimStart().split(/\s+/), low = w.at(-1).toLowerCase(); list = [];
  if (!S || !t.trim()) list = [];
  else if (t.startsWith("/") && w.length === 1) list = CMDS.filter(c => c[0].startsWith(t)).map(c => ({ t: c[0], h: c[1], fill: /add|forget|skip|need/.test(c[0]) ? c[0] + " " : null }));
  else if (["/forget", "/skip", "/need"].includes(w[0]) && w.length === 2) list = S.materials.filter(m => m.name.toLowerCase().startsWith(low)).map(m => ({ t: `${w[0]} ${m.name}`, fill: w[0] === "/forget" ? null : `${w[0]} ${m.name} ` }));
  else if (["/skip", "/need"].includes(w[0]) && w.length > 2) list = S.stages.filter(s => s.startsWith(low)).map(s => ({ t: [...w.slice(0, -1), s].join(" ") }));
  else if (!t.startsWith("/")) list = S.materials.filter(m => m.name.toLowerCase().includes(low)).map(m => ({ t: m.name, h: (m.rank?.gs || m.res.phase?.label || "") + `  ${m.done}/${m.total}`, go: "#m/" + enc(m.key) }));
  list = list.slice(0, 9); hi = Math.min(hi, Math.max(0, list.length - 1)); hints.hidden = !list.length;
  hints.innerHTML = list.map((x, i) => `<div class="${i === hi ? "on" : ""}" data-i="${i}">${esc(x.t)}<small>${esc(x.h || "")}</small></div>`).join("");
}
function take(x) {
  if (x?.go) { location.hash = x.go; q.value = ""; } else if (x?.fill) { q.value = x.fill; }
  else {
    const [c, ...a] = (x ? x.t : q.value).trim().split(/\s+/), cmd = c.slice(1).toLowerCase(); if (!c) return;
    if (!c.startsWith("/")) toast("No material called " + c);
    else if (PAGES.some(p => p[0] === cmd)) location.hash = "#" + cmd;
    else if (cmd === "refresh") act("/api/refresh", {});
    else if (cmd === "csv") location.href = "/results.csv";
    else act("/api/plan", { cmd, args: a });
    q.value = "";
  }
  hi = 0; suggest();
}
q.addEventListener("input", () => { hi = 0; suggest(); });
q.addEventListener("keydown", e => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); hi = (hi + (e.key === "ArrowDown" ? 1 : list.length - 1)) % (list.length || 1); suggest(); }
  if (e.key === "Tab" && list.length) { e.preventDefault(); q.value = list[hi].fill || list[hi].t; suggest(); }
  if (e.key === "Escape") { q.value = ""; suggest(); q.blur(); }
});
q.addEventListener("blur", () => setTimeout(() => hints.hidden = true, 150));
hints.addEventListener("pointerdown", e => { const d = e.target.closest("[data-i]"); if (d) { e.preventDefault(); take(list[+d.dataset.i]); } });
$("#cmd").addEventListener("submit", e => { e.preventDefault(); take(list[hi]); });
addEventListener("keydown", e => { if (e.key === "/" && !e.target.matches("input,textarea,select")) { e.preventDefault(); q.focus(); q.value = "/"; suggest(); } });
const theme = t => { document.documentElement.dataset.theme = t; $("#theme").textContent = t === "dark" ? "light" : "dark"; try { localStorage.theme = t; } catch { } document.querySelectorAll("[id^=v]").forEach(b => b.view?.draw()); };
$("#theme").addEventListener("click", () => theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));

async function poll(now) {
  try {
    const j = await api("/api/state" + (S ? "?v=" + S.version : ""));
    if (!j.same && j.materials) {
      S = j;
      const typing = document.activeElement?.matches("textarea") && document.activeElement.value;        // do not wipe a half-written note
      if (!typing || now) show(!!view); else view = null;
    } else if (view === null && S) { if (!(document.activeElement?.matches("textarea") && document.activeElement.value)) show(true); }
    $("#status").textContent = j.error ? "error: " + j.error : j.busy || !S ? "reading the inbox" : "up to date";
  } catch (e) { $("#status").textContent = e instanceof TypeError ? "server stopped, start start.bat" : e.message; }
}
try { theme(localStorage.theme || "dark"); lastVisit = +localStorage.lastVisit || 0; localStorage.lastVisit = Date.now() / 1000; } catch { }
(async function loop() { await poll(); setTimeout(loop, S ? 4000 : 700); })();
