"""Anrufmonitor der FRITZ!Box mitlesen und Gespräche an FRITZ!Box-Telefonen melden.

Asterisk erfährt nicht, wenn ein Anruf von außen an einem DECT- oder analogen Telefon
der FRITZ!Box angenommen wird – es sieht nur, dass sein eigener paralleler Ruf abbricht.
Die FRITZ!Box meldet das aber über ihren Anrufmonitor (TCP-Port 1012, einmalig am
Telefon mit #96*5* einschalten). Dieser Dienst liest dort mit und schickt an denselben
Home-Assistant-Webhook wie Asterisk (``HA_WEBHOOK_ANRUF`` aus extensions_geheim.conf):

* ``ereignis=angenommen``, wenn ein eingehender Anruf an einem FRITZ!Box-Telefon
  verbunden wird, und
* ``ereignis=ende``, wenn genau dieses Gespräch aufgelegt wird.

Gespräche, die Asterisk selbst annimmt (Nebenstellen, Anrufbeantworter, Sprachmenü),
laufen über ein IP-Telefon der FRITZ!Box und werden hier ignoriert – die meldet Asterisk.

Außerdem beantwortet der Dienst auf http://127.0.0.1:8095/woanders?nummer=… die Frage
von Asterisk nach dem Auflegen, ob der Anruf an einem FRITZ!Box-Telefon angenommen
wurde („ja“/„nein“, wartet dafür bis zu 3 s). Die FRITZ!Box sagt Asterisk das nicht
(Auflege-Ursache 16 wie beim Auflegen des Anrufers). Nur bei „nein“ meldet Asterisk
einen verpassten Anruf.

Rufnummern werden weder übertragen noch protokolliert; für die Rückfrage bleiben sie
höchstens 60 Sekunden im Arbeitsspeicher.

Aufruf: ``python3 -m telefonzentrale.anrufmonitor`` (systemd-Dienst
telefonzentrale-anrufmonitor).
"""
import logging
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
import urllib.request

FRITZBOX = os.environ.get("TZ_FRITZBOX", "192.168.178.1")
PORT = int(os.environ.get("TZ_ANRUFMONITOR_PORT", "1012"))
GEHEIM = os.environ.get("TZ_EXTENSIONS_GEHEIM", "/etc/asterisk/extensions_geheim.conf")
HA = os.environ.get("TZ_HA", "http://192.168.178.175:8123")
# Nebenstellen der FRITZ!Box, die als „angenommen“ zählen: 0–2 = FON 1–3, 10–19 = DECT.
# 20–29 sind IP-Telefone (darunter Asterisk), ab 40 Anrufbeantworter.
NEBENSTELLEN = os.environ.get("TZ_ANRUFMONITOR_NEBENSTELLEN", "0-2,10-19")
RUECKFRAGE_PORT = int(os.environ.get("TZ_ANRUFMONITOR_RUECKFRAGE", "8095"))   # nur 127.0.0.1
MERKEN = 60          # Sekunden, die ein angenommener Anruf für die Rückfrage gemerkt wird

log = logging.getLogger("anrufmonitor")


def bereiche(text):
    """'0-2,10-19' → {0, 1, 2, 10, …, 19}"""
    erg = set()
    for teil in text.split(","):
        teil = teil.strip()
        if not teil:
            continue
        a, _, b = teil.partition("-")
        erg.update(range(int(a), int(b or a) + 1))
    return erg


def webhook_kennung(pfad=GEHEIM):
    """HA_WEBHOOK_ANRUF aus extensions_geheim.conf (oder None)."""
    try:
        with open(pfad, encoding="utf-8") as f:
            for zeile in f:
                m = re.match(r"\s*HA_WEBHOOK_ANRUF\s*=\s*(\S+)", zeile)
                if m:
                    return m.group(1)
    except OSError as e:
        log.error("Kann %s nicht lesen: %s", pfad, e)
    return None


class Monitor:
    """Zustandsautomat über die Zeilen des Anrufmonitors.

    Zeilenformat (AVM):
      Datum;RING;ID;Anrufer;Angerufen;Leitung;
      Datum;CALL;ID;Nebenstelle;Eigene;Ziel;Leitung;
      Datum;CONNECT;ID;Nebenstelle;Nummer;
      Datum;DISCONNECT;ID;Dauer;
    """

    def __init__(self, melden, nebenstellen, uhr=time.monotonic):
        self.melden = melden
        self.nebenstellen = nebenstellen
        self.uhr = uhr
        self.eingehend = {}         # ID → Rufnummer eingehender Anrufe, die gerade klingeln
        self.gespraech = set()      # IDs, für die „angenommen“ gemeldet wurde
        self.angenommen = []        # (Zeit, Rufnummer) – für die Rückfrage von Asterisk
        self.bedingung = threading.Condition()

    def zeile(self, text):
        f = text.strip().split(";")
        if len(f) < 3:
            return
        art, kid = f[1], f[2]
        if art == "RING":
            self.eingehend[kid] = f[3] if len(f) > 3 else ""
        elif art == "CONNECT" and kid in self.eingehend:
            nummer = self.eingehend.pop(kid)
            try:
                neben = int(f[3])
            except (IndexError, ValueError):
                return
            if neben in self.nebenstellen:
                self.gespraech.add(kid)
                with self.bedingung:
                    jetzt = self.uhr()
                    self.angenommen = [(t, n) for t, n in self.angenommen if jetzt - t < MERKEN]
                    self.angenommen.append((jetzt, nummer))
                    self.bedingung.notify_all()
                self.melden("angenommen")
        elif art == "DISCONNECT":
            self.eingehend.pop(kid, None)
            if kid in self.gespraech:
                self.gespraech.discard(kid)
                self.melden("ende")

    def woanders(self, nummer, warten=3.0):
        """Wurde ein Anruf von ``nummer`` in der letzten Minute an einem FRITZ!Box-Telefon
        angenommen? Wartet bis zu ``warten`` Sekunden auf die Meldung der FRITZ!Box."""
        ende = self.uhr() + warten
        with self.bedingung:
            while True:
                jetzt = self.uhr()
                if any(jetzt - t < MERKEN and gleiche_nummer(n, nummer) for t, n in self.angenommen):
                    return True
                if jetzt >= ende:
                    return False
                self.bedingung.wait(min(0.2, ende - jetzt))


def gleiche_nummer(a, b):
    """Vergleicht Rufnummern unabhängig von +49/0: die letzten 8 Ziffern."""
    a, b = re.sub(r"\D", "", a or ""), re.sub(r"\D", "", b or "")
    if not a or not b:
        return a == b                      # unterdrückte Nummer ↔ unterdrückte Nummer
    return a[-8:] == b[-8:]


def rueckfrage_starten(monitor, port=RUECKFRAGE_PORT):
    """Kleiner HTTP-Dienst nur auf 127.0.0.1 für Asterisk: /woanders?nummer=…"""
    class Anfrage(BaseHTTPRequestHandler):
        def do_GET(self):
            teile = urllib.parse.urlsplit(self.path)
            if teile.path != "/woanders":
                self.send_error(404)
                return
            nummer = urllib.parse.parse_qs(teile.query).get("nummer", [""])[0]
            antwort = b"ja" if monitor.woanders(nummer) else b"nein"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(antwort)))
            self.end_headers()
            self.wfile.write(antwort)

        def log_message(self, *args):    # keine Rufnummern ins Protokoll
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Anfrage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def sender(kennung):
    url = f"{HA}/api/webhook/{urllib.parse.quote(kennung, safe='')}"

    def melden(ereignis):
        daten = urllib.parse.urlencode({"ereignis": ereignis}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(url, data=daten, method="POST"), timeout=3).close()
            log.info("gemeldet: %s", ereignis)
        except OSError as e:
            log.warning("Home Assistant nicht erreichbar (%s): %s", ereignis, e)
    return melden


def lauschen(monitor):
    """Verbindet sich mit dem Anrufmonitor und liest, bis die Verbindung abbricht."""
    with socket.create_connection((FRITZBOX, PORT), timeout=10) as s:
        s.settimeout(None)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        log.info("verbunden mit dem Anrufmonitor %s:%s", FRITZBOX, PORT)
        rest = b""
        while True:
            daten = s.recv(4096)
            if not daten:
                raise ConnectionError("Verbindung von der FRITZ!Box geschlossen")
            rest += daten
            while b"\n" in rest:
                z, rest = rest.split(b"\n", 1)
                monitor.zeile(z.decode("utf-8", "replace"))


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    kennung = webhook_kennung()
    if not kennung:
        log.info("HA_WEBHOOK_ANRUF ist nicht gesetzt – nichts zu tun.")
        return 0
    monitor = Monitor(sender(kennung), bereiche(NEBENSTELLEN))
    rueckfrage_starten(monitor)
    warten = 5
    while True:
        beginn = time.monotonic()
        try:
            lauschen(monitor)
        except OSError as e:
            if time.monotonic() - beginn > 60:
                warten = 5                     # lief eine Weile – also gleich wieder versuchen
            log.warning("Anrufmonitor: %s – neuer Versuch in %s s "
                        "(ist er eingeschaltet? Am Telefon #96*5* wählen)", e, warten)
        monitor.eingehend.clear()
        time.sleep(warten)
        warten = min(warten * 2, 300)


if __name__ == "__main__":
    sys.exit(main())
