/* MD Lab compare page: colours, names, groups (mean ± SD), smoothing and
   publication downloads (PNG at 300 dpi, SVG, CSV). Everything runs in the
   browser on the data /api/compare returns; nothing is sent back. */
(function () {
  "use strict";
  var dataEl = document.getElementById("cmp-data");
  var sel = document.getElementById("metric");
  if (!dataEl || !sel) return;
  var D = JSON.parse(dataEl.textContent);
  var KEY = "mdlab-compare-v1";
  var PAL = ["#2563EB", "#DC2626", "#059669", "#F59E0B", "#7C3AED", "#06B6D4", "#DB2777", "#475569"];
  var GPAL = ["#1D4ED8", "#B91C1C", "#047857", "#B45309", "#6D28D9", "#0E7490"];
  var GROUPS = ["A", "B", "C", "D", "E", "F"];
  var FONT = "Arial, Helvetica, sans-serif";
  var DEF = { w: 6.5, h: 3.6, fs: 10, lw: 1.25, leg: "below", grid: true, members: true, raw: true };

  var st;
  try { st = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { st = {}; }
  st.runs = st.runs || {}; st.groups = st.groups || {}; st.opt = st.opt || {}; st.win = st.win || {}; st.lim = st.lim || {};
  function save() { try { localStorage.setItem(KEY, JSON.stringify(st)); } catch (e) { /* private mode */ } }
  function opt(k) { return st.opt[k] === undefined ? DEF[k] : st.opt[k]; }
  /* smoothing is chosen per analysis: smoothing RMSD is common, smoothing RMSF would lower real peaks */
  st.smooth = st.smooth || {};
  function smoothOn(m) { return !!st.smooth[m]; }

  var runs = D.runs.slice();
  if (D.ref === "1" && !runs.some(function (r) { return r.id === "sample"; })) runs.push({ id: "sample", name: "Sample run (villin headpiece)" });
  function rs(r, k) {
    var s = st.runs[r.id] || {};
    if (k === "color") return s.color || (r.id === "sample" ? "#94A3B8" : PAL[runs.indexOf(r) % PAL.length]);
    if (k === "name") return s.name || r.name;
    return s[k] || "";
  }
  function setRun(id, k, v) { st.runs[id] = st.runs[id] || {}; st.runs[id][k] = v; save(); }
  function gs(g, k) {
    var s = st.groups[g] || {};
    if (k === "color") return s.color || GPAL[GROUPS.indexOf(g) % GPAL.length];
    if (k === "name") return s.name || ("Group " + g);
    return s[k];
  }

  function esc(t) { return String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
  function num(v) { return v === "" || v === null || v === undefined || isNaN(+v) ? null : +v; }

  /* ---------- maths ---------- */
  function sorted(s) {
    var idx = s.x.map(function (_, i) { return i; });
    var ok = true;
    for (var i = 1; i < s.x.length; i++) if (s.x[i] < s.x[i - 1]) { ok = false; break; }
    if (ok) return { x: s.x, y: s.y };
    idx.sort(function (a, b) { return s.x[a] - s.x[b]; });
    return { x: idx.map(function (i) { return s.x[i]; }), y: idx.map(function (i) { return s.y[i]; }) };
  }
  function movavg(x, y, win) {
    if (!(win > 0)) return y.slice();
    var out = new Array(y.length), lo = 0, hi = 0, sum = 0, h = win / 2;
    for (var i = 0; i < x.length; i++) {
      while (hi < x.length && x[hi] <= x[i] + h) { sum += y[hi]; hi++; }
      while (x[lo] < x[i] - h) { sum -= y[lo]; lo++; }
      out[i] = sum / (hi - lo);
    }
    return out;
  }
  function interp(x, y, t) {
    var lo = 0, hi = x.length - 1;
    if (t <= x[0]) return y[0];
    if (t >= x[hi]) return y[hi];
    while (hi - lo > 1) { var m = (lo + hi) >> 1; if (x[m] <= t) lo = m; else hi = m; }
    var f = (t - x[lo]) / ((x[hi] - x[lo]) || 1);
    return y[lo] + f * (y[hi] - y[lo]);
  }
  function groupStats(members) {
    var a = -Infinity, b = Infinity, grid = null;
    members.forEach(function (m) { a = Math.max(a, m.x[0]); b = Math.min(b, m.x[m.x.length - 1]); if (!grid || m.x.length > grid.length) grid = m.x; });
    if (!(b > a)) return null;
    grid = grid.filter(function (t) { return t >= a && t <= b; });
    var mean = [], sd = [], n = members.length;
    grid.forEach(function (t) {
      var v = members.map(function (m) { return interp(m.x, m.ys, t); });
      var mu = v.reduce(function (p, q) { return p + q; }, 0) / n;
      var ss = v.reduce(function (p, q) { return p + (q - mu) * (q - mu); }, 0);
      mean.push(mu); sd.push(Math.sqrt(ss / (n - 1)));
    });
    return { x: grid, mean: mean, sd: sd, n: n };
  }
  function niceTicks(a, b, want) {
    var span = b - a; if (!(span > 0)) return [a];
    var raw = span / want, mag = Math.pow(10, Math.floor(Math.log10(raw))), r = raw / mag;
    var step = (r < 1.5 ? 1 : r < 2.25 ? 2 : r < 3.5 ? 2.5 : r < 7.5 ? 5 : 10) * mag;
    var out = [], t = Math.ceil(a / step - 1e-9) * step;
    for (; t <= b + step * 1e-9; t += step) out.push(Math.abs(t) < step * 1e-9 ? 0 : t);
    return out;
  }
  function tickFmt(ticks) {
    var step = ticks.length > 1 ? Math.abs(ticks[1] - ticks[0]) : 1, dec = 0;
    while (dec < 6 && Math.abs(Math.round(step * Math.pow(10, dec)) - step * Math.pow(10, dec)) > 1e-6) dec++;
    return function (v) { return Math.abs(v) >= 1e5 ? v.toExponential(1) : v.toFixed(dec).replace("-", "\u2212"); };
  }

  /* ---------- build what is drawn ---------- */
  var last = null;
  function autoWin(series) {
    var a = Infinity, b = -Infinity;
    series.forEach(function (s) { a = Math.min(a, s.x[0]); b = Math.max(b, s.x[s.x.length - 1]); });
    var w = (b - a) / 50;
    if (!(w > 0)) return 0;
    var mag = Math.pow(10, Math.floor(Math.log10(w)));
    return Math.round(w / mag * 2) / 2 * mag;
  }
  function prepare(d) {
    var metric = d.metric;
    var series = d.series.map(function (s) {
      var r = runs.filter(function (q) { return q.id === s.id; })[0] || { id: s.id, name: s.name };
      var so = sorted(s);
      return { id: s.id, run: r, x: so.x, y: so.y, name: rs(r, "name"), color: rs(r, "color"), group: rs(r, "group") };
    }).filter(function (s) { return s.x.length; });
    var smooth = smoothOn(metric);
    var win = num(st.win[metric]);
    var aw = autoWin(series);
    if (win === null) win = aw;
    series.forEach(function (s) { s.ys = smooth ? movavg(s.x, s.y, win) : s.y; });
    var byG = {};
    series.forEach(function (s) { if (s.group) (byG[s.group] = byG[s.group] || []).push(s); });
    var groups = [];
    Object.keys(byG).sort().forEach(function (g) {
      if (byG[g].length < 2) { byG[g][0].group = ""; return; }
      var gst = groupStats(byG[g]);
      if (!gst) { byG[g].forEach(function (m) { m.group = ""; }); return; }
      groups.push({ key: g, name: gs(g, "name"), color: gs(g, "color"), members: byG[g], st: gst });
    });
    return { d: d, series: series, groups: groups, smooth: smooth, win: win, autoWin: aw };
  }

  /* ---------- SVG ---------- */
  function svg(P, forFile) {
    var d = P.d, metric = d.metric;
    var W = opt("w") * 96, H = opt("h") * 96, fs = opt("fs") * 4 / 3, lw = opt("lw") * 4 / 3;
    var lim = st.lim[metric] || {};
    var x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    function ext(xs, ys, sd) {
      for (var i = 0; i < xs.length; i++) {
        x0 = Math.min(x0, xs[i]); x1 = Math.max(x1, xs[i]);
        var lo = ys[i] - (sd ? sd[i] : 0), hi = ys[i] + (sd ? sd[i] : 0);
        y0 = Math.min(y0, lo); y1 = Math.max(y1, hi);
      }
    }
    P.series.forEach(function (s) { ext(s.x, P.smooth && !opt("raw") ? s.ys : s.y); if (P.smooth) ext(s.x, s.ys); });
    P.groups.forEach(function (g) { ext(g.st.x, g.st.mean, g.st.sd); });
    if (x1 === x0) x1 = x0 + 1;
    if (y1 === y0) { y0 -= 1; y1 += 1; }
    var pad = (y1 - y0) * 0.05; y0 -= pad; y1 += pad;
    if (num(lim.x0) !== null) x0 = +lim.x0; if (num(lim.x1) !== null) x1 = +lim.x1;
    if (num(lim.y0) !== null) y0 = +lim.y0; if (num(lim.y1) !== null) y1 = +lim.y1;
    if (!(x1 > x0)) x1 = x0 + 1;
    if (!(y1 > y0)) y1 = y0 + 1;
    var yt = niceTicks(y0, y1, 5), xt = niceTicks(x0, x1, 6), yf = tickFmt(yt), xf = tickFmt(xt);
    var ylen = Math.max.apply(null, yt.map(function (t) { return yf(t).length; }));

    /* legend entries */
    var items = [];
    P.groups.forEach(function (g) { items.push({ label: g.name + " (mean \u00b1 SD, n = " + g.st.n + ")", color: g.color, band: true }); });
    P.series.forEach(function (s) { if (!s.group) items.push({ label: s.name, color: s.color, dash: s.id === "sample" }); });
    var leg = items.length ? opt("leg") : "off";
    var rowH = fs * 1.45, sw = fs * 2.2;
    var itemW = items.map(function (it) { return sw + fs * 0.5 + it.label.length * fs * 0.55; });
    var L = fs * (1.9 + ylen * 0.6) + fs * 1.2, R = fs * 1.0, T = fs * 0.9, B = fs * 3.3;
    var belowRows = 0, belowCols = 1;
    if (leg === "below") {
      var colW = Math.max.apply(null, itemW) + fs * 1.2;
      belowCols = Math.max(1, Math.min(items.length, Math.floor((W - L - R) / colW)));
      belowRows = Math.ceil(items.length / belowCols);
      B += belowRows * rowH + fs * 0.4;
    }
    var pw = W - L - R, ph = H - T - B;
    if (pw < 40 || ph < 30) { pw = Math.max(pw, 40); ph = Math.max(ph, 30); }
    function X(v) { return L + (v - x0) / (x1 - x0) * pw; }
    function Y(v) { return T + (1 - (v - y0) / (y1 - y0)) * ph; }
    function path(xs, ys) {
      var p = "", started = false;
      for (var i = 0; i < xs.length; i++) {
        if (!isFinite(ys[i])) { started = false; continue; }
        p += (started ? "L" : "M") + X(xs[i]).toFixed(2) + " " + Y(ys[i]).toFixed(2); started = true;
      }
      return p;
    }
    var ink = "#1F2937", soft = "#4B5563", gridc = "#E5E7EB", tick = fs * 0.35;
    var o = [];
    var dims = forFile === "svg" ? ' width="' + opt("w") + 'in" height="' + opt("h") + 'in"' : forFile === "png" ? ' width="' + W + '" height="' + H + '"' : "";
    o.push('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + W + " " + H + '"' + dims + ' font-family="' + FONT + '" font-size="' + fs.toFixed(2) + '" role="img" aria-label="' + esc(d.title) + '">');
    o.push('<rect width="' + W + '" height="' + H + '" fill="#FFFFFF"/>');
    o.push('<defs><clipPath id="cmpclip"><rect x="' + L + '" y="' + T + '" width="' + pw + '" height="' + ph + '"/></clipPath></defs>');
    if (opt("grid")) {
      yt.forEach(function (t) { o.push('<line x1="' + L + '" x2="' + (L + pw) + '" y1="' + Y(t).toFixed(2) + '" y2="' + Y(t).toFixed(2) + '" stroke="' + gridc + '" stroke-width="' + (lw * 0.5).toFixed(2) + '"/>'); });
      xt.forEach(function (t) { o.push('<line y1="' + T + '" y2="' + (T + ph) + '" x1="' + X(t).toFixed(2) + '" x2="' + X(t).toFixed(2) + '" stroke="' + gridc + '" stroke-width="' + (lw * 0.5).toFixed(2) + '"/>'); });
    }
    o.push('<g clip-path="url(#cmpclip)" fill="none" stroke-linejoin="round" stroke-linecap="round">');
    P.groups.forEach(function (g) {
      var up = [], dn = [];
      for (var i = 0; i < g.st.x.length; i++) { up.push(X(g.st.x[i]).toFixed(2) + " " + Y(g.st.mean[i] + g.st.sd[i]).toFixed(2)); dn.push(X(g.st.x[i]).toFixed(2) + " " + Y(g.st.mean[i] - g.st.sd[i]).toFixed(2)); }
      o.push('<path d="M' + up.join("L") + "L" + dn.reverse().join("L") + 'Z" fill="' + g.color + '" fill-opacity="0.2" stroke="none"/>');
      if (opt("members")) g.members.forEach(function (m) { o.push('<path d="' + path(m.x, m.ys) + '" stroke="' + g.color + '" stroke-opacity="0.35" stroke-width="' + (lw * 0.6).toFixed(2) + '"/>'); });
    });
    P.series.forEach(function (s) {
      if (s.group) return;
      var dash = s.id === "sample" ? ' stroke-dasharray="' + (lw * 4).toFixed(1) + " " + (lw * 3).toFixed(1) + '"' : "";
      if (P.smooth) {
        if (opt("raw")) o.push('<path d="' + path(s.x, s.y) + '" stroke="' + s.color + '" stroke-opacity="0.25" stroke-width="' + (lw * 0.7).toFixed(2) + '"/>');
        o.push('<path d="' + path(s.x, s.ys) + '" stroke="' + s.color + '" stroke-width="' + (lw * 1.4).toFixed(2) + '"' + dash + "/>");
      } else {
        o.push('<path d="' + path(s.x, s.y) + '" stroke="' + s.color + '" stroke-width="' + lw.toFixed(2) + '"' + dash + "/>");
      }
    });
    P.groups.forEach(function (g) { o.push('<path d="' + path(g.st.x, g.st.mean) + '" stroke="' + g.color + '" stroke-width="' + (lw * (P.smooth ? 1.4 : 1.2)).toFixed(2) + '"/>'); });
    o.push("</g>");
    /* axes */
    var ax = 'stroke="' + ink + '" stroke-width="' + (lw * 0.7).toFixed(2) + '"';
    o.push('<path d="M' + L + " " + T + "V" + (T + ph) + "H" + (L + pw) + '" fill="none" ' + ax + "/>");
    yt.forEach(function (t) {
      var y = Y(t).toFixed(2);
      o.push('<line x1="' + (L - tick) + '" x2="' + L + '" y1="' + y + '" y2="' + y + '" ' + ax + "/>");
      o.push('<text x="' + (L - tick - fs * 0.3) + '" y="' + y + '" dy="0.35em" text-anchor="end" fill="' + soft + '">' + yf(t) + "</text>");
    });
    xt.forEach(function (t) {
      var x = X(t).toFixed(2);
      o.push('<line y1="' + (T + ph) + '" y2="' + (T + ph + tick) + '" x1="' + x + '" x2="' + x + '" ' + ax + "/>");
      o.push('<text x="' + x + '" y="' + (T + ph + tick + fs * 1.05) + '" text-anchor="middle" fill="' + soft + '">' + xf(t) + "</text>");
    });
    o.push('<text x="' + (L + pw / 2) + '" y="' + (T + ph + tick + fs * 2.45) + '" text-anchor="middle" fill="' + ink + '" font-weight="bold">' + esc(d.x_label) + "</text>");
    o.push('<text transform="translate(' + (fs * 1.0) + " " + (T + ph / 2) + ') rotate(-90)" text-anchor="middle" dy="0.35em" fill="' + ink + '" font-weight="bold">' + esc(d.y_label) + "</text>");
    /* legend */
    function swatch(it, x, y) {
      if (it.band) return '<rect x="' + x + '" y="' + (y - fs * 0.4) + '" width="' + sw + '" height="' + (fs * 0.8) + '" fill="' + it.color + '" fill-opacity="0.2"/><line x1="' + x + '" x2="' + (x + sw) + '" y1="' + y + '" y2="' + y + '" stroke="' + it.color + '" stroke-width="' + (lw * 1.3).toFixed(2) + '"/>';
      return '<line x1="' + x + '" x2="' + (x + sw) + '" y1="' + y + '" y2="' + y + '" stroke="' + it.color + '" stroke-width="' + (lw * 1.4).toFixed(2) + '"' + (it.dash ? ' stroke-dasharray="' + (lw * 3).toFixed(1) + " " + (lw * 2).toFixed(1) + '"' : "") + "/>";
    }
    if (leg === "below") {
      var cw = pw / belowCols, by = T + ph + tick + fs * 3.4;
      items.forEach(function (it, i) {
        var cx = L + (i % belowCols) * cw, cy = by + Math.floor(i / belowCols) * rowH;
        o.push(swatch(it, cx, cy) + '<text x="' + (cx + sw + fs * 0.5) + '" y="' + cy + '" dy="0.35em" fill="' + ink + '">' + esc(it.label) + "</text>");
      });
    } else if (leg !== "off") {
      var bw = Math.max.apply(null, itemW) + fs * 1.0, bh = items.length * rowH + fs * 0.5, m = fs * 0.5;
      var bx = leg.charAt(1) === "r" ? L + pw - bw - m : L + m, byy = leg.charAt(0) === "t" ? T + m : T + ph - bh - m;
      o.push('<rect x="' + bx.toFixed(2) + '" y="' + byy.toFixed(2) + '" width="' + bw.toFixed(2) + '" height="' + bh.toFixed(2) + '" fill="#FFFFFF" fill-opacity="0.88" stroke="#D1D5DB" stroke-width="' + (lw * 0.5).toFixed(2) + '" rx="' + (fs * 0.25).toFixed(2) + '"/>');
      items.forEach(function (it, i) {
        var cx = bx + fs * 0.5, cy = byy + fs * 0.25 + rowH * (i + 0.5);
        o.push(swatch(it, cx, cy) + '<text x="' + (cx + sw + fs * 0.5) + '" y="' + cy.toFixed(2) + '" dy="0.35em" fill="' + ink + '">' + esc(it.label) + "</text>");
      });
    }
    o.push("</svg>");
    return o.join("");
  }

  /* ---------- downloads ---------- */
  function fname(ext) { return "mdlab-" + (last ? last.d.metric : "plot") + "." + ext; }
  function saveBlob(blob, name) {
    var a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1500);
  }
  var CRC = (function () { var t = [], c, n, k; for (n = 0; n < 256; n++) { c = n; for (k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
  function crc32(b) { var c = 0xFFFFFFFF; for (var i = 0; i < b.length; i++) c = CRC[(c ^ b[i]) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; }
  function withDpi(buf, dpi) {
    /* add a pHYs chunk so Word, PowerPoint and journals read the file as 300 dpi */
    var src = new Uint8Array(buf), ppm = Math.round(dpi / 0.0254);
    var ch = new Uint8Array(21), dv = new DataView(ch.buffer);
    dv.setUint32(0, 9); ch.set([112, 72, 89, 115], 4); dv.setUint32(8, ppm); dv.setUint32(12, ppm); ch[16] = 1;
    dv.setUint32(17, crc32(ch.subarray(4, 17)));
    var out = new Uint8Array(src.length + 21);
    out.set(src.subarray(0, 33), 0); out.set(ch, 33); out.set(src.subarray(33), 54);
    return out;
  }
  function downloadPNG(btn) {
    if (!last) return;
    var s = svg(last, "png"), dpi = 300, W = opt("w") * 96, H = opt("h") * 96;
    var img = new Image();
    img.onload = function () {
      var cv = document.createElement("canvas");
      cv.width = Math.round(opt("w") * dpi); cv.height = Math.round(opt("h") * dpi);
      var cx = cv.getContext("2d"); cx.fillStyle = "#fff"; cx.fillRect(0, 0, cv.width, cv.height);
      cx.drawImage(img, 0, 0, W, H, 0, 0, cv.width, cv.height);
      cv.toBlob(function (b) {
        b.arrayBuffer().then(function (ab) { saveBlob(new Blob([withDpi(ab, dpi)], { type: "image/png" }), fname("png")); btn.disabled = false; });
      }, "image/png");
    };
    img.onerror = function () { btn.disabled = false; alert("This browser could not draw the PNG. Please download the SVG instead."); };
    btn.disabled = true;
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(s);
  }
  function csvCell(v) { v = String(v); return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }
  function g6(v) { return isFinite(v) ? +v.toPrecision(7) : ""; }
  function downloadCSV() {
    if (!last) return;
    var P = last, rows = [["series", "kind", P.d.x_label, P.d.y_label, "sd", "n"]];
    P.series.forEach(function (s) {
      for (var i = 0; i < s.x.length; i++) rows.push([s.name, "raw", g6(s.x[i]), g6(s.y[i]), "", ""]);
      if (P.smooth) for (i = 0; i < s.x.length; i++) rows.push([s.name, "moving average (window " + g6(P.win) + ")", g6(s.x[i]), g6(s.ys[i]), "", ""]);
    });
    P.groups.forEach(function (g) {
      for (var i = 0; i < g.st.x.length; i++) rows.push([g.name, "mean" + (P.smooth ? " of smoothed runs" : ""), g6(g.st.x[i]), g6(g.st.mean[i]), g6(g.st.sd[i]), g.st.n]);
    });
    var txt = "\ufeff" + rows.map(function (r) { return r.map(csvCell).join(","); }).join("\r\n") + "\r\n";
    saveBlob(new Blob([txt], { type: "text/csv;charset=utf-8" }), fname("csv"));
  }
  document.querySelectorAll("[data-dl]").forEach(function (b) {
    b.addEventListener("click", function () {
      var k = b.getAttribute("data-dl");
      if (k === "png") downloadPNG(b);
      else if (k === "svg" && last) saveBlob(new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n' + svg(last, "svg")], { type: "image/svg+xml" }), fname("svg"));
      else if (k === "csv") downloadCSV();
    });
  });

  /* ---------- controls ---------- */
  var box = document.getElementById("cchart"), miss = document.getElementById("cmiss");
  function render() {
    if (!last) return;
    if (!last.series.length) { box.innerHTML = '<p class="muted">None of these runs has this analysis.</p>'; return; }
    last = prepare(last.d);
    box.innerHTML = svg(last);
    var u = document.getElementById("o_unit"), m = /\(([^)]+)\)/.exec(last.d.x_label);
    u.textContent = "(" + (m ? m[1] : last.d.x_label.toLowerCase()) + ")";
    document.getElementById("o_smooth").checked = smoothOn(last.d.metric);
    var wi = document.getElementById("o_win");
    wi.placeholder = "auto, " + (+last.autoWin.toPrecision(3));
    wi.value = st.win[last.d.metric] === undefined ? "" : st.win[last.d.metric];
    var lim = st.lim[last.d.metric] || {};
    ["x0", "x1", "y0", "y1"].forEach(function (k) { document.getElementById("o_" + k).value = lim[k] === undefined ? "" : lim[k]; });
    renderGroups();
  }
  function runRows() {
    var el = document.getElementById("cruns"), h = [];
    runs.forEach(function (r) {
      var opts = '<option value="">No group</option>' + GROUPS.map(function (g) { return '<option value="' + g + '"' + (rs(r, "group") === g ? " selected" : "") + ">Group " + g + "</option>"; }).join("");
      h.push('<div class="cmp-run" data-id="' + esc(r.id) + '"><input type="color" value="' + rs(r, "color") + '" aria-label="Colour for ' + esc(r.name) + '">' +
        '<input type="text" maxlength="60" value="' + esc(rs(r, "name")) + '" aria-label="Legend name for ' + esc(r.name) + '">' +
        '<select aria-label="Group for ' + esc(r.name) + '">' + opts + "</select>" +
        (rs(r, "name") !== r.name ? '<small class="muted">' + esc(r.name) + "</small>" : "") + "</div>");
    });
    el.innerHTML = h.join("");
    el.querySelectorAll(".cmp-run").forEach(function (row) {
      var id = row.getAttribute("data-id"), ins = row.querySelectorAll("input,select");
      ins[0].addEventListener("input", function () { setRun(id, "color", ins[0].value); render(); });
      ins[1].addEventListener("input", function () { setRun(id, "name", ins[1].value.trim()); render(); });
      ins[1].addEventListener("change", runRows);
      ins[2].addEventListener("change", function () { setRun(id, "group", ins[2].value); render(); });
    });
  }
  function renderGroups() {
    var el = document.getElementById("cgroups"), used = {};
    runs.forEach(function (r) { var g = rs(r, "group"); if (g) used[g] = (used[g] || 0) + 1; });
    var keys = Object.keys(used).sort();
    var active = document.activeElement && el.contains(document.activeElement);
    if (active) return;
    el.innerHTML = keys.map(function (g) {
      return '<div class="cmp-run" data-g="' + g + '"><input type="color" value="' + gs(g, "color") + '" aria-label="Colour for group ' + g + '">' +
        '<input type="text" maxlength="60" value="' + esc(gs(g, "name")) + '" aria-label="Name for group ' + g + '">' +
        '<span class="muted small">Group ' + g + " · " + used[g] + (used[g] === 1 ? " run, add one more to show mean ± SD" : " runs") + "</span></div>";
    }).join("");
    el.querySelectorAll(".cmp-run").forEach(function (row) {
      var g = row.getAttribute("data-g"), ins = row.querySelectorAll("input");
      function set(k, v) { st.groups[g] = st.groups[g] || {}; st.groups[g][k] = v; save(); }
      ins[0].addEventListener("input", function () { set("color", ins[0].value); render(); });
      ins[1].addEventListener("input", function () { set("name", ins[1].value.trim()); render(); });
    });
  }
  document.getElementById("cfind").addEventListener("click", function () {
    var stems = {};
    runs.forEach(function (r) { if (r.id === "sample") return; var k = r.name.replace(/\s*\(seed \d+\)\s*$/i, "").trim().toLowerCase(); (stems[k] = stems[k] || []).push(r); });
    var gi = 0, found = 0;
    runs.forEach(function (r) { setRun(r.id, "group", ""); });
    Object.keys(stems).forEach(function (k) {
      if (stems[k].length < 2 || gi >= GROUPS.length) return;
      var g = GROUPS[gi++]; found++;
      st.groups[g] = { name: stems[k][0].name.replace(/\s*\(seed \d+\)\s*$/i, "").trim(), color: rs(stems[k][0], "color") };
      stems[k].forEach(function (r) { setRun(r.id, "group", g); });
    });
    save(); runRows(); render();
    miss.textContent = found ? "" : "No replicates found. A replicate is made with “Run again, new seed” on a job page, or you can pick groups by hand.";
  });
  document.getElementById("cungroup").addEventListener("click", function () { runs.forEach(function (r) { setRun(r.id, "group", ""); }); runRows(); render(); });
  document.getElementById("creset").addEventListener("click", function () {
    runs.forEach(function (r) { delete st.runs[r.id]; }); st.groups = {}; st.opt = {}; st.win = {}; st.lim = {}; st.smooth = {}; save(); initOpts(); runRows(); render();
  });
  function bindOpt(id, k, kind) {
    var el = document.getElementById(id);
    el.addEventListener(kind === "check" || el.tagName === "SELECT" ? "change" : "input", function () {
      if (kind === "check") st.opt[k] = el.checked;
      else if (el.tagName === "SELECT") st.opt[k] = el.value;
      else { var v = num(el.value); if (v === null || v <= 0) return; st.opt[k] = v; }
      save(); render();
    });
  }
  function initOpts() {
    document.getElementById("o_raw").checked = opt("raw");
    document.getElementById("o_grid").checked = opt("grid");
    document.getElementById("o_members").checked = opt("members");
    document.getElementById("o_leg").value = opt("leg");
    document.getElementById("o_w").value = opt("w"); document.getElementById("o_h").value = opt("h");
    document.getElementById("o_fs").value = opt("fs"); document.getElementById("o_lw").value = opt("lw");
  }
  initOpts();
  document.getElementById("o_smooth").addEventListener("change", function () { if (!last) return; st.smooth[last.d.metric] = this.checked; save(); render(); });
  bindOpt("o_raw", "raw", "check"); bindOpt("o_grid", "grid", "check"); bindOpt("o_members", "members", "check");
  bindOpt("o_leg", "leg"); bindOpt("o_w", "w"); bindOpt("o_h", "h"); bindOpt("o_fs", "fs"); bindOpt("o_lw", "lw");
  document.getElementById("o_win").addEventListener("input", function () {
    if (!last) return; var v = this.value.trim();
    if (v === "") delete st.win[last.d.metric]; else if (num(v) !== null && +v >= 0) st.win[last.d.metric] = +v; else return;
    if (v !== "" && !smoothOn(last.d.metric)) st.smooth[last.d.metric] = true;
    save(); render();
  });
  ["x0", "x1", "y0", "y1"].forEach(function (k) {
    document.getElementById("o_" + k).addEventListener("input", function () {
      if (!last) return; var m = last.d.metric, v = this.value.trim();
      st.lim[m] = st.lim[m] || {};
      if (v === "") delete st.lim[m][k]; else if (num(v) !== null) st.lim[m][k] = +v; else return;
      save(); render();
    });
  });

  function load() {
    document.getElementById("ctitle").textContent = sel.options[sel.selectedIndex].text;
    fetch("/api/compare?jobs=" + encodeURIComponent(D.jobs) + "&metric=" + encodeURIComponent(sel.value) + "&ref=" + D.ref + "&points=2000", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) {
        last = { d: d, series: d.series };
        miss.textContent = d.missing.length ? ("No " + d.title.toLowerCase() + " data for: " + d.missing.join(", ") + ".") : "";
        render();
      })
      .catch(function () { box.innerHTML = '<p class="muted">Could not load the data. Please reload the page.</p>'; });
  }
  runRows();
  sel.addEventListener("change", load);
  load();
})();
