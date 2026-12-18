/* MD Lab homepage sections: analysis tabs, card spotlight, live stage strip and the call-to-action network.
   Everything pauses off screen and respects "reduce motion". */
(function () {
  "use strict";
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function onVisible(el, cb) {
    if (!("IntersectionObserver" in window)) { cb(true); return; }
    new IntersectionObserver(function (es) { es.forEach(function (e) { cb(e.isIntersecting); }); }, { threshold: 0.15 }).observe(el);
  }

  /* 1. Analysis tabs (keyboard friendly, slow auto-advance until the visitor picks one) */
  Array.prototype.forEach.call(document.querySelectorAll("[data-viz]"), function (box) {
    var tabs = [].slice.call(box.querySelectorAll('[role="tab"]')), panes = [].slice.call(box.querySelectorAll('[role="tabpanel"]'));
    var cur = 0, timer = null, touched = false, seen = false;
    function pick(i, focus) {
      cur = (i + tabs.length) % tabs.length;
      tabs.forEach(function (t, k) { var on = k === cur; t.classList.toggle("on", on); t.setAttribute("aria-selected", on ? "true" : "false"); t.tabIndex = on ? 0 : -1; });
      panes.forEach(function (p, k) { var on = k === cur; p.hidden = !on; p.classList.toggle("on", on); });
      if (focus) tabs[cur].focus();
      var strip = box.querySelector(".viz-tabs"), t = tabs[cur];
      if (strip && strip.scrollWidth > strip.clientWidth) strip.scrollTo({ left: t.offsetLeft - strip.clientWidth / 2 + t.offsetWidth / 2, behavior: reduce ? "auto" : "smooth" });
    }
    function stop() { touched = true; clearInterval(timer); timer = null; }
    tabs.forEach(function (t, k) {
      t.addEventListener("click", function () { stop(); pick(k); });
      t.addEventListener("keydown", function (e) {
        if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); stop(); pick(cur + 1, true); }
        else if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); stop(); pick(cur - 1, true); }
        else if (e.key === "Home") { e.preventDefault(); stop(); pick(0, true); }
        else if (e.key === "End") { e.preventDefault(); stop(); pick(tabs.length - 1, true); }
      });
    });
    box.addEventListener("pointerenter", function () { clearInterval(timer); timer = null; });
    box.addEventListener("pointerleave", function () { if (!touched && seen && !reduce && !timer) timer = setInterval(function () { pick(cur + 1); }, 4200); });
    if (reduce) return;
    onVisible(box, function (v) {
      seen = v;
      if (v && !touched && !timer) timer = setInterval(function () { pick(cur + 1); }, 4200);
      else if (!v) { clearInterval(timer); timer = null; }
    });
  });

  /* 2. Spotlight that follows the pointer on cards */
  if (window.matchMedia("(hover: hover)").matches) {
    document.addEventListener("pointermove", function (e) {
      var c = e.target.closest && e.target.closest(".spot"); if (!c) return;
      var r = c.getBoundingClientRect();
      c.style.setProperty("--mx", (e.clientX - r.left) + "px"); c.style.setProperty("--my", (e.clientY - r.top) + "px");
    }, { passive: true });
  }

  /* 3. Live stage strip in the "Real-Time Progress" card (an illustration of the job page) */
  Array.prototype.forEach.call(document.querySelectorAll("[data-cycle]"), function (el) {
    var list = el.getAttribute("data-cycle").split("|"), i = 0, bar = el.parentNode.querySelector(".ls-bar i"), timer = null;
    function tick() { i = (i + 1) % list.length; el.textContent = list[i]; if (bar) bar.style.width = Math.round((i + 1) / list.length * 100) + "%"; }
    el.textContent = list[0]; if (bar) bar.style.width = Math.round(100 / list.length) + "%";
    if (reduce) return;
    onVisible(el, function (v) { if (v && !timer) timer = setInterval(tick, 1600); else if (!v) { clearInterval(timer); timer = null; } });
  });

  /* 4. Molecular network behind the final call to action */
  Array.prototype.forEach.call(document.querySelectorAll(".cta-net"), function (cv) {
    var g = cv.getContext("2d"); if (!g) return;
    var W = 0, H = 0, dpr = Math.min(window.devicePixelRatio || 1, 2), pts = [], visible = false, raf = null;
    function size() {
      var r = cv.getBoundingClientRect(); W = r.width; H = r.height; cv.width = W * dpr; cv.height = H * dpr; g.setTransform(dpr, 0, 0, dpr, 0, 0);
      var n = Math.round(Math.min(70, W * H / 9000)); pts = [];
      for (var k = 0; k < n; k++) pts.push({ x: Math.random() * W, y: Math.random() * H, vx: (Math.random() - 0.5) * 0.25, vy: (Math.random() - 0.5) * 0.25, r: 1.4 + Math.random() * 2.2 });
    }
    function draw() {
      g.clearRect(0, 0, W, H);
      for (var a = 0; a < pts.length; a++) {
        var p = pts[a];
        if (!reduce) { p.x += p.vx; p.y += p.vy; if (p.x < 0 || p.x > W) p.vx *= -1; if (p.y < 0 || p.y > H) p.vy *= -1; }
        for (var b = a + 1; b < pts.length; b++) {
          var q = pts[b], dx = p.x - q.x, dy = p.y - q.y, d = dx * dx + dy * dy;
          if (d < 11000) { g.strokeStyle = "rgba(186,230,253," + (0.28 * (1 - d / 11000)).toFixed(3) + ")"; g.lineWidth = 1; g.beginPath(); g.moveTo(p.x, p.y); g.lineTo(q.x, q.y); g.stroke(); }
        }
      }
      pts.forEach(function (p) { g.fillStyle = "rgba(224,242,254,.75)"; g.beginPath(); g.arc(p.x, p.y, p.r, 0, 7); g.fill(); });
    }
    function loop() { if (!visible || document.hidden) { raf = null; return; } draw(); raf = requestAnimationFrame(loop); }
    size(); draw();
    window.addEventListener("resize", function () { size(); draw(); });
    onVisible(cv, function (v) { visible = v; if (v && !reduce && !raf) raf = requestAnimationFrame(loop); });
    document.addEventListener("visibilitychange", function () { if (!document.hidden && visible && !reduce && !raf) raf = requestAnimationFrame(loop); });
  });
})();
