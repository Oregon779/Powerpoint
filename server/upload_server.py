#!/usr/bin/env python3
"""Kleiner Upload-Dienst für die Präsentations-Website.

Läuft nur auf 127.0.0.1 hinter nginx. nginx liefert die Präsentationen
selbst aus; dieser Dienst nimmt nur Uploads und Löschungen an und pflegt
die Liste (list.json).

Endpunkte (alle unter /api/):
  POST   /api/upload?title=<Titel>   Body = HTML-Datei
  DELETE /api/delete?id=<id>
  GET    /api/admin/status            Header X-Admin-Key  -> {"wartung": true/false}
  POST   /api/admin/wartung?an=1|0    Header X-Admin-Key  -> Sicherheitsmodus an/aus

Admin-Zentrale (alle mit Header X-Admin-Key, Zustand in $STATE_DIRECTORY/admin.json):
  GET    /api/admin/data              Besucher, Sperrliste, Präsentationen, Protokoll, Einstellungen
  POST   /api/admin/settings          {"upload": bool, "delete": bool}  dürfen Besucher hochladen/löschen?
  POST   /api/admin/label             {"device", "label"}               Gerät benennen
  POST   /api/admin/block             {"type": "device"|"ip", "value", "on", "note"}
  POST   /api/admin/message           {"text", "minutes", "device"?}    Banner an alle oder ein Gerät
  POST   /api/admin/reload            {"device"} oder {"all": true}     Neuladen erzwingen
  POST   /api/admin/rename            {"id", "title"}
  POST   /api/admin/delete            {"id"}
  POST   /api/admin/restore           {"tid"}                           Papierkorb: wiederherstellen
  POST   /api/admin/purge             {"tid"} oder {"all": true}        Papierkorb: endgültig löschen
  POST   /api/admin/poll-delete       {"code"}                          Umfrage löschen
Live-Umfragen (Code = 4 Ziffern; Steuern mit Header X-Poll-Host, den nur der Ersteller bekommt):
  POST   /api/poll/neu                {"q", "opts": [...], "type": "poll"|"quiz", "correct"}
  GET    /api/poll/<code>             Frage, Antworten, Stimmen, eigene Stimme (Header X-Device)
  GET    /api/poll/<code>/warten?v=N  wartet bis zu 25 s auf eine Änderung (Long-Polling)
  POST   /api/poll/<code>/stimme      {"opt": n}  eine Stimme pro Gerät, änderbar solange offen
  POST   /api/poll/<code>/steuern     {"action": "open"|"close"|"reveal"|"reset"|"delete"}
Besucher:
  POST   /api/live                    Lebenszeichen jeder offenen Seite (alle 10 s), Antwort: gesperrt? Nachricht?

TV-Modus (Fernseher zeigt die Seite, Handy ist die Fernbedienung; Räume nur im Speicher):
  POST   /api/tv/neu?code=<alt>       Fernseher meldet sich an, behält wenn möglich seinen alten Code
  GET    /api/tv/<code>/warten?seit=N Fernseher wartet bis zu 25 s auf den nächsten Befehl (Long-Polling)
  POST   /api/tv/<code>/status        Fernseher meldet, was gerade läuft  {"id": ..., "title": ...}
  GET    /api/tv/<code>/status        Fernbedienung fragt nach: verbunden? was läuft?
  POST   /api/tv/<code>/befehl        Fernbedienung schickt {"cmd": "next"|"prev"|"open"|"home", "id": ...}

Konfiguration über Umgebungsvariablen:
  PRAES_DIR       Ordner mit den Präsentationen (Standard /var/www/praesentationen/p)
  PRAES_PASSWORD  optional: wenn gesetzt, verlangen Upload und Löschen dieses Passwort (Header X-Password)
  PRAES_PORT      Port (Standard 8090)
  PRAES_MAX_MB    maximale Dateigröße in MB (Standard 60)
  PRAES_ADMIN_KEY geheimer Schlüssel für den Admin-Link (ohne ihn ist /api/admin/ gesperrt)
"""
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DIR = os.environ.get("PRAES_DIR", "/var/www/praesentationen/p")
PASSWORD = os.environ.get("PRAES_PASSWORD", "")
PORT = int(os.environ.get("PRAES_PORT", "8090"))
MAX_BYTES = int(os.environ.get("PRAES_MAX_MB", "60")) * 1024 * 1024
ADMIN_KEY = os.environ.get("PRAES_ADMIN_KEY", "")
LIST = os.path.join(DIR, "list.json")
# nginx zeigt allen die Hinweisseite, solange diese Datei existiert
FLAG = os.path.join(DIR, ".wartung")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# Zustand der Admin-Zentrale außerhalb des Web-Ordners (systemd StateDirectory=praesentationen)
STATE_DIR = os.environ.get("STATE_DIRECTORY") or os.environ.get("PRAES_STATE_DIR") or os.path.join(DIR, ".state")
STATE_FILE = os.path.join(STATE_DIR, "admin.json")


def slugify(text):
    text = text.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    text = text.replace("Ä", "Ae").replace("Ö", "Oe").replace("Ü", "Ue")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text[:60] or "praesentation"


def read_list():
    try:
        with open(LIST, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def write_atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=DIR, prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def write_list(items):
    write_atomic(LIST, json.dumps(items, ensure_ascii=False, indent=1).encode("utf-8"))


def title_from_html(data):
    m = re.search(rb"<title>(.*?)</title>", data[:20000], re.I | re.S)
    return m.group(1).decode("utf-8", "ignore").strip() if m else ""


# ---------- Admin-Zentrale: Zustand, Besucher, Sperren ----------
LOCK = threading.RLock()
STATE = {"labels": {}, "blocked": {"device": {}, "ip": {}}, "settings": {"upload": True, "delete": True, "polls": True},
         "message": None, "dm": {}, "log": [], "views": {}, "reload_all": 0, "trash": [], "polls": {}}
TRASH_DAYS = 7
CHANGED = threading.Condition(LOCK)  # weckt wartende Umfrage-Anzeigen bei jeder Änderung
SESSIONS = {}   # Gerät -> was es gerade offen hat (nur im Speicher)
RELOAD = set()  # Geräte, die beim nächsten Lebenszeichen neu laden sollen
ONLINE_SECS = 30


def state_load():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        for k, v in data.items():
            if k in STATE:
                STATE[k] = v
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        sys.stderr.write("Admin-Zustand nicht lesbar (%s), starte leer\n" % e)


def state_save():
    os.makedirs(STATE_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(STATE, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def log_event(kind, text, dev="", ip="", admin=False):
    with LOCK:
        label = STATE["labels"].get(dev, "")
        if admin:
            label = "Admin" + (" (" + label + ")" if label else "")
        STATE["log"].append({"t": time.time(), "type": kind, "text": text[:200], "device": dev, "label": label, "ip": ip})
        STATE["log"] = STATE["log"][-300:]
        state_save()


def wartung_since():
    """Seit wann der Sicherheitsmodus an ist (Zeitstempel der Schalter-Datei), sonst None."""
    try:
        return os.path.getmtime(FLAG)
    except OSError:
        return None


def trash_dir():
    d = os.path.join(STATE_DIR, "papierkorb")
    os.makedirs(d, exist_ok=True)
    return d


def trash_purge_old():
    """Einträge, die länger als TRASH_DAYS im Papierkorb liegen, endgültig entfernen."""
    now, keep = time.time(), []
    for t in STATE["trash"]:
        if now - t["deleted"] > TRASH_DAYS * 86400:
            try:
                os.remove(os.path.join(trash_dir(), t["tid"] + ".html"))
            except OSError:
                pass
            STATE["views"].pop(t["id"], None)
        else:
            keep.append(t)
    STATE["trash"] = keep


def trash_move(item, dev, ip, admin=False):
    """Präsentation in den Papierkorb verschieben statt sie zu löschen."""
    with LOCK:
        tid = "%s-%d" % (item["id"], int(time.time() * 1000))
        src = os.path.join(DIR, item["id"] + ".html")
        if os.path.exists(src):
            shutil.move(src, os.path.join(trash_dir(), tid + ".html"))
        STATE["trash"].insert(0, dict(item, tid=tid, deleted=time.time(), by=("Admin" if admin else STATE["labels"].get(dev, "") or (dev[:8] if dev else "")), ip=ip))
        trash_purge_old()
        write_list([i for i in read_list() if i["id"] != item["id"]])
        state_save()
        log_event("papierkorb", "„%s“ gelöscht (7 Tage wiederherstellbar)" % item["title"], dev, ip, admin=admin)


def poll_view(p, dev=""):
    counts = [0] * len(p["opts"])
    for v in p["votes"].values():
        if 0 <= v < len(counts):
            counts[v] += 1
    return {"code": p["code"], "q": p["q"], "opts": p["opts"], "type": p["type"], "state": p["state"], "counts": counts,
            "total": sum(counts), "mine": p["votes"].get(dev), "correct": p["correct"] if p["state"] == "aufgeloest" else None,
            "v": p["v"], "created": p["created"]}


def poll_changed(p):
    p["v"] += 1
    state_save()
    CHANGED.notify_all()


def blocked(dev, ip):
    b = STATE["blocked"]
    return (dev and dev in b["device"]) or (ip and ip in b["ip"])


def ua_info(ua, touch):
    """Grobe Geräte-Erkennung aus dem User-Agent (für die Besucherliste)."""
    u = ua or ""
    if re.search(r"SmartTV|SMART-TV|Tizen|Web0S|webOS|NetCast|BRAVIA|AFT[A-Z]|CrKey|GoogleTV|Android TV|HbbTV|TCL|VIDAA", u, re.I):
        os_, kind = "Smart-TV", "tv"
    elif "iPad" in u or ("Macintosh" in u and touch):
        os_, kind = "iPad", "tablet"
    elif "iPhone" in u:
        os_, kind = "iPhone", "phone"
    elif "Android" in u:
        os_, kind = ("Android-Handy", "phone") if "Mobile" in u else ("Android-Tablet", "tablet")
    elif "Windows" in u:
        os_, kind = "Windows", "desktop"
    elif "Macintosh" in u:
        os_, kind = "Mac", "desktop"
    elif "CrOS" in u:
        os_, kind = "Chromebook", "desktop"
    elif "Linux" in u:
        os_, kind = "Linux", "desktop"
    else:
        os_, kind = "Unbekannt", "desktop"
    for name, pat in (("Edge", r"Edg/"), ("Samsung Internet", r"SamsungBrowser"), ("Firefox", r"Firefox|FxiOS"),
                      ("Opera", r"OPR/"), ("Chrome", r"Chrome|CriOS"), ("Safari", r"Safari")):
        if re.search(pat, u):
            return os_, name, kind
    return os_, "Browser", kind


# ---------- TV-Modus: Räume im Speicher ----------
CODE_RE = re.compile(r"^[0-9]{4}$")
TV_CMDS = {"next", "prev", "open", "home", "poll"}


class Room:
    def __init__(self):
        self.cond = threading.Condition()
        self.seq = 0
        self.last = None
        self.state = {}
        self.tv_seen = time.time()
        self.used = time.time()

    def push(self, cmd):
        with self.cond:
            self.seq += 1
            self.last = dict(cmd, seq=self.seq)
            self.used = time.time()
            self.cond.notify_all()

    def wait(self, since, timeout=25):
        self.tv_seen = time.time()
        with self.cond:
            self.cond.wait_for(lambda: self.seq > since, timeout)
            self.tv_seen = time.time()
            if self.seq > since and self.last:
                return self.last
            return {"seq": self.seq}


ROOMS = {}
ROOMS_LOCK = threading.Lock()


def room_get(code):
    with ROOMS_LOCK:
        return ROOMS.get(code)


def room_new(wanted=""):
    with ROOMS_LOCK:
        now = time.time()
        for c in [c for c, r in ROOMS.items() if now - max(r.used, r.tv_seen) > 12 * 3600]:
            del ROOMS[c]
        if CODE_RE.match(wanted):
            ROOMS.setdefault(wanted, Room()).tv_seen = now
            return wanted
        if len(ROOMS) >= 500:
            return None
        while True:
            c = "%04d" % secrets.randbelow(10000)
            if c not in ROOMS:
                ROOMS[c] = Room()
                return c


class Handler(BaseHTTPRequestHandler):
    server_version = "praes/1"

    def url(self):
        # http.server liest die Anfragezeile als Latin-1; Rohbytes wieder als UTF-8 deuten
        return urlparse(self.path.encode("latin-1", "ignore").decode("utf-8", "replace"))

    def reply(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        given = self.headers.get("X-Password", "")
        if not PASSWORD:
            return True
        return hmac.compare_digest(given.encode(), PASSWORD.encode())

    def admin_ok(self):
        given = self.headers.get("X-Admin-Key", "")
        if len(ADMIN_KEY) >= 16 and hmac.compare_digest(given.encode(), ADMIN_KEY.encode()):
            return True
        time.sleep(1)
        return False

    def body_json(self, limit=4096):
        length = min(int(self.headers.get("Content-Length") or 0), limit)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def ip(self):
        return self.headers.get("X-Real-IP") or self.client_address[0]

    def dev(self):
        d = self.headers.get("X-Device", "")
        return d if DEVICE_RE.match(d) else ""

    # ----- Lebenszeichen der offenen Seiten -----
    def live(self):
        d = self.body_json()
        dev, ip, now = str(d.get("d") or ""), self.ip(), time.time()
        if not DEVICE_RE.match(dev):
            return self.reply(400, {"error": "Ungültiges Gerät"})
        with LOCK:
            if d.get("bye"):
                if dev in SESSIONS:
                    SESSIONS[dev]["last"] = 0
                return self.reply(200, {"ok": True})
            s = SESSIONS.get(dev)
            boot = str(d.get("boot") or "")[:40]
            if not s:
                s = SESSIONS[dev] = {"first": now, "boot": "", "booted": now}
            if s.get("boot") != boot:
                s["boot"], s["booted"] = boot, now
            page, pid = str(d.get("page") or "")[:20], str(d.get("id") or "")[:80]
            if page == "play" and ID_RE.match(pid) and (s.get("page") != "play" or s.get("id") != pid or s.get("last", 0) == 0):
                STATE["views"][pid] = STATE["views"].get(pid, 0) + 1
                state_save()
            if s.get("last", 0) and now - s["last"] > 600:
                s["first"] = now  # nach langer Pause zählt es als neuer Besuch
            touch = bool(d.get("touch"))
            os_, browser, kind = ua_info(self.headers.get("User-Agent", ""), touch)
            s.update({"last": now, "ip": ip, "page": page, "id": pid, "title": str(d.get("title") or "")[:120],
                      "app": bool(d.get("app")), "os": os_, "browser": browser, "kind": kind,
                      "screen": "%sx%s" % (int(d.get("w") or 0), int(d.get("h") or 0))})
            if len(SESSIONS) > 1000:
                for k in sorted(SESSIONS, key=lambda k: SESSIONS[k].get("last", 0))[:200]:
                    SESSIONS.pop(k, None)
            msg = STATE["message"]
            if msg and msg.get("until", 0) < now:
                msg = STATE["message"] = None
            dm = STATE["dm"].get(dev)
            if dm and dm.get("until", 0) < now:
                dm = None
                STATE["dm"].pop(dev, None)
            reload_now = dev in RELOAD or STATE.get("reload_all", 0) > s["booted"]
            RELOAD.discard(dev)
            if reload_now:
                s["booted"] = now + 1
            return self.reply(200, {"blocked": bool(blocked(dev, ip)), "wartung": os.path.exists(FLAG), "wartung_seit": wartung_since(),
                                    "settings": STATE["settings"], "message": msg, "dm": dm, "reload": reload_now})

    # ----- Admin-Zentrale -----
    def admin_data(self):
        now, me, my_ip = time.time(), self.dev(), self.ip()
        with LOCK:
            sessions = []
            for dev, s in SESSIONS.items():
                if now - s.get("last", 0) > 24 * 3600 and s.get("last", 0) != 0:
                    continue
                sessions.append(dict(s, device=dev, label=STATE["labels"].get(dev, ""), online=now - s.get("last", 0) < ONLINE_SECS,
                                     blocked=bool(blocked(dev, s.get("ip"))), me=dev == me))
            sessions.sort(key=lambda x: (not x["online"], -x.get("last", 0)))
            today = time.strftime("%Y-%m-%d")
            visitors_today = sum(1 for s in SESSIONS.values() if time.strftime("%Y-%m-%d", time.localtime(s.get("first", 0))) == today
                                 or time.strftime("%Y-%m-%d", time.localtime(s.get("last", 0) or 0)) == today)
            pres = [dict(i, views=STATE["views"].get(i["id"], 0)) for i in read_list()]
            trash_purge_old()
            trash = [dict(t, left=max(0, TRASH_DAYS * 86400 - (now - t["deleted"]))) for t in STATE["trash"]]
            polls = sorted((poll_view(p) for p in STATE["polls"].values()), key=lambda x: -x["created"])
            blk = {t: [dict(v, value=k, label=STATE["labels"].get(k, "") if t == "device" else "") for k, v in STATE["blocked"][t].items()]
                   for t in ("device", "ip")}
            return self.reply(200, {"wartung": os.path.exists(FLAG), "wartung_seit": wartung_since(), "settings": STATE["settings"], "message": STATE["message"],
                                    "sessions": sessions, "blocked": blk, "presentations": pres, "log": STATE["log"][-120:][::-1],
                                    "trash": trash, "polls": polls,
                                    "me": me, "my_ip": my_ip,
                                    "stats": {"online": sum(1 for x in sessions if x["online"]), "today": visitors_today, "presentations": len(pres)}})

    def admin_post(self, action):
        d, me, my_ip, now = self.body_json(), self.dev(), self.ip(), time.time()
        with LOCK:
            if action == "settings":
                for k in ("upload", "delete", "polls"):
                    if k in d:
                        STATE["settings"][k] = bool(d[k])
                state_save()
                yn = lambda k: "erlaubt" if STATE["settings"].get(k, True) else "gesperrt"
                log_event("einstellung", "Hochladen %s, Löschen %s, Umfragen %s" % (yn("upload"), yn("delete"), yn("polls")), me, my_ip, admin=True)
                return self.reply(200, {"ok": True, "settings": STATE["settings"]})
            if action == "label":
                dev, label = str(d.get("device") or ""), str(d.get("label") or "").strip()[:40]
                if not DEVICE_RE.match(dev):
                    return self.reply(400, {"error": "Ungültiges Gerät"})
                if label:
                    STATE["labels"][dev] = label
                else:
                    STATE["labels"].pop(dev, None)
                state_save()
                return self.reply(200, {"ok": True})
            if action == "block":
                typ, val, on = d.get("type"), str(d.get("value") or "").strip(), bool(d.get("on"))
                if typ not in ("device", "ip") or not val or len(val) > 64 or (typ == "device" and not DEVICE_RE.match(val)):
                    return self.reply(400, {"error": "Ungültige Angabe"})
                if on and ((typ == "device" and val == me) or (typ == "ip" and val == my_ip)):
                    return self.reply(400, {"error": "Du kannst dich nicht selbst sperren"})
                name = STATE["labels"].get(val, "") if typ == "device" else ""
                what = ("Gerät " + (name or val[:8])) if typ == "device" else ("IP " + val)
                if on:
                    STATE["blocked"][typ][val] = {"t": now, "note": str(d.get("note") or "")[:80]}
                else:
                    STATE["blocked"][typ].pop(val, None)
                state_save()
                log_event("sperre", "%s %s" % (what, "gesperrt" if on else "entsperrt"), me, my_ip, admin=True)
                return self.reply(200, {"ok": True})
            if action == "message":
                text, dev = str(d.get("text") or "").strip()[:300], str(d.get("device") or "")
                minutes = max(1, min(int(d.get("minutes") or 30), 24 * 60))
                msg = {"id": secrets.token_hex(4), "text": text, "until": now + minutes * 60} if text else None
                if dev:
                    if not DEVICE_RE.match(dev):
                        return self.reply(400, {"error": "Ungültiges Gerät"})
                    if msg:
                        STATE["dm"][dev] = msg
                    else:
                        STATE["dm"].pop(dev, None)
                else:
                    STATE["message"] = msg
                state_save()
                if msg:
                    log_event("nachricht", ("an " + (STATE["labels"].get(dev) or dev[:8]) + ": " if dev else "an alle: ") + text, me, my_ip, admin=True)
                return self.reply(200, {"ok": True})
            if action == "reload":
                if d.get("all"):
                    STATE["reload_all"] = now
                    state_save()
                elif DEVICE_RE.match(str(d.get("device") or "")):
                    RELOAD.add(d["device"])
                else:
                    return self.reply(400, {"error": "Ungültige Angabe"})
                return self.reply(200, {"ok": True})
            if action in ("rename", "delete"):
                pid = str(d.get("id") or "")
                items = read_list()
                item = next((i for i in items if i["id"] == pid), None)
                if not ID_RE.match(pid) or not item:
                    return self.reply(404, {"error": "Präsentation nicht gefunden"})
                if action == "rename":
                    title = str(d.get("title") or "").strip()[:120]
                    if not title:
                        return self.reply(400, {"error": "Titel fehlt"})
                    old, item["title"] = item["title"], title
                    write_list(items)
                    log_event("umbenannt", "„%s“ → „%s“" % (old, title), me, my_ip, admin=True)
                else:
                    trash_move(item, me, my_ip, admin=True)
                return self.reply(200, {"ok": True})
            if action == "restore":
                t = next((x for x in STATE["trash"] if x["tid"] == d.get("tid")), None)
                if not t:
                    return self.reply(404, {"error": "Nicht mehr im Papierkorb"})
                items = read_list()
                taken = {i["id"] for i in items}
                pid, n = t["id"], 2
                while pid in taken:
                    pid, n = "%s-%d" % (t["id"], n), n + 1
                src = os.path.join(trash_dir(), t["tid"] + ".html")
                if not os.path.exists(src):
                    return self.reply(410, {"error": "Datei fehlt im Papierkorb"})
                shutil.move(src, os.path.join(DIR, pid + ".html"))
                os.chmod(os.path.join(DIR, pid + ".html"), 0o644)
                items.insert(0, {"id": pid, "title": t["title"], "date": t.get("date", ""), "size": t.get("size", 0)})
                write_list(items)
                STATE["trash"] = [x for x in STATE["trash"] if x["tid"] != t["tid"]]
                state_save()
                log_event("wiederhergestellt", "„%s“" % t["title"], me, my_ip, admin=True)
                return self.reply(200, {"ok": True, "id": pid})
            if action == "purge":
                gone = STATE["trash"] if d.get("all") else [x for x in STATE["trash"] if x["tid"] == d.get("tid")]
                for t in gone:
                    try:
                        os.remove(os.path.join(trash_dir(), t["tid"] + ".html"))
                    except OSError:
                        pass
                    STATE["views"].pop(t["id"], None)
                ids = {t["tid"] for t in gone}
                STATE["trash"] = [x for x in STATE["trash"] if x["tid"] not in ids]
                state_save()
                if gone:
                    log_event("endgültig gelöscht", ", ".join("„%s“" % t["title"] for t in gone)[:180], me, my_ip, admin=True)
                return self.reply(200, {"ok": True})
            if action == "poll-delete":
                p = STATE["polls"].pop(str(d.get("code") or ""), None)
                if p:
                    p["state"] = "geloescht"
                    poll_changed(p)
                    log_event("umfrage", "„%s“ gelöscht" % p["q"][:80], me, my_ip, admin=True)
                return self.reply(200, {"ok": True})
        return self.reply(404, {"error": "Nicht gefunden"})

    def poll_host_ok(self, p):
        given = self.headers.get("X-Poll-Host", "")
        if given and hmac.compare_digest(given.encode(), p["host"].encode()):
            return True
        key = self.headers.get("X-Admin-Key", "")
        return len(ADMIN_KEY) >= 16 and hmac.compare_digest(key.encode(), ADMIN_KEY.encode())

    def poll(self, method, url):
        parts = url.path.split("/")  # ["", "api", "poll", code, action?]
        dev, ip, now = self.dev(), self.ip(), time.time()
        if len(parts) == 4 and parts[3] == "neu" and method == "POST":
            if blocked(dev, ip):
                return self.reply(403, {"error": "Dein Gerät wurde vom Admin gesperrt"})
            if not STATE["settings"].get("polls", True):
                return self.reply(403, {"error": "Umfragen sind gerade vom Admin deaktiviert"})
            d = self.body_json(8192)
            q = str(d.get("q") or "").strip()[:200]
            opts = [str(o).strip()[:80] for o in (d.get("opts") or []) if str(o).strip()][:6]
            typ = "quiz" if d.get("type") == "quiz" else "poll"
            correct = d.get("correct")
            if not q or len(opts) < 2:
                return self.reply(400, {"error": "Frage und mindestens zwei Antworten nötig"})
            if typ == "quiz" and not (isinstance(correct, int) and 0 <= correct < len(opts)):
                return self.reply(400, {"error": "Beim Quiz bitte die richtige Antwort markieren"})
            with LOCK:
                for c in [c for c, p in STATE["polls"].items() if now - p["created"] > 7 * 86400]:
                    del STATE["polls"][c]
                if len(STATE["polls"]) >= 300:
                    return self.reply(503, {"error": "Zu viele Umfragen, bitte alte löschen"})
                code = "%04d" % secrets.randbelow(10000)
                while code in STATE["polls"]:
                    code = "%04d" % secrets.randbelow(10000)
                p = {"code": code, "q": q, "opts": opts, "type": typ, "correct": correct if typ == "quiz" else None, "state": "bereit",
                     "votes": {}, "created": now, "v": 1, "host": secrets.token_urlsafe(18), "owner": dev}
                STATE["polls"][code] = p
                state_save()
            log_event("umfrage", "„%s“ erstellt (Code %s)" % (q[:80], code), dev, ip)
            return self.reply(200, dict(poll_view(p, dev), host=p["host"]))
        if len(parts) < 4 or not CODE_RE.match(parts[3]):
            return self.reply(404, {"error": "Nicht gefunden"})
        code, action = parts[3], (parts[4] if len(parts) > 4 else "")
        with LOCK:
            p = STATE["polls"].get(code)
            if not p:
                return self.reply(404, {"error": "Keine Umfrage mit diesem Code"})
            if method == "GET" and action == "":
                return self.reply(200, poll_view(p, dev))
            if method == "GET" and action == "warten":
                try:
                    since = int(parse_qs(url.query).get("v", ["0"])[0])
                except ValueError:
                    since = 0
                CHANGED.wait_for(lambda: p["v"] > since or code not in STATE["polls"], 25)
                if code not in STATE["polls"]:
                    return self.reply(404, {"error": "Umfrage gelöscht"})
                return self.reply(200, poll_view(p, dev))
            if method == "POST" and action == "stimme":
                if not dev:
                    return self.reply(400, {"error": "Gerät unbekannt, bitte Seite neu laden"})
                if blocked(dev, ip):
                    return self.reply(403, {"error": "Dein Gerät wurde vom Admin gesperrt"})
                if p["state"] != "offen":
                    return self.reply(409, {"error": "Abstimmung ist gerade nicht offen"})
                opt = self.body_json().get("opt")
                if not isinstance(opt, int) or not 0 <= opt < len(p["opts"]):
                    return self.reply(400, {"error": "Ungültige Antwort"})
                if len(p["votes"]) >= 2000 and dev not in p["votes"]:
                    return self.reply(503, {"error": "Zu viele Stimmen"})
                p["votes"][dev] = opt
                poll_changed(p)
                return self.reply(200, poll_view(p, dev))
            if method == "POST" and action == "steuern":
                if not self.poll_host_ok(p):
                    return self.reply(403, {"error": "Nur wer die Umfrage erstellt hat, kann sie steuern"})
                a = self.body_json().get("action")
                if a == "open":
                    p["state"] = "offen"
                elif a == "close":
                    p["state"] = "geschlossen"
                elif a == "reveal" and p["type"] == "quiz":
                    p["state"] = "aufgeloest"
                elif a == "reset":
                    p["votes"], p["state"] = {}, "bereit"
                elif a == "delete":
                    STATE["polls"].pop(code, None)
                    p["state"] = "geloescht"
                    poll_changed(p)
                    log_event("umfrage", "„%s“ gelöscht" % p["q"][:80], dev, ip)
                    return self.reply(200, {"ok": True})
                else:
                    return self.reply(400, {"error": "Unbekannte Aktion"})
                poll_changed(p)
                return self.reply(200, poll_view(p, dev))
        return self.reply(404, {"error": "Nicht gefunden"})

    def tv(self, method, url):
        parts = url.path.split("/")  # ["", "api", "tv", code, action]
        if len(parts) == 4 and parts[3] == "neu" and method == "POST":
            code = room_new(parse_qs(url.query).get("code", [""])[0])
            return self.reply(200, {"code": code}) if code else self.reply(503, {"error": "Zu viele Fernseher"})
        if len(parts) != 5 or not CODE_RE.match(parts[3]):
            return self.reply(404, {"error": "Nicht gefunden"})
        room, action = room_get(parts[3]), parts[4]
        if not room:
            return self.reply(404, {"error": "Kein Fernseher mit diesem Code"})
        if action == "warten" and method == "GET":
            try:
                since = int(parse_qs(url.query).get("seit", ["0"])[0])
            except ValueError:
                since = 0
            return self.reply(200, room.wait(since))
        if action == "status" and method == "GET":
            return self.reply(200, dict(room.state, online=time.time() - room.tv_seen < 40, seq=room.seq))
        if action == "status" and method == "POST":
            d = self.body_json()
            room.state = {"id": str(d.get("id") or "")[:80], "title": str(d.get("title") or "")[:120]}
            room.tv_seen = time.time()
            return self.reply(200, {"ok": True})
        if action == "befehl" and method == "POST":
            d = self.body_json()
            cmd = d.get("cmd")
            if cmd not in TV_CMDS or (cmd == "open" and not ID_RE.match(str(d.get("id") or ""))) or (cmd == "poll" and not CODE_RE.match(str(d.get("id") or ""))):
                return self.reply(400, {"error": "Unbekannter Befehl"})
            room.push({"cmd": cmd, "id": d.get("id") if cmd in ("open", "poll") else None})
            return self.reply(200, {"ok": True, "online": time.time() - room.tv_seen < 40})
        return self.reply(404, {"error": "Nicht gefunden"})

    def do_GET(self):
        if self.url().path.startswith("/api/tv/"):
            return self.tv("GET", self.url())
        if self.url().path.startswith("/api/poll/"):
            return self.poll("GET", self.url())
        if self.url().path == "/api/admin/data":
            if not self.admin_ok():
                return self.reply(403, {"error": "Falscher Admin-Link"})
            return self.admin_data()
        if self.url().path != "/api/admin/status":
            return self.reply(404, {"error": "Nicht gefunden"})
        if not self.admin_ok():
            return self.reply(403, {"error": "Falscher Admin-Link"})
        return self.reply(200, {"wartung": os.path.exists(FLAG)})

    def admin_toggle(self, url):
        if not self.admin_ok():
            return self.reply(403, {"error": "Falscher Admin-Link"})
        if parse_qs(url.query).get("an", ["0"])[0] == "1":
            with open(FLAG, "w") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M") + " über Admin-Link\n")
            os.chmod(FLAG, 0o644)
            log_event("sicherheitsmodus", "eingeschaltet", self.dev(), self.ip(), admin=True)
        else:
            if os.path.exists(FLAG):
                log_event("sicherheitsmodus", "ausgeschaltet", self.dev(), self.ip(), admin=True)
            try:
                os.remove(FLAG)
            except FileNotFoundError:
                pass
        return self.reply(200, {"wartung": os.path.exists(FLAG)})

    def do_POST(self):
        url = self.url()
        if url.path.startswith("/api/tv/"):
            return self.tv("POST", url)
        if url.path.startswith("/api/poll/"):
            return self.poll("POST", url)
        if url.path == "/api/live":
            return self.live()
        if url.path == "/api/admin/wartung":
            return self.admin_toggle(url)
        if url.path.startswith("/api/admin/"):
            if not self.admin_ok():
                return self.reply(403, {"error": "Falscher Admin-Link"})
            return self.admin_post(url.path.rsplit("/", 1)[1])
        if url.path != "/api/upload":
            return self.reply(404, {"error": "Nicht gefunden"})
        if not self.authorized():
            time.sleep(1)
            return self.reply(403, {"error": "Falsches Passwort"})
        if blocked(self.dev(), self.ip()):
            return self.reply(403, {"error": "Dein Gerät wurde vom Admin gesperrt"})
        if not STATE["settings"].get("upload", True):
            return self.reply(403, {"error": "Hochladen ist gerade vom Admin deaktiviert"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return self.reply(400, {"error": "Leere Datei"})
        if length > MAX_BYTES:
            return self.reply(413, {"error": "Datei zu groß"})
        data = self.rfile.read(length)
        head = data[:4096].lstrip().lower()
        if not (head.startswith(b"<!doctype html") or head.startswith(b"<html")):
            return self.reply(400, {"error": "Das ist keine HTML-Präsentation (.html)"})

        q = parse_qs(url.query)
        title = (q.get("title", [""])[0].strip() or title_from_html(data) or "Präsentation")[:120]
        items = read_list()
        taken = {i["id"] for i in items}
        base = slugify(title)
        pid, n = base, 2
        while pid in taken:
            pid, n = f"{base}-{n}", n + 1

        write_atomic(os.path.join(DIR, pid + ".html"), data)
        items.insert(0, {"id": pid, "title": title, "date": time.strftime("%Y-%m-%d %H:%M"), "size": length})
        write_list(items)
        log_event("hochgeladen", "„%s“" % title, self.dev(), self.ip())
        return self.reply(200, {"ok": True, "id": pid, "url": f"/p/{pid}.html"})

    def do_DELETE(self):
        url = self.url()
        if url.path != "/api/delete":
            return self.reply(404, {"error": "Nicht gefunden"})
        if not self.authorized():
            time.sleep(1)
            return self.reply(403, {"error": "Falsches Passwort"})
        if blocked(self.dev(), self.ip()):
            return self.reply(403, {"error": "Dein Gerät wurde vom Admin gesperrt"})
        if not STATE["settings"].get("delete", True):
            return self.reply(403, {"error": "Löschen ist gerade vom Admin deaktiviert"})
        pid = parse_qs(url.query).get("id", [""])[0]
        if not ID_RE.match(pid):
            return self.reply(400, {"error": "Ungültige ID"})
        item = next((i for i in read_list() if i["id"] == pid), None)
        if not item:
            return self.reply(404, {"error": "Nicht gefunden"})
        trash_move(item, self.dev(), self.ip())
        return self.reply(200, {"ok": True, "papierkorb": True})

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.headers.get("X-Real-IP", "-"), fmt % args))


def main():
    os.makedirs(DIR, exist_ok=True)
    state_load()
    if not os.path.exists(LIST):
        write_list([])
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True  # wartende Fernseher blockieren das Beenden nicht
    server.serve_forever()


if __name__ == "__main__":
    main()
