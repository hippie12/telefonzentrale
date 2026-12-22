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
Rufnummern werden weder übertragen noch protokolliert.

Aufruf: ``python3 -m telefonzentrale.anrufmonitor`` (systemd-Dienst
telefonzentrale-anrufmonitor).
"""
import logging
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

FRITZBOX = os.environ.get("TZ_FRITZBOX", "192.168.178.1")
PORT = int(os.environ.get("TZ_ANRUFMONITOR_PORT", "1012"))
GEHEIM = os.environ.get("TZ_EXTENSIONS_GEHEIM", "/etc/asterisk/extensions_geheim.conf")
HA = os.environ.get("TZ_HA", "http://192.168.178.175:8123")
# Nebenstellen der FRITZ!Box, die als „angenommen“ zählen: 0–2 = FON 1–3, 10–19 = DECT.
# 20–29 sind IP-Telefone (darunter Asterisk), ab 40 Anrufbeantworter.
NEBENSTELLEN = os.environ.get("TZ_ANRUFMONITOR_NEBENSTELLEN", "0-2,10-19")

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

    def __init__(self, melden, nebenstellen):
        self.melden = melden
        self.nebenstellen = nebenstellen
        self.eingehend = set()      # IDs eingehender Anrufe, die gerade klingeln
        self.gespraech = set()      # IDs, für die „angenommen“ gemeldet wurde

    def zeile(self, text):
        f = text.strip().split(";")
        if len(f) < 3:
            return
        art, kid = f[1], f[2]
        if art == "RING":
            self.eingehend.add(kid)
        elif art == "CONNECT" and kid in self.eingehend:
            self.eingehend.discard(kid)
            try:
                neben = int(f[3])
            except (IndexError, ValueError):
                return
            if neben in self.nebenstellen:
                self.gespraech.add(kid)
                self.melden("angenommen")
        elif art == "DISCONNECT":
            self.eingehend.discard(kid)
            if kid in self.gespraech:
                self.gespraech.discard(kid)
                self.melden("ende")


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
