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


# ---------- TV-Modus: Räume im Speicher ----------
CODE_RE = re.compile(r"^[0-9]{4}$")
TV_CMDS = {"next", "prev", "open", "home"}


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
            if cmd not in TV_CMDS or (cmd == "open" and not ID_RE.match(str(d.get("id") or ""))):
                return self.reply(400, {"error": "Unbekannter Befehl"})
            room.push({"cmd": cmd, "id": d.get("id") if cmd == "open" else None})
            return self.reply(200, {"ok": True, "online": time.time() - room.tv_seen < 40})
        return self.reply(404, {"error": "Nicht gefunden"})

    def do_GET(self):
        if self.url().path.startswith("/api/tv/"):
            return self.tv("GET", self.url())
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
        else:
            try:
                os.remove(FLAG)
            except FileNotFoundError:
                pass
        return self.reply(200, {"wartung": os.path.exists(FLAG)})

    def do_POST(self):
        url = self.url()
        if url.path.startswith("/api/tv/"):
            return self.tv("POST", url)
        if url.path == "/api/admin/wartung":
            return self.admin_toggle(url)
        if url.path != "/api/upload":
            return self.reply(404, {"error": "Nicht gefunden"})
        if not self.authorized():
            time.sleep(1)
            return self.reply(403, {"error": "Falsches Passwort"})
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
        return self.reply(200, {"ok": True, "id": pid, "url": f"/p/{pid}.html"})

    def do_DELETE(self):
        url = self.url()
        if url.path != "/api/delete":
            return self.reply(404, {"error": "Nicht gefunden"})
        if not self.authorized():
            time.sleep(1)
            return self.reply(403, {"error": "Falsches Passwort"})
        pid = parse_qs(url.query).get("id", [""])[0]
        if not ID_RE.match(pid):
            return self.reply(400, {"error": "Ungültige ID"})
        items = read_list()
        if pid not in {i["id"] for i in items}:
            return self.reply(404, {"error": "Nicht gefunden"})
        try:
            os.remove(os.path.join(DIR, pid + ".html"))
        except FileNotFoundError:
            pass
        write_list([i for i in items if i["id"] != pid])
        return self.reply(200, {"ok": True})

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.headers.get("X-Real-IP", "-"), fmt % args))


def main():
    os.makedirs(DIR, exist_ok=True)
    if not os.path.exists(LIST):
        write_list([])
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True  # wartende Fernseher blockieren das Beenden nicht
    server.serve_forever()


if __name__ == "__main__":
    main()
