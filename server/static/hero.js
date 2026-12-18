/* MD Lab homepage hero: real 3D protein-ligand structure (3Dmol.js), quiet particles,
   an illustrative progress card and an RMSD sparkline drawn from the real sample run. */
(function () {
  "use strict";
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var panel = document.querySelector(".hero-visual");
  if (!panel) return;
  var visible = true;
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(function (es) { visible = es[0].isIntersecting; }, { threshold: 0.02 }).observe(panel);
  }

  /* ---------- particles + faint molecular network ---------- */
  (function () {
    var cv = panel.querySelector(".hv-particles"); if (!cv) return;
    var x = cv.getContext("2d"), W = 0, H = 0, dpr = Math.min(window.devicePixelRatio || 1, 2);
    function size() { var r = cv.getBoundingClientRect(); W = r.width; H = r.height; cv.width = W * dpr; cv.height = H * dpr; x.setTransform(dpr, 0, 0, dpr, 0, 0); }
    size(); window.addEventListener("resize", size);
    var dots = [], i;
    for (i = 0; i < 70; i++) dots.push({ x: Math.random(), y: Math.random(), r: 0.6 + Math.random() * 1.8, v: 0.00008 + Math.random() * 0.00025, a: 0.25 + Math.random() * 0.5 });
    function hexNet(cx, cy, s, alpha) {
      x.strokeStyle = "rgba(125,211,252," + alpha + ")"; x.fillStyle = "rgba(125,211,252," + (alpha * 1.6) + ")"; x.lineWidth = 1;
      var pts = [];
      for (var k = 0; k < 6; k++) { var a = Math.PI / 3 * k + Math.PI / 6; pts.push([cx + Math.cos(a) * s, cy + Math.sin(a) * s]); }
      pts.push([pts[0][0] + s * 1.1, pts[0][1] - s * 0.6]); pts.push([pts[3][0] - s * 1.1, pts[3][1] + s * 0.6]);
      x.beginPath(); for (k = 0; k < 6; k++) { x.moveTo(pts[k][0], pts[k][1]); x.lineTo(pts[(k + 1) % 6][0], pts[(k + 1) % 6][1]); }
      x.moveTo(pts[0][0], pts[0][1]); x.lineTo(pts[6][0], pts[6][1]); x.moveTo(pts[3][0], pts[3][1]); x.lineTo(pts[7][0], pts[7][1]); x.stroke();
      pts.forEach(function (p) { x.beginPath(); x.arc(p[0], p[1], 2.2, 0, 7); x.fill(); });
    }
    var t = 0;
    function draw() {
      x.clearRect(0, 0, W, H);
      hexNet(W * 0.86 + Math.sin(t * 0.6) * 6, H * 0.52 + Math.cos(t * 0.5) * 5, 18, 0.10);
      hexNet(W * 0.2 + Math.cos(t * 0.5) * 6, H * 0.84 + Math.sin(t * 0.4) * 5, 16, 0.08);
      hexNet(W * 0.55 + Math.sin(t * 0.4) * 5, H * 0.1 + Math.cos(t * 0.6) * 4, 14, 0.07);
      dots.forEach(function (d) {
        d.y -= reduce ? 0 : d.v; if (d.y < -0.02) d.y = 1.02;
        x.fillStyle = "rgba(103,232,249," + d.a * (0.6 + 0.4 * Math.sin(t * 2 + d.x * 9)) + ")";
        x.beginPath(); x.arc(d.x * W, d.y * H, d.r, 0, 7); x.fill();
      });
    }
    function loop() { if (visible && !document.hidden) { t += 0.01; draw(); } requestAnimationFrame(loop); }
    draw(); if (!reduce) requestAnimationFrame(loop);
  })();

  /* ---------- 3D structure ---------- */
  var cap = document.getElementById("hv-cap-t");
  function setCap(s) { if (cap) cap.textContent = s; }
  var COMPLEX = { id: "1M17", label: "PDB 1M17 · EGFR kinase with erlotinib (RCSB PDB)" };
  var FALLBACK = { url: "/media/samples/final_solute.pdb", label: "Villin headpiece · final frame of the sample run" };


  /* Turn the model so the ligand pocket faces the viewer (rotates the coordinates about the protein centre). */
  function facePocket(m, lig) {
    var P = m.selectedAtoms({ hetflag: false }), L = m.selectedAtoms(lig);
    if (!P.length || !L.length) return;
    function centre(a) { var c = [0, 0, 0]; a.forEach(function (q) { c[0] += q.x; c[1] += q.y; c[2] += q.z; }); return c.map(function (v) { return v / a.length; }); }
    var pc = centre(P), lc = centre(L), v = [lc[0] - pc[0], lc[1] - pc[1], lc[2] - pc[2]];
    var n = Math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]); if (!n) return;
    // aim slightly up and to the left of the viewer so the pocket reads as a cavity
    var t = [-0.28, 0.22, 0.93], tn = Math.sqrt(t[0] * t[0] + t[1] * t[1] + t[2] * t[2]);
    var a = v.map(function (x) { return x / n; }), b = t.map(function (x) { return x / tn; });
    var k = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    var s2 = Math.sqrt(k[0] * k[0] + k[1] * k[1] + k[2] * k[2]), c = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    if (s2 < 1e-6) return; k = k.map(function (x) { return x / s2; });
    var ang = Math.atan2(s2, c), cs = Math.cos(ang), sn = Math.sin(ang), C = 1 - cs;
    var R = [[cs + k[0] * k[0] * C, k[0] * k[1] * C - k[2] * sn, k[0] * k[2] * C + k[1] * sn],
             [k[1] * k[0] * C + k[2] * sn, cs + k[1] * k[1] * C, k[1] * k[2] * C - k[0] * sn],
             [k[2] * k[0] * C - k[1] * sn, k[2] * k[1] * C + k[0] * sn, cs + k[2] * k[2] * C]];
    m.selectedAtoms({}).forEach(function (q) {
      var x = q.x - pc[0], y = q.y - pc[1], z = q.z - pc[2];
      q.x = R[0][0] * x + R[0][1] * y + R[0][2] * z; q.y = R[1][0] * x + R[1][1] * y + R[1][2] * z; q.z = R[2][0] * x + R[2][1] * y + R[2][2] * z;
    });
  }

  var rocker = null;
  function show(viewer, pdb, info, hasLigand) {
    viewer.clear();
    var m = viewer.addModel(pdb, "pdb");
    var lig = { hetflag: true, not: { resn: ["HOH", "WAT", "NA", "CL", "K", "SO4", "GOL", "EDO"] } };
    if (hasLigand) {
      facePocket(m, lig);
      var resis = {}; m.selectedAtoms({ hetflag: false }).forEach(function (a) { resis[a.resi] = 1; });
      var lo = Infinity, hi = -Infinity; Object.keys(resis).forEach(function (r) { r = +r; if (r < lo) lo = r; if (r > hi) hi = r; });
      var span = Math.max(1, hi - lo);
      var stops = [[23, 52, 140], [37, 99, 235], [56, 189, 248], [37, 99, 235]];
      var grad = function (atom) {
        var n = (atom.resi - lo) / span * (stops.length - 1), i = Math.min(stops.length - 2, Math.floor(n)), f = n - i;
        var c = stops[i].map(function (v, k) { return Math.round(v + (stops[i + 1][k] - v) * f); });
        return (c[0] << 16) | (c[1] << 8) | c[2];
      };
      viewer.setStyle({ hetflag: false }, { sphere: { colorfunc: grad, scale: 1.0 } });
      viewer.setStyle({ hetflag: false, within: { distance: 8, sel: lig } }, { sphere: { colorfunc: grad, scale: 0.3 } });
      viewer.setStyle(lig, { stick: { radius: 0.4, color: 0x67E8F9 },
        sphere: { scale: 0.62, colorscheme: { prop: "elem", map: { C: 0xF59E0B, N: 0x93C5FD, O: 0xF97316, S: 0xFDE047, F: 0x86EFAC, Cl: 0x86EFAC } } } });
      viewer.setStyle({ resn: ["HOH", "WAT"] }, {});
      viewer.zoomTo();
      viewer.zoom(1.42);
    } else {
      viewer.setStyle({}, { cartoon: { color: "spectrum", thickness: 0.6 }, stick: { radius: 0.12, colorscheme: "default" } });
      viewer.setStyle({ resn: ["HOH", "WAT", "NA", "CL"] }, {});
      viewer.zoomTo();
    }
    viewer.render();
    setCap(info.label);
    panel.classList.add("ready");
    if (reduce) return;
    // gentle rocking keeps the pocket and ligand in view, instead of a full turn
    var last = 0, t0 = null;
    if (rocker) cancelAnimationFrame(rocker);
    (function rock(ts) {
      if (t0 === null) t0 = ts;
      if (visible && !document.hidden) { var a = 24 * Math.sin((ts - t0) / 3200); viewer.rotate(a - last, "y"); last = a; }
      rocker = requestAnimationFrame(rock);
    })(performance.now());
  }

  /* Lightweight renderer for browsers without WebGL: the same real coordinates,
     drawn as depth-sorted shaded spheres on a 2D canvas. */
  function sprite(rgb, size) {
    var c = document.createElement("canvas"); c.width = c.height = size;
    var g = c.getContext("2d"), r = size / 2, gr = g.createRadialGradient(r * 0.7, r * 0.65, r * 0.08, r, r, r);
    var lite = rgb.map(function (v) { return Math.min(255, Math.round(v + (255 - v) * 0.55)); });
    var dark = rgb.map(function (v) { return Math.round(v * 0.35); });
    gr.addColorStop(0, "rgb(" + lite + ")"); gr.addColorStop(0.55, "rgb(" + rgb + ")"); gr.addColorStop(1, "rgb(" + dark + ")");
    g.fillStyle = gr; g.beginPath(); g.arc(r, r, r - 0.5, 0, 7); g.fill(); return c;
  }
  function start2D(el, pdb, info, hasLigand) {
    var skip = { HOH: 1, WAT: 1, NA: 1, CL: 1, K: 1, SO4: 1, GOL: 1, EDO: 1 };
    var atoms = [], lig = [];
    pdb.split(/\r?\n/).forEach(function (l) {
      var rec = l.slice(0, 6).trim(); if (rec !== "ATOM" && rec !== "HETATM") return;
      var el2 = (l.slice(76, 78).trim() || l.slice(12, 14).trim()).toUpperCase(); if (el2 === "H") return;
      var resn = l.slice(17, 20).trim(); if (skip[resn]) return;
      var a = { x: +l.slice(30, 38), y: +l.slice(38, 46), z: +l.slice(46, 54), resi: +l.slice(22, 26), het: rec === "HETATM", el: el2 };
      if (!isFinite(a.x)) return; (a.het ? lig : atoms).push(a);
    });
    if (!hasLigand) lig = [];
    var all = atoms.concat(lig); if (!all.length) throw 0;
    var cx = 0, cy = 0, cz = 0; all.forEach(function (a) { cx += a.x; cy += a.y; cz += a.z; });
    cx /= all.length; cy /= all.length; cz /= all.length;
    var rmax = 0; all.forEach(function (a) { a.x -= cx; a.y -= cy; a.z -= cz; rmax = Math.max(rmax, Math.sqrt(a.x * a.x + a.y * a.y + a.z * a.z)); });
    var lo = Infinity, hi = -Infinity; atoms.forEach(function (a) { lo = Math.min(lo, a.resi); hi = Math.max(hi, a.resi); });
    var span = Math.max(1, hi - lo), N = 14, SZ = 48, sprites = [];
    for (var k = 0; k < N; k++) { var n = k / (N - 1); sprites.push(sprite([30, 64, 175].map(function (v, j) { return Math.round(v + ([34, 211, 238][j] - v) * n); }), SZ)); }
    var ligC = sprite([249, 115, 22], SZ), ligN = sprite([96, 165, 250], SZ), ligO = sprite([239, 68, 68], SZ);
    var near = {};
    lig.forEach(function (b) { atoms.forEach(function (a, i) { var dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z; if (dx * dx + dy * dy + dz * dz < 20.25) near[i] = 1; }); });
    var items = atoms.map(function (a, i) { return { a: a, s: sprites[Math.round((a.resi - lo) / span * (N - 1))], r: near[i] ? 0.8 : 1.62 }; })
      .concat(lig.map(function (a) { return { a: a, s: a.el === "N" ? ligN : a.el === "O" ? ligO : ligC, r: 0.62 }; }));
    el.innerHTML = ""; var cv = document.createElement("canvas"); cv.style.cssText = "width:100%;height:100%;display:block"; el.appendChild(cv);
    var g = cv.getContext("2d"), W = 0, H = 0, dpr = Math.min(window.devicePixelRatio || 1, 2);
    function size() { var r = el.getBoundingClientRect(); W = r.width; H = r.height; cv.width = W * dpr; cv.height = H * dpr; g.setTransform(dpr, 0, 0, dpr, 0, 0); }
    size(); window.addEventListener("resize", size);
    var ang = 0.6, tilt = -0.35;
    function draw() {
      g.clearRect(0, 0, W, H);
      var sc = Math.min(W, H) * 0.45 / rmax, ca = Math.cos(ang), sa = Math.sin(ang), ct = Math.cos(tilt), st = Math.sin(tilt);
      items.forEach(function (it) {
        var a = it.a, x = a.x * ca + a.z * sa, z = -a.x * sa + a.z * ca, y = a.y * ct - z * st; z = a.y * st + z * ct;
        it.px = W / 2 + x * sc; it.py = H / 2 - y * sc; it.pz = z;
      });
      items.sort(function (p, q) { return p.pz - q.pz; });
      items.forEach(function (it) {
        var f = 1 + it.pz / (rmax * 6), d = it.r * sc * 2 * f;
        g.globalAlpha = 0.55 + 0.45 * Math.max(0, Math.min(1, (it.pz / rmax + 1) / 2));
        g.drawImage(it.s, it.px - d / 2, it.py - d / 2, d, d);
      });
      g.globalAlpha = 1;
    }
    draw(); setCap(info.label); panel.classList.add("ready");
    if (reduce) return;
    var last = 0;
    (function loop(ts) {
      if (visible && !document.hidden && ts - last > 33) { ang += 0.006; draw(); last = ts; }
      requestAnimationFrame(loop);
    })(0);
  }
  function hasWebGL() {
    try { var c = document.createElement("canvas"); return !!(window.WebGLRenderingContext && (c.getContext("webgl") || c.getContext("experimental-webgl"))); }
    catch (e) { return false; }
  }
  function load2D(el) {
    function fb() {
      fetch(FALLBACK.url).then(function (r) { if (!r.ok) throw 0; return r.text(); })
        .then(function (t) { start2D(el, t, FALLBACK, false); })
        .catch(function () { setCap("3D structure unavailable"); panel.classList.add("ready"); });
    }
    fetch("https://files.rcsb.org/download/" + COMPLEX.id + ".pdb")
      .then(function (r) { if (!r.ok) throw 0; return r.text(); })
      .then(function (t) { start2D(el, t, COMPLEX, true); })
      .catch(fb);
  }

  function start3D() {
    var el = document.getElementById("hero3d");
    if (!el) return;
    if (!window.$3Dmol || !hasWebGL()) { load2D(el); return; }
    var viewer;
    try { viewer = $3Dmol.createViewer(el, { backgroundAlpha: 0, antialias: true, disableFog: false }); }
    catch (e) { load2D(el); return; }
    viewer.setBackgroundColor(0x000000, 0);
    function fallback() {
      fetch(FALLBACK.url).then(function (r) { if (!r.ok) throw 0; return r.text(); })
        .then(function (t) { show(viewer, t, FALLBACK, false); })
        .catch(function () { setCap("3D structure unavailable"); panel.classList.add("ready"); });
    }
    fetch("https://files.rcsb.org/download/" + COMPLEX.id + ".pdb")
      .then(function (r) { if (!r.ok) throw 0; return r.text(); })
      .then(function (t) { show(viewer, t, COMPLEX, true); })
      .catch(fallback);
    window.addEventListener("resize", function () { viewer.resize(); viewer.render(); });
  }
  if (window.$3Dmol) start3D();
  else { var tries = 0, w = setInterval(function () { if (window.$3Dmol || ++tries > 40) { clearInterval(w); start3D(); } }, 150); }

  /* ---------- illustrative progress card ---------- */
  (function () {
    var bar = document.getElementById("fc-bar"), pct = document.getElementById("fc-pct"),
        ns = document.getElementById("fc-ns"), stage = document.getElementById("fc-stage");
    if (!bar) return;
    var total = parseFloat(ns.dataset.total || "25");
    var stages = [[0, "Minimization"], [4, "Equilibration · NVT"], [10, "Equilibration · NPT"], [18, "Production · NPT"], [96, "Analysis"]];
    var p = reduce ? 78 : 0;
    function paint() {
      bar.style.width = p + "%"; pct.textContent = Math.round(p) + "%";
      var prod = Math.max(0, Math.min(1, (p - 18) / 78));
      ns.textContent = (Math.round(prod * total * 10) / 10) + " / " + total + " ns";
      var s = stages[0][1]; stages.forEach(function (st) { if (p >= st[0]) s = st[1]; }); stage.textContent = s;
    }
    paint(); if (reduce) return;
    setInterval(function () { if (!visible || document.hidden) return; p += 0.6; if (p > 100) p = 0; paint(); }, 120);
  })();

  /* ---------- RMSD sparkline from the real sample data ---------- */
  (function () {
    var svg = document.getElementById("rmsd-spark"); if (!svg) return;
    fetch("/media/samples/rmsd.csv").then(function (r) { if (!r.ok) throw 0; return r.text(); }).then(function (txt) {
      var rows = txt.trim().split(/\r?\n/).slice(1).map(function (l) { var a = l.split(","); return [parseFloat(a[0]), parseFloat(a[1])]; })
        .filter(function (r) { return isFinite(r[0]) && isFinite(r[1]); });
      if (rows.length < 3) throw 0;
      var L = 30, R = 252, T = 8, B = 96;
      var x0 = 0, x1 = rows[rows.length - 1][0], ymax = Math.ceil(Math.max.apply(null, rows.map(function (r) { return r[1]; })) * 2) / 2 || 1;
      function X(v) { return L + (v - x0) / (x1 - x0) * (R - L); } function Y(v) { return B - v / ymax * (B - T); }
      var d = rows.map(function (r, k) { return (k ? "L" : "M") + X(r[0]).toFixed(1) + " " + Y(r[1]).toFixed(1); }).join(" ");
      var ns = "http://www.w3.org/2000/svg", g = "";
      [0, ymax / 2, ymax].forEach(function (v) {
        g += '<line x1="' + L + '" x2="' + R + '" y1="' + Y(v) + '" y2="' + Y(v) + '" class="sp-grid"/>' +
             '<text x="' + (L - 6) + '" y="' + (Y(v) + 3.5) + '" class="sp-t" text-anchor="end">' + v.toFixed(1) + '</text>';
      });
      [0, x1 / 2, x1].forEach(function (v) {
        g += '<text x="' + X(v) + '" y="' + (B + 15) + '" class="sp-t" text-anchor="middle">' + (Math.round(v * 100) / 100) + (v === x1 ? " ns" : "") + '</text>';
      });
      g += '<defs><linearGradient id="spg" x1="0" x2="1"><stop offset="0" stop-color="#3B82F6"/><stop offset="1" stop-color="#22D3EE"/></linearGradient>' +
           '<linearGradient id="spf" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#22D3EE" stop-opacity=".28"/><stop offset="1" stop-color="#22D3EE" stop-opacity="0"/></linearGradient></defs>' +
           '<path d="' + d + ' L' + R + ' ' + B + ' L' + L + ' ' + B + 'Z" fill="url(#spf)"/>' +
           '<path d="' + d + '" class="sp-line" fill="none" stroke="url(#spg)" stroke-width="2" stroke-linejoin="round"/>';
      svg.innerHTML = g; svg.setAttribute("xmlns", ns);
      var line = svg.querySelector(".sp-line");
      if (line && line.getTotalLength && !reduce) {
        var len = line.getTotalLength(); line.style.strokeDasharray = len; line.style.strokeDashoffset = len;
        requestAnimationFrame(function () { line.style.transition = "stroke-dashoffset 2.4s ease"; line.style.strokeDashoffset = 0; });
      }
    }).catch(function () { var c = document.getElementById("fc-graph"); if (c) c.style.display = "none"; });
  })();
})();
