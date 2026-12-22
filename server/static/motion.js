/* MD Lab shared motion: molecule canvases, workflow animation, guide table of contents, scroll progress.
   Everything pauses off screen and respects "reduce motion". */
(function () {
  "use strict";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var hasIO = "IntersectionObserver" in window;

  function onVisible(el, cb) { // cb(true|false) when the element enters or leaves the screen
    if (!hasIO) { cb(true); return; }
    new IntersectionObserver(function (es) { es.forEach(function (e) { cb(e.isIntersecting); }); }, { threshold: 0.05 }).observe(el);
  }

  /* 1. Rotating protein ribbon in page heroes (canvas[data-mol]).
     Real data: villin headpiece (PDB 1VII), backbone CA and O atoms from ten frames of MD Lab's own
     sample OpenMM run, aligned and stored in /static/villin-ribbon.json. The ribbon is built here
     (Catmull-Rom spline, carbonyl-guided width), drawn with plain canvas 2D, and gently morphs
     between the MD frames while it turns. No 3D library. */
  function molecule(cv) {
    var x = cv.getContext("2d"); if (!x) return;
    var src = cv.getAttribute("data-src"); if (!src || !window.fetch) return;
    var hero = cv.parentNode, wrap = hero.querySelector(".wrap");
    var W = 0, H = 0, dpr = Math.min(window.devicePixelRatio || 1, 2), visible = true, running = false;
    var data = null, nres = 0, frames = [], ss = "", R0 = 15, place = null, t0 = 0, last = 0, t = 4;
    var mx = 0, my = 0, S = 8;
    function size() {
      var r = cv.getBoundingClientRect(); W = r.width; H = r.height; cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
      x.setTransform(dpr, 0, 0, dpr, 0, 0); place = layout();
    }
    function textRight() { // right edge of the visible heading and text, in canvas px
      var hr = cv.getBoundingClientRect(), right = 0;
      if (!wrap) return W * 0.55;
      Array.prototype.forEach.call(wrap.children, function (el) {
        var rg = document.createRange(); rg.selectNodeContents(el);
        var b = rg.getBoundingClientRect(); if (b.width) right = Math.max(right, b.right - hr.left);
      });
      return right || W * 0.55;
    }
    function layout() {
      var tr = textRight(), free = W - tr - 32, r = Math.min(free / 2, H * 0.40, 230), lay;
      if (r >= 115) { // keep it inside the page's content width on very wide screens
        var hw = document.querySelector("header .wrap"), edge = hw ? hw.getBoundingClientRect().right - cv.getBoundingClientRect().left : W;
        lay = { cx: Math.min(tr + 32 + free / 2, edge - r * 0.7), cy: H * 0.52, r: r, a: "" };
      }
      else { // narrow screens: a smaller, fainter protein in the top right corner, next to the label
        var eb = wrap && wrap.querySelector(".eyebrow"), top = eb ? eb.getBoundingClientRect().top - cv.getBoundingClientRect().top : H * 0.2;
        r = Math.max(56, Math.min(W * 0.19, 105));
        lay = { cx: W - r * 0.8, cy: top + r * 0.55, r: r, a: "0.4" };
      }
      cv.style.opacity = lay.a;
      return lay;
    }
    function load(d) {
      data = d; ss = d.ss; nres = ss.length;
      frames = d.f.map(function (f) { return f.map(function (v) { return v / 10; }); });
      var m = 0; for (var i = 0; i < nres; i++) { var a = frames[0]; m = Math.max(m, Math.hypot(a[i * 3], a[i * 3 + 1], a[i * 3 + 2])); }
      R0 = m + 2; size(); draw(); start();
    }
    fetch(src).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) { if (d && d.f) load(d); }).catch(function () {});
    window.addEventListener("resize", function () { if (!data) return; size(); draw(); });
    window.addEventListener("pointermove", function (e) { mx = e.clientX / innerWidth - 0.5; my = e.clientY / innerHeight - 0.5; }, { passive: true });

    function sub(a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; }
    function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
    function cross(a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; }
    function norm(a) { var l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; }
    function sm(u) { return u * u * (3 - 2 * u); }
    var HALF = { H: 1.55, E: 1.75, C: 0.34 };

    // backbone at time t: morph between MD frames (ping-pong so the loop never jumps)
    function backbone(time) {
      var n = frames.length, per = 2.6, k = (time / per) % (2 * (n - 1)), i = Math.floor(k), u = sm(k - i);
      var ia = i < n - 1 ? i : 2 * (n - 1) - i, ib = i < n - 1 ? i + 1 : 2 * (n - 1) - i - 1;
      if (reduce) { ia = ib = 0; }
      var A = frames[ia], B = frames[ib], ca = [], o = [];
      for (var r = 0; r < nres; r++) {
        var p = r * 3, q = (nres + r) * 3;
        ca.push([A[p] + (B[p] - A[p]) * u, A[p + 1] + (B[p + 1] - A[p + 1]) * u, A[p + 2] + (B[p + 2] - A[p + 2]) * u]);
        o.push([A[q] + (B[q] - A[q]) * u, A[q + 1] + (B[q + 1] - A[q + 1]) * u, A[q + 2] + (B[q + 2] - A[q + 2]) * u]);
      }
      return { ca: ca, o: o };
    }
    // ribbon samples: position, side (width direction), half-width, chain fraction
    function ribbon(bb) {
      var ca = bb.ca, guide = [], prev = null, out = [];
      for (var r = 0; r < nres; r++) {
        var tg = norm(sub(ca[Math.min(r + 1, nres - 1)], ca[Math.max(r - 1, 0)])), g = sub(bb.o[r], ca[r]), d = dot(g, tg);
        g = norm([g[0] - tg[0] * d, g[1] - tg[1] * d, g[2] - tg[2] * d]);
        if (prev && dot(g, prev) < 0) g = [-g[0], -g[1], -g[2]];
        guide.push(g); prev = g;
      }
      for (r = 0; r < nres - 1; r++) {
        var p0 = ca[Math.max(r - 1, 0)], p1 = ca[r], p2 = ca[r + 1], p3 = ca[Math.min(r + 2, nres - 1)];
        var w1 = HALF[ss[r]], w2 = HALF[ss[r + 1]];
        for (var s = 0; s < S || (r === nres - 2 && s === S); s++) {
          var u = s / S, u2 = u * u, u3 = u2 * u, P = [];
          for (var c = 0; c < 3; c++) P.push(0.5 * (2 * p1[c] + (-p0[c] + p2[c]) * u + (2 * p0[c] - 5 * p1[c] + 4 * p2[c] - p3[c]) * u2 + (-p0[c] + 3 * p1[c] - 3 * p2[c] + p3[c]) * u3));
          var gs = norm([guide[r][0] + (guide[r + 1][0] - guide[r][0]) * u, guide[r][1] + (guide[r + 1][1] - guide[r][1]) * u, guide[r][2] + (guide[r + 1][2] - guide[r][2]) * u]);
          out.push({ p: P, g: gs, w: w1 + (w2 - w1) * sm(u), f: (r + u) / (nres - 1) });
        }
      }
      return out;
    }
    function mix(c1, c2, u) { return [c1[0] + (c2[0] - c1[0]) * u, c1[1] + (c2[1] - c1[1]) * u, c1[2] + (c2[2] - c1[2]) * u]; }
    var PAL = { light: [[37, 99, 235], [14, 165, 233], [6, 182, 212]], dark: [[96, 165, 250], [56, 189, 248], [34, 211, 238]] };
    function colour(pal, f) { return f < 0.5 ? mix(pal[0], pal[1], f * 2) : mix(pal[1], pal[2], f * 2 - 1); }

    function draw() {
      x.clearRect(0, 0, W, H); if (!data || !place) return;
      var dark = document.documentElement.getAttribute("data-theme") === "dark", pal = dark ? PAL.dark : PAL.light;
      var cx = place.cx, cy = place.cy, sc = place.r / R0;
      // soft glow behind the protein
      var gl = x.createRadialGradient(cx, cy, 0, cx, cy, place.r * 1.25);
      gl.addColorStop(0, dark ? "rgba(34,211,238,.16)" : "rgba(14,165,233,.13)"); gl.addColorStop(1, "rgba(14,165,233,0)");
      x.fillStyle = gl; x.fillRect(cx - place.r * 1.3, cy - place.r * 1.3, place.r * 2.6, place.r * 2.6);
      var ay = t * 0.24 + mx * 0.35, ax = 0.28 + Math.sin(t * 0.17) * 0.12 + my * 0.25;
      var cy_ = Math.cos(ay), sy = Math.sin(ay), cxr = Math.cos(ax), sxr = Math.sin(ax);
      function rot(v) { var X = v[0] * cy_ + v[2] * sy, Z = -v[0] * sy + v[2] * cy_; return [X, v[1] * cxr - Z * sxr, v[1] * sxr + Z * cxr]; }
      var pts = ribbon(backbone(t)), P = [], zmin = 1e9, zmax = -1e9, i;
      for (i = 0; i < pts.length; i++) {
        var q = pts[i], p = rot(q.p), g = rot(q.g);
        if (q.w < 1) { // coil: turn the thin strip to face the viewer so it reads as a tube
          var nxt = pts[Math.min(i + 1, pts.length - 1)].p, prv = pts[Math.max(i - 1, 0)].p, tg = rot(sub(nxt, prv));
          var bill = norm([-tg[1], tg[0], 0]), k = (q.w - HALF.C) / (1 - HALF.C);
          g = norm([g[0] * k + bill[0] * (1 - k), g[1] * k + bill[1] * (1 - k), g[2] * k + bill[2] * (1 - k)]);
        }
        P.push({ p: p, g: g, w: q.w, f: q.f }); zmin = Math.min(zmin, p[2]); zmax = Math.max(zmax, p[2]);
      }
      var L = norm([-0.35, -0.55, 0.76]), quads = [], F = place.r * 4.5;
      for (i = 0; i < P.length - 1; i++) {
        var A = P[i], B = P[i + 1], corners = [], j;
        var ends = [[A, 1], [A, -1], [B, -1], [B, 1]];
        for (j = 0; j < 4; j++) {
          var e = ends[j][0], sgn = ends[j][1], v = [e.p[0] + e.g[0] * e.w * sgn, e.p[1] + e.g[1] * e.w * sgn, e.p[2] + e.g[2] * e.w * sgn];
          var per = F / (F - v[2] * sc);
          corners.push(cx + v[0] * sc * per, cy + v[1] * sc * per);
        }
        var tg2 = sub(B.p, A.p), nrm = norm(cross(tg2, A.g)), lam = Math.abs(dot(nrm, L));
        var flat = A.w < 1 ? 0.78 : 0.42 + 0.58 * lam, spec = A.w < 1 ? 0 : Math.pow(lam, 18) * 0.55;
        var zz = (A.p[2] + B.p[2]) / 2, depth = (zz - zmin) / ((zmax - zmin) || 1);
        quads.push({ c: corners, z: zz, f: (A.f + B.f) / 2, s: flat, h: spec, d: depth, rib: A.w > 0.9 && B.w > 0.9 });
      }
      quads.sort(function (a, b) { return a.z - b.z; });
      var fog = dark ? [14, 30, 50] : [236, 246, 252];
      x.lineJoin = "round";
      for (i = 0; i < quads.length; i++) {
        var Q = quads[i], base = colour(pal, Q.f), shade = dark ? 0.55 + 0.45 * Q.s : 0.5 + 0.5 * Q.s;
        var rgb = mix(mix(base.map(function (v) { return v * shade; }), [255, 255, 255], Q.h), fog, (1 - Q.d) * 0.38);
        var col = "rgb(" + (rgb[0] | 0) + "," + (rgb[1] | 0) + "," + (rgb[2] | 0) + ")";
        x.fillStyle = col; x.strokeStyle = col; x.lineWidth = 0.8;
        x.beginPath(); x.moveTo(Q.c[0], Q.c[1]); x.lineTo(Q.c[2], Q.c[3]); x.lineTo(Q.c[4], Q.c[5]); x.lineTo(Q.c[6], Q.c[7]); x.closePath();
        x.fill(); x.stroke();
        if (Q.rib) { // darker edges give the ribbon a crisp cartoon outline
          var e = rgb.map(function (v) { return v * 0.72 | 0; });
          x.strokeStyle = "rgb(" + e[0] + "," + e[1] + "," + e[2] + ")"; x.lineWidth = 1.1;
          x.beginPath(); x.moveTo(Q.c[0], Q.c[1]); x.lineTo(Q.c[6], Q.c[7]); x.moveTo(Q.c[2], Q.c[3]); x.lineTo(Q.c[4], Q.c[5]); x.stroke();
        }
      }
    }
    function loop(now) {
      if (!visible || document.hidden) { running = false; return; }
      if (now - last >= 32) { t += Math.min((now - last) / 1000, 0.1) || 0.032; last = now; draw(); } // about 30 frames a second
      requestAnimationFrame(loop);
    }
    function start() { if (!data) return; if (reduce) { draw(); return; } if (!running) { running = true; last = performance.now(); requestAnimationFrame(loop); } }
    onVisible(cv, function (v) { visible = v; if (v) start(); });
    document.addEventListener("visibilitychange", function () { if (!document.hidden && visible) start(); });
    new MutationObserver(function () { if (!running) draw(); }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }
  Array.prototype.forEach.call(document.querySelectorAll("canvas[data-mol]"), molecule);

  /* 2. Scroll progress bar */
  var prog = document.querySelector(".scroll-progress span");
  if (prog) {
    var tick = false;
    var upd = function () { var h = document.documentElement, max = h.scrollHeight - h.clientHeight;
      prog.style.transform = "scaleX(" + (max > 0 ? Math.min(h.scrollTop / max, 1) : 0) + ")"; tick = false; };
    window.addEventListener("scroll", function () { if (!tick) { tick = true; requestAnimationFrame(upd); } }, { passive: true });
    upd();
  }

  /* 3. Table of contents: highlight the section being read */
  var toc = document.querySelector(".toc");
  if (toc && hasIO) {
    var links = {}; Array.prototype.forEach.call(toc.querySelectorAll('a[href^="#"]'), function (a) { links[a.getAttribute("href").slice(1)] = a; });
    var current = null;
    var spy = new IntersectionObserver(function (es) {
      es.forEach(function (e) { if (!e.isIntersecting) return; var id = e.target.id;
        if (current) current.forEach(function (a) { a.classList.remove("on"); });
        current = [];
        var main = e.target.closest(".doc-sec"); if (main && links[main.id]) current.push(links[main.id]);
        if (links[id] && id !== (main && main.id)) current.push(links[id]);
        current.forEach(function (a) { a.classList.add("on"); }); });
    }, { rootMargin: "-20% 0px -70% 0px" });
    Object.keys(links).forEach(function (id) { var el = document.getElementById(id); if (el) spy.observe(el); });
  }

  /* 4. Workflow trees: tabs and a moving highlight that follows the stages */
  var flows = document.querySelectorAll("[data-flow]");
  Array.prototype.forEach.call(flows, function (flow) {
    var nodes = flow.querySelectorAll(".fnode"), i = -1, timer = null, visible = false;
    function step() { if (nodes[i]) nodes[i].classList.remove("live"); i = (i + 1) % nodes.length; nodes[i].classList.add("live"); }
    function play() { if (reduce || timer || flow.hidden || !visible) return; step(); timer = setInterval(step, 1300); }
    function stop() { clearInterval(timer); timer = null; }
    flow._play = play; flow._stop = stop;
    onVisible(flow, function (v) { visible = v; if (v) play(); else stop(); });
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-wf]"), function (btn) {
    btn.addEventListener("click", function () {
      Array.prototype.forEach.call(document.querySelectorAll("[data-wf]"), function (b) {
        var on = b === btn, f = document.getElementById(b.dataset.wf); b.classList.toggle("on", on); b.setAttribute("aria-selected", on ? "true" : "false");
        if (f) { f.hidden = !on; if (on && f._play) f._play(); else if (f._stop) f._stop(); } });
    });
  });
  if (location.hash === "#wf-gmx") { var g = document.querySelector('[data-wf="wf-gmx"]'); if (g) g.click(); }

  /* 5. Home page: the run moves through the stages */
  Array.prototype.forEach.call(document.querySelectorAll("[data-pipe]"), function (pipe) {
    var steps = pipe.querySelectorAll(".pl-step"), fill = pipe.querySelector(".pl-fill"), n = steps.length, k = 0, timer = null;
    function show() { for (var s = 0; s < n; s++) { steps[s].classList.toggle("done", s < k); steps[s].classList.toggle("now", s === k); }
      if (fill) fill.style.width = Math.min(k / (n - 1) * 100, 100) + "%"; }
    if (reduce) { k = n - 1; show(); return; }
    function step() { k = (k + 1) % (n + 1); show(); }
    onVisible(pipe, function (v) { if (v && !timer) { show(); timer = setInterval(step, 1100); } else if (!v) { clearInterval(timer); timer = null; } });
  });
})();
