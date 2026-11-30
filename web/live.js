/* Lebenszeichen für die Admin-Zentrale. Auf jeder Seite eingebunden.
   - meldet alle 10 s, welches Gerät welche Seite offen hat (anonyme Geräte-ID im Browser gespeichert)
   - zeigt die Sperrseite, wenn der Admin dieses Gerät oder diese IP gesperrt hat
   - zeigt Nachrichten vom Admin als Banner und lädt neu, wenn der Admin das anordnet
   Seiten können mit Live.set({page, id, title}) sofort melden, was gerade läuft. */
(function () {
  if (window.top !== window) return; // eingebettet (TV-Modus, Vorschaubilder) zählt nicht als eigener Besuch

  function rid(n) {
    var a = new Uint8Array(n), s = "", c = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
    try { crypto.getRandomValues(a); } catch (e) { for (var i = 0; i < n; i++) a[i] = Math.random() * 256; }
    for (var j = 0; j < n; j++) s += c[a[j] % 62];
    return s;
  }
  var dev = "";
  try { dev = localStorage.getItem("deviceId") || ""; } catch (e) {}
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(dev)) { dev = rid(20); try { localStorage.setItem("deviceId", dev); } catch (e) {} }
  var boot = rid(10), info = {}, isBlocked = false, timer = null;

  function page() {
    var p = location.pathname;
    if (document.title === "Sicherheitsmodus") return "wartung";
    if (p === "/" || p === "/index.html") return "home";
    if (p.indexOf("/play") === 0) return "play";
    if (p.indexOf("/tv") === 0) return "tv";
    if (p.indexOf("/fernbedienung") === 0) return "remote";
    if (p.indexOf("/admin") === 0) return "admin";
    if (p.indexOf("/umfrage-live") === 0) return "pollscreen";
    if (p.indexOf("/umfragen") === 0) return "polls";
    if (p.indexOf("/abstimmen") === 0) return "vote";
    return "other";
  }

  function send() {
    var body = {
      d: dev, boot: boot, page: info.page || page(), id: info.id || "", title: info.title || "",
      touch: (navigator.maxTouchPoints || 0) > 1, w: screen.width, h: screen.height,
      app: navigator.standalone === true || (window.matchMedia && matchMedia("(display-mode: standalone), (display-mode: fullscreen)").matches)
    };
    return fetch("/api/live", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) { if (j) handle(j); })
      .catch(function () {});
  }

  function handle(j) {
    if (j.reload) { location.reload(); return; }
    if (j.blocked && !isBlocked) showBlock();
    else if (!j.blocked && isBlocked) { location.reload(); return; }
    if (page() !== "admin") { // im Admin-Panel steht die eigene Nachricht schon in der Übersicht
      if (j.message) banner(j.message, "Nachricht an alle");
      if (j.dm) banner(j.dm, "Nachricht nur für dich");
    }
    try { window.dispatchEvent(new CustomEvent("live", { detail: j })); } catch (e) {}
  }

  // ---------- Sperrseite für einzeln gesperrte Geräte ----------
  function showBlock() {
    isBlocked = true;
    Array.prototype.forEach.call(document.querySelectorAll("iframe"), function (f) { f.src = "about:blank"; });
    var css = document.createElement("style");
    css.textContent =
      "#__blk{position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;padding:24px;text-align:center;color:#F7F3F2;" +
      "font-family:'Plus Jakarta Sans',-apple-system,'Segoe UI',Helvetica,Arial,sans-serif;background:radial-gradient(800px 500px at 50% 40%,rgba(255,59,78,.22),transparent 60%),#07040A}" +
      "#__blk .b{max-width:520px}#__blk .i{width:96px;height:96px;margin:0 auto 26px;border-radius:30px;display:grid;place-items:center;" +
      "background:radial-gradient(circle at 30% 25%,rgba(255,122,134,.45),rgba(255,59,78,.12) 60%),#1A0A10;border:1px solid rgba(255,122,134,.5);box-shadow:0 0 60px rgba(255,59,78,.55)}" +
      "#__blk svg{width:46px;height:46px;fill:#FFC9CE}#__blk small{display:inline-block;font:700 12px ui-monospace,Menlo,monospace;letter-spacing:.25em;color:#FF7A86;" +
      "padding:8px 16px;border-radius:99px;border:1px solid rgba(255,59,78,.45);background:rgba(255,59,78,.1)}" +
      "#__blk h1{margin:20px 0 0;font-size:clamp(28px,6vw,44px);font-weight:800;letter-spacing:-.02em}#__blk p{margin:14px 0 0;color:#B3A4A8;font-size:17px;line-height:1.6}" +
      "#__blk p b{color:#F7F3F2}html,body{overflow:hidden!important}";
    var el = document.createElement("div"); el.id = "__blk"; el.setAttribute("role", "alert");
    el.innerHTML = '<div class="b"><div class="i"><svg viewBox="0 0 24 24"><path d="M12 1a5 5 0 0 0-5 5v4H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V11a1 1 0 0 0-1-1h-2V6a5 5 0 0 0-5-5m-3 9V6a3 3 0 0 1 6 0v4z"/></svg></div>' +
      '<small>ZUGANG GESPERRT</small><h1>Du hast keinen Zugriff</h1>' +
      '<p>Dein Gerät wurde vom <b>Admin dieser Webseite</b> gesperrt. Bitte kontaktiere einen Admin, wenn das ein Versehen ist.</p></div>';
    (document.head || document.documentElement).appendChild(css);
    document.body.appendChild(el);
  }

  // ---------- Nachricht vom Admin ----------
  function banner(m, label) {
    var seen = "";
    try { seen = sessionStorage.getItem("liveMsg") || ""; } catch (e) {}
    if (!m || !m.id || seen.indexOf(m.id) !== -1 || document.getElementById("__msg_" + m.id)) return;
    if (!document.getElementById("__msgcss")) {
      var css = document.createElement("style"); css.id = "__msgcss";
      css.textContent =
        ".__msg{position:fixed;z-index:2147483646;left:50%;top:calc(14px + env(safe-area-inset-top,0px));transform:translate(-50%,-20px);opacity:0;width:min(560px,calc(100vw - 24px));" +
        "display:flex;gap:14px;align-items:flex-start;padding:16px 18px;border-radius:18px;color:#F6F8FC;font-family:'Plus Jakarta Sans',-apple-system,'Segoe UI',Helvetica,Arial,sans-serif;" +
        "background:rgba(14,20,34,.94);border:1px solid rgba(243,199,140,.45);box-shadow:0 20px 60px rgba(0,0,0,.55),0 0 40px rgba(200,149,90,.25);" +
        "backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);transition:opacity .4s,transform .5s cubic-bezier(.34,1.56,.64,1)}" +
        ".__msg.on{opacity:1;transform:translate(-50%,0)}.__msg i{flex:none;width:36px;height:36px;border-radius:11px;display:grid;place-items:center;font-style:normal;font-size:18px;" +
        "background:linear-gradient(140deg,#F3C78C,#C8955A);color:#1A1206}.__msg div{flex:1;min-width:0}.__msg small{display:block;font-size:11px;font-weight:800;letter-spacing:.2em;" +
        "text-transform:uppercase;color:#F3C78C}.__msg p{margin:4px 0 0;font-size:16px;line-height:1.45;white-space:pre-wrap;word-wrap:break-word}" +
        ".__msg button{all:unset;cursor:pointer;flex:none;width:30px;height:30px;border-radius:50%;display:grid;place-items:center;color:#98A5BA;font-size:20px}" +
        ".__msg button:hover{background:rgba(255,255,255,.08);color:#fff}";
      (document.head || document.documentElement).appendChild(css);
    }
    var el = document.createElement("div"); el.className = "__msg"; el.id = "__msg_" + m.id; el.setAttribute("role", "status");
    el.innerHTML = '<i>✉</i><div><small></small><p></p></div><button aria-label="Schließen">×</button>';
    el.querySelector("small").textContent = label;
    el.querySelector("p").textContent = m.text;
    el.querySelector("button").addEventListener("click", function () {
      el.classList.remove("on"); setTimeout(function () { el.remove(); }, 400);
      try { sessionStorage.setItem("liveMsg", seen + " " + m.id); } catch (e) {}
    });
    document.body.appendChild(el);
    requestAnimationFrame(function () { el.classList.add("on"); });
  }

  // ---------- Takt ----------
  function start() { clearInterval(timer); timer = setInterval(function () { if (document.visibilityState === "visible") send(); }, 10000); }
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") send(); });
  addEventListener("pagehide", function () {
    try { navigator.sendBeacon("/api/live", new Blob([JSON.stringify({ d: dev, bye: 1 })], { type: "application/json" })); } catch (e) {}
  });

  window.Live = {
    device: dev,
    set: function (o) { info = o || {}; send(); }
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { send(); start(); });
  else { send(); start(); }
})();
