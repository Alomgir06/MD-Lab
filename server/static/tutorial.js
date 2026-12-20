/* MD Lab video tutorial: attaches the HLS stream to each video[data-hls] when it comes near the screen.
   Nothing is downloaded until the visitor presses play (segments load on play, not before). */
(function () {
  var HLS_JS = 'https://cdn.jsdelivr.net/npm/hls.js@1.5.20/dist/hls.min.js';
  var hlsLoad = null;
  function loadHlsJs() {
    if (!hlsLoad) hlsLoad = new Promise(function (ok, bad) {
      var s = document.createElement('script'); s.src = HLS_JS; s.async = true;
      s.onload = function () { ok(window.Hls); }; s.onerror = bad; document.head.appendChild(s);
    });
    return hlsLoad;
  }
  function setup(v) {
    if (v._tut) return v._tut;
    var src = v.getAttribute('data-hls');
    v._tut = new Promise(function (ok) {
      if (v.canPlayType('application/vnd.apple.mpegurl')) { v.src = src; ok(); return; }
      loadHlsJs().then(function (Hls) {
        if (!Hls || !Hls.isSupported()) { v.src = src; ok(); return; }
        var h = new Hls({ autoStartLoad: false, capLevelToPlayerSize: true });
        var started = false;
        function start() { if (!started) { started = true; h.startLoad(v.currentTime || -1); } }
        v.addEventListener('play', start); v.addEventListener('seeking', start);
        h.on(Hls.Events.MANIFEST_PARSED, function () { ok(); });
        h.loadSource(src); h.attachMedia(v);
      }).catch(function () { v.src = src; ok(); });
    });
    return v._tut;
  }
  var vids = [].slice.call(document.querySelectorAll('video[data-hls]'));
  if (!vids.length) return;
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) { if (e.isIntersecting) { setup(e.target); io.unobserve(e.target); } });
    }, { rootMargin: '400px 0px' });
    vids.forEach(function (v) { io.observe(v); });
  } else vids.forEach(setup);
  document.querySelectorAll('.tut-player').forEach(function (p) {
    var v = p.querySelector('video[data-hls]');
    p.querySelectorAll('[data-seek]').forEach(function (b) {
      b.addEventListener('click', function () {
        var t = +b.getAttribute('data-seek');
        setup(v).then(function () { v.currentTime = t; var r = v.play(); if (r && r.catch) r.catch(function () {}); });
      });
    });
    v.addEventListener('timeupdate', function () {
      var cur = null;
      p.querySelectorAll('[data-seek]').forEach(function (b) { if (+b.getAttribute('data-seek') <= v.currentTime + 0.2) cur = b; });
      p.querySelectorAll('[data-seek]').forEach(function (b) { b.classList.toggle('on', b === cur); });
    });
  });
})();
