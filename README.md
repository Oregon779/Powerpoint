# Präsentations-Website

Eine kleine Website für ein paar Leute: Claude baut eine Präsentation als HTML-Datei,
du lädst sie auf der Website hoch, und alle können sie dort öffnen und vorführen
(Vollbild, Antippen für weiter/zurück, per AirPlay auf den Fernseher).

```
web/index.html               Startseite: Liste, Upload, Löschen, AirPlay-Anleitung
web/play.html                Player: zeigt jede hochgeladene Präsentation als 16:9-Bühne, exakt mittig;
                             übernimmt Tippen/Wischen selbst (ein Tipp = eine Folie), keine Leiste;
                             2× Ecke oben links = Schließen
web/tv.html                  TV-Modus: läuft im Browser des Fernsehers (/tv), Steuerung per TV-Fernbedienung oder Handy
web/fernbedienung.html       Handy als Fernbedienung für den TV-Modus (/fernbedienung, Verbindung per QR-Code)
web/qrcode.js                QR-Code-Erzeugung (qrcode-generator 1.4.4, MIT, Kazuhiko Arase)
web/wartung.html             Hinweisseite im Sicherheitsmodus
web/admin.html               geheime Admin-Zentrale: Sicherheitsmodus, Live-Besucher, Sperren, Präsentationen, Protokoll
web/umfragen.html            Live-Umfragen und Quizze erstellen und steuern (/umfragen)
web/abstimmen.html           Abstimm-Seite fürs Publikum (/abstimmen, per QR-Code)
web/umfrage-live.html        Großbild einer Umfrage mit Live-Balken (Beamer/Fernseher, auch im TV-Modus)
web/poll-kit.js              gemeinsame Bausteine der Umfrage-Seiten
web/live.js                  Lebenszeichen jeder Seite (alle 10 s): Besucherliste, Sperrseite, Admin-Nachrichten, Neuladen
deploy/praes-wartung         Befehl zum Schalten des Sicherheitsmodus (landet in /usr/local/bin)
web/deck-tools.js            blendet eingebaute Bedienleisten hochgeladener Dateien aus, findet die Folie
server/upload_server.py      Upload-Dienst (nur Python-Standardbibliothek), läuft hinter nginx
deploy/install.sh            Einrichtung auf dem VPS
deploy/nginx-praesentationen.conf, deploy/praesentationen.service
praesentationen/neuseeland.html   Beispiel-Präsentation (wird beim ersten Install angelegt)
quelle-neuseeland/           Quellcode der Neuseeland-Präsentation (gen.js, template.html, ...)
CLAUDE-PROMPT.md             Vorlage, um bei Claude neue Präsentationen zu bestellen
```

## Einrichten (Debian/Ubuntu-VPS)

```bash
git clone -b claude/beautiful-sagan-hqqclj https://github.com/oregon779/powerpoint.git && cd powerpoint
sudo bash deploy/install.sh powerpoint.stoneuniverse.de [E-MAIL]
```

Danach läuft die Seite unter `https://powerpoint.stoneuniverse.de/`. Statt der Domain geht
auch die IP (dann nur http). Die E-Mail ist optional; Let's Encrypt warnt darüber, bevor
ein Zertifikat abläuft (certbot erneuert es aber ohnehin automatisch). Das Skript

- installiert nginx, falls es fehlt,
- legt `/var/www/praesentationen` und den Dienst `praesentationen` an,
- legt eine **eigene** nginx-Datei `praesentationen` an (bestehende Seiten bleiben unverändert;
  bricht ab, falls schon eine andere Seite dieselbe IP als `server_name` nutzt),
- öffnet Port 80 und 443 in ufw, falls ufw aktiv ist,
- holt bei einer Domain mit certbot ein kostenloses HTTPS-Zertifikat und leitet http auf https um,
- testet die Seite mit curl.

Es gibt kein Passwort: Jeder mit dem Link kann ansehen, hochladen und löschen.
Passwort wieder einschalten: in `/etc/praesentationen.env` die Zeile `PRAES_PASSWORD=...` eintragen,
dann `sudo systemctl restart praesentationen` (die Startseite fragt dann aber noch nicht danach).

## Admin-Zentrale

Über den geheimen Admin-Link (`sudo praes-wartung link`):

- **Sicherheitsmodus** an/aus (wie bisher, wirkt live).
- **Besucher:** wer gerade welche Seite offen hat (Gerät, Browser, IP, Seite, seit wann). Geräte lassen sich
  benennen, einzeln anschreiben, neu laden oder **sperren** (per Gerät oder per IP; eine IP-Sperre trifft das
  ganze WLAN). Gesperrte sehen sofort eine Sperrseite und können nichts hochladen oder löschen.
- **Präsentationen:** umbenennen, löschen, Aufrufzahlen.
- **Rechte:** Schalter, ob Besucher hochladen bzw. löschen dürfen.
- **Nachricht an alle** als Banner, **alle Seiten neu laden**, **Protokoll** aller Änderungen.

Geräte werden über eine zufällige Kennung im Browser erkannt (keine Konten). Wer seine Browserdaten löscht,
erscheint als neues Gerät; gegen technisch Versierte hilft eher die IP-Sperre. Der Zustand (Sperren,
Gerätenamen, Protokoll) liegt in `/var/lib/praesentationen/admin.json`, die Besucherliste nur im Speicher.

## Live-Umfragen

Unter `/umfragen` eine Umfrage oder ein Quiz (mit richtiger Antwort) erstellen. Jede Umfrage hat einen
4-stelligen Code. Das Publikum stimmt unter `/abstimmen` ab (QR-Code im Großbild), eine Stimme pro Gerät,
änderbar solange offen. Das Großbild (`/umfrage-live?c=CODE`) zeigt die Balken live; beim Quiz bleiben die
Zahlen bis zum Auflösen verborgen. Auf dem Fernseher: „Auf Fernseher“ auf der Umfragen-Seite oder
„Live-Umfrage zeigen“ in der Handy-Fernbedienung. Steuern (Start, Beenden, Auflösen) kann nur, wer die
Umfrage erstellt hat (Schlüssel im Browser) oder der Admin. Umfragen werden nach 7 Tagen gelöscht.

## Papierkorb

Gelöschte Präsentationen (von Besuchern oder im Admin-Panel) landen 7 Tage im Papierkorb
(`/var/lib/praesentationen/papierkorb`) und lassen sich im Admin-Panel wiederherstellen oder endgültig löschen.

## TV-Modus

Auf dem Fernseher (TV-Browser oder Laptop per HDMI) `https://<domain>/tv` öffnen. Dort stehen alle
Präsentationen, ein QR-Code und ein 4-stelliger Code. Den QR-Code mit dem Handy scannen: das Handy wird
zur Fernbedienung (Präsentation wählen, Weiter/Zurück, Übersicht). Alternativ mit den Pfeiltasten und OK
der TV-Fernbedienung bedienen, die Zurück-Taste führt zur Übersicht. Die Befehle laufen über den
Upload-Dienst (Long-Polling, nur im Speicher, ohne Datenbank).

## Sicherheitsmodus

Im Sicherheitsmodus sehen alle Besucher nur einen Hinweis („Die Webseite wurde wegen technischen
Schwierigkeiten in einen Sicherheitsmodus gestellt. Bitte kontaktieren Sie einen Admin dieser
Webseite.“). Präsentationen, Upload und Löschen sind gesperrt (HTTP 503).

```bash
sudo praes-wartung an          # einschalten
sudo praes-wartung aus         # ausschalten
sudo praes-wartung status      # Zustand anzeigen
sudo praes-wartung link        # geheimen Admin-Link fürs Handy anzeigen
sudo praes-wartung neuer-link  # neuen Link erzeugen, der alte wird ungültig
```

Der Admin-Link (`/admin.html#k=…`) öffnet eine Seite mit An/Aus-Schalter. Wer ihn kennt, kann den
Modus schalten, also geheim halten. Der Schlüssel steht in `/etc/praesentationen.env` und bleibt bei
erneuter Installation erhalten.

## Hinweis

Mit Domain läuft die Seite nur über https; wer http aufruft, wird automatisch umgeleitet.
Port 80 bleibt dafür und für die automatische Zertifikats-Verlängerung offen.
Der DNS-A-Eintrag der Domain muss auf den VPS zeigen, sonst bricht das Skript beim
Zertifikat mit einer Fehlermeldung ab.
