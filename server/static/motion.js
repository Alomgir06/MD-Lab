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

  /* 1. Floating protein in page heroes (canvas[data-mol]) */
  function molecule(cv) {
    var x = cv.getContext("2d"); if (!x) return;
    var W = 0, H = 0, dpr = Math.min(window.devicePixelRatio || 1, 2), visible = true, running = false, t = Math.random() * 10;
    function size() { var r = cv.getBoundingClientRect(); W = r.width; H = r.height; cv.width = W * dpr; cv.height = H * dpr; x.setTransform(dpr, 0, 0, dpr, 0, 0); }
    size(); window.addEventListener("resize", function () { size(); if (!running) draw(); });
    var N = 72, beads = [], cols = ["#2563EB", "#06B6D4", "#1E40AF", "#0EA5E9"];
    for (var i = 0; i < N; i++) {
      var tt = i / N, seg = Math.floor(tt * 3), u = (tt * 3) % 1, a = u * 3 * Math.PI * 2, r = 40;
      var ox = [-95, 80, -20][seg], oy = [-60, -10, 75][seg];
      beads.push({ x: ox + Math.cos(a) * r, y: oy + (u - 0.5) * 130, z: Math.sin(a) * r + (seg === 1 ? 35 : -30), seg: seg });
    }
    var dots = []; for (var k = 0; k < 46; k++) dots.push({ x: Math.random(), y: Math.random(), v: 0.0002 + Math.random() * 0.0004, s: 0.8 + Math.random() * 1.8 });
    var mx = 0, my = 0;
    window.addEventListener("pointermove", function (e) { mx = e.clientX / innerWidth - 0.5; my = e.clientY / innerHeight - 0.5; }, { passive: true });
    function draw() {
      x.clearRect(0, 0, W, H);
      for (var d = 0; d < dots.length; d++) { var w = dots[d]; if (!reduce) { w.y -= w.v; if (w.y < 0) w.y = 1; }
        x.fillStyle = "rgba(16,36,58,.09)"; x.beginPath(); x.arc(w.x * W, w.y * H, w.s, 0, 7); x.fill(); }
      var wide = W > 920, cx = W * (wide ? 0.82 : 0.78), cy = H * 0.5, sc = Math.min(W, H) / (wide ? 430 : 560);
      var ay = t * 1.6 + mx * 0.7, ax = 0.35 + my * 0.35, pts = [];
      x.globalAlpha = wide ? 0.9 : 0.28;
      for (var b = 0; b < N; b++) { var q = beads[b], wob = Math.sin(t * 5 + b * 0.5) * 3;
        var X = q.x + wob, Y = q.y, Z = q.z, X1 = X * Math.cos(ay) + Z * Math.sin(ay), Z1 = -X * Math.sin(ay) + Z * Math.cos(ay);
        var Y1 = Y * Math.cos(ax) - Z1 * Math.sin(ax), Z2 = Y * Math.sin(ax) + Z1 * Math.cos(ax), p = 400 / (400 + Z2);
        pts.push({ X: cx + X1 * sc * p, Y: cy + Y1 * sc * p, Z: Z2, p: p, seg: q.seg }); }
      x.lineWidth = 2;
      for (var j = 1; j < pts.length; j++) { var A = pts[j - 1], B = pts[j]; x.strokeStyle = cols[A.seg] + "99"; x.beginPath(); x.moveTo(A.X, A.Y); x.lineTo(B.X, B.Y); x.stroke(); }
      pts.slice().sort(function (a, c) { return c.Z - a.Z; }).forEach(function (q) {
        var rr = 4 * q.p * sc, g = x.createRadialGradient(q.X - rr / 3, q.Y - rr / 3, rr / 5, q.X, q.Y, rr);
        g.addColorStop(0, "#fff"); g.addColorStop(0.35, cols[q.seg]); g.addColorStop(1, "rgba(16,36,58,.95)");
        x.fillStyle = g; x.beginPath(); x.arc(q.X, q.Y, rr, 0, 7); x.fill(); });
      x.globalAlpha = 1;
    }
    function loop() { if (!visible || document.hidden) { running = false; return; } t += 0.004; draw(); requestAnimationFrame(loop); }
    function start() { if (reduce) { draw(); return; } if (!running) { running = true; requestAnimationFrame(loop); } }
    onVisible(cv, function (v) { visible = v; if (v) start(); });
    document.addEventListener("visibilitychange", function () { if (!document.hidden && visible) start(); });
    draw(); start();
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
