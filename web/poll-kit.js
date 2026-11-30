/* Gemeinsame Bausteine für Live-Umfragen (umfragen.html, abstimmen.html, umfrage-live.html, Fernbedienung). */
window.PollKit = (function () {
  var COLORS = ["#F3C78C", "#8B7CFF", "#3CC8FF", "#FF6B8A", "#6EE7A8", "#FFB547"];
  var SHAPES = ["▲", "◆", "●", "■", "★", "⬢"];
  var STATES = { bereit: "Bereit", offen: "Abstimmung läuft", geschlossen: "Abstimmung beendet", aufgeloest: "Aufgelöst" };

  function dev() {
    if (window.Live && Live.device) return Live.device;
    try { return localStorage.getItem("deviceId") || ""; } catch (e) { return ""; }
  }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }

  function req(method, path, body, host) {
    var h = { "Content-Type": "application/json", "X-Device": dev() };
    if (host) h["X-Poll-Host"] = host;
    return fetch(path, { method: method, headers: h, body: body ? JSON.stringify(body) : undefined, cache: "no-store" })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { j._status = r.status; return j; }); });
  }

  // Live mitverfolgen: zuerst der Stand, dann Long-Polling auf Änderungen. cb(view) bzw. cb(null) wenn gelöscht.
  function watch(code, cb) {
    var stop = false, v = 0;
    (function loop(first) {
      if (stop) return;
      var url = first ? "/api/poll/" + code : "/api/poll/" + code + "/warten?v=" + v;
      fetch(url, { headers: { "X-Device": dev() }, cache: "no-store" }).then(function (r) {
        if (r.status === 404) { cb(null); stop = true; return; }
        if (r.status === 503) { location.reload(); return; }
        return r.json().then(function (j) { if (j.v !== undefined) { v = j.v; cb(j); } });
      }).catch(function () { return new Promise(function (r) { setTimeout(r, 2000); }); })
        .then(function () { if (!stop) setTimeout(function () { loop(false); }, 30); });
    })(true);
    return function () { stop = true; };
  }

  // Balkendiagramm. opts.hide = Zahlen verbergen (z. B. Quiz vor dem Auflösen)
  function bars(view, opts) {
    opts = opts || {};
    var max = Math.max.apply(null, view.counts.concat([1]));
    return view.opts.map(function (o, i) {
      var n = view.counts[i] || 0, pct = view.total ? Math.round(n / view.total * 100) : 0;
      var right = view.correct === i, wrong = view.correct !== null && view.correct !== undefined && !right;
      var w = opts.hide ? 0 : Math.round(n / max * 100);
      return '<div class="pk-row' + (right ? " pk-right" : "") + (wrong ? " pk-wrong" : "") + (view.mine === i ? " pk-mine" : "") + '" style="--c:' + COLORS[i] + '">' +
        '<div class="pk-label"><span class="pk-shape">' + SHAPES[i] + '</span><span class="pk-text">' + esc(o) + '</span>' +
        (right ? '<span class="pk-check">✓</span>' : "") + (view.mine === i && opts.showMine ? '<span class="pk-you">deine Wahl</span>' : "") +
        '<span class="pk-num">' + (opts.hide ? "" : pct + " %" + (opts.counts ? " · " + n : "")) + '</span></div>' +
        '<div class="pk-track"><i style="width:' + w + '%"></i></div></div>';
    }).join("");
  }
  var CSS = ".pk-row{--c:#F3C78C}.pk-row+.pk-row{margin-top:.9em}.pk-label{display:flex;align-items:center;gap:.6em;font-weight:700;margin-bottom:.4em}" +
    ".pk-shape{flex:none;display:grid;place-items:center;width:1.7em;height:1.7em;border-radius:.5em;background:var(--c);color:#120C04;font-size:.85em}" +
    ".pk-text{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.pk-num{flex:none;font-variant-numeric:tabular-nums;color:var(--c)}" +
    ".pk-check{flex:none;color:#6EE7A8;font-weight:800}.pk-you{flex:none;font-size:.72em;padding:.2em .6em;border-radius:99px;background:rgba(255,255,255,.1)}" +
    ".pk-track{height:.7em;border-radius:99px;background:rgba(255,255,255,.08);overflow:hidden}" +
    ".pk-track i{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,var(--c),color-mix(in srgb,var(--c) 60%,#fff));box-shadow:0 0 1em color-mix(in srgb,var(--c) 60%,transparent);transition:width .8s cubic-bezier(.2,.75,.2,1)}" +
    ".pk-wrong{opacity:.4}.pk-right .pk-track i{background:linear-gradient(90deg,#3FBF85,#6EE7A8);box-shadow:0 0 1.2em rgba(110,231,168,.7)}";
  function css() {
    if (document.getElementById("pk-css")) return;
    var s = document.createElement("style"); s.id = "pk-css"; s.textContent = CSS; document.head.appendChild(s);
  }

  // eigene Umfragen (mit Steuer-Schlüssel) im Browser merken
  function mine() { try { return JSON.parse(localStorage.getItem("myPolls") || "[]"); } catch (e) { return []; } }
  function saveMine(list) { try { localStorage.setItem("myPolls", JSON.stringify(list.slice(0, 50))); } catch (e) {} }

  return { COLORS: COLORS, SHAPES: SHAPES, STATES: STATES, dev: dev, esc: esc, req: req, watch: watch, bars: bars, css: css, mine: mine, saveMine: saveMine };
})();
