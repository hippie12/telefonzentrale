"""Tests für den Anrufmonitor (ohne Netzwerk). Aufruf: python3 tests/test_anrufmonitor.py"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from telefonzentrale import anrufmonitor as am

fehler = 0
def pruefe(name, ist, soll):
    global fehler
    ok = ist == soll
    fehler += not ok
    print(("ok   " if ok else "FEHL ") + name + ("" if ok else f": {ist!r} != {soll!r}"))

pruefe("bereiche", am.bereiche("0-2,10-12, 40"), {0, 1, 2, 10, 11, 12, 40})

def lauf(zeilen):
    gemeldet = []
    m = am.Monitor(gemeldet.append, am.bereiche("0-2,10-19"))
    for z in zeilen:
        m.zeile(z)
    return gemeldet

D = "22.12.26 18:00:00"
pruefe("DECT nimmt an und legt auf", lauf([f"{D};RING;0;0123;0456;SIP0;", f"{D};CONNECT;0;10;0123;", f"{D};DISCONNECT;0;42;"]), ["angenommen", "ende"])
pruefe("Asterisk (IP-Telefon 20) nimmt an → nichts", lauf([f"{D};RING;1;0123;0456;SIP0;", f"{D};CONNECT;1;20;0123;", f"{D};DISCONNECT;1;5;"]), [])
pruefe("Anrufbeantworter (40) → nichts", lauf([f"{D};RING;2;0123;0456;SIP0;", f"{D};CONNECT;2;40;0123;", f"{D};DISCONNECT;2;5;"]), [])
pruefe("niemand nimmt ab → nichts", lauf([f"{D};RING;3;0123;0456;SIP0;", f"{D};DISCONNECT;3;0;"]), [])
pruefe("ausgehender Anruf → nichts", lauf([f"{D};CALL;4;10;0456;0789;SIP0;", f"{D};CONNECT;4;10;0789;", f"{D};DISCONNECT;4;30;"]), [])
pruefe("kaputte Zeilen werden ignoriert", lauf(["", "Unsinn", f"{D};CONNECT;9;x;"]), [])
pruefe("zwei Anrufe gleichzeitig", lauf([f"{D};RING;0;1;2;SIP0;", f"{D};RING;1;3;4;SIP0;", f"{D};CONNECT;1;11;3;",
                                          f"{D};DISCONNECT;0;0;", f"{D};DISCONNECT;1;9;"]), ["angenommen", "ende"])

# Rückfrage von Asterisk („woanders angenommen?“) mit künstlicher Uhr
uhr = [100.0]
m = am.Monitor(lambda e: None, am.bereiche("0-2,10-19"), uhr=lambda: uhr[0])
m.zeile(f"{D};RING;5;01701234567;0456;SIP0;")
m.zeile(f"{D};CONNECT;5;10;01701234567;")
pruefe("woanders: gleiche Nummer", m.woanders("01701234567", warten=0), True)
pruefe("woanders: +49-Schreibweise", m.woanders("+491701234567", warten=0), True)
pruefe("woanders: andere Nummer", m.woanders("01709999999", warten=0), False)
uhr[0] += 61
pruefe("woanders: nach 60 s vergessen", m.woanders("01701234567", warten=0), False)
m.zeile(f"{D};RING;6;;0456;SIP0;")
m.zeile(f"{D};CONNECT;6;11;;")
pruefe("woanders: unterdrückte Nummer", m.woanders("", warten=0), True)
pruefe("gleiche_nummer leer/gesetzt", am.gleiche_nummer("", "0170"), False)

# Rückfrage über HTTP (echter kleiner Server auf einem freien Port)
import urllib.request, urllib.error
import time
m2 = am.Monitor(lambda e: None, am.bereiche("0-2,10-19"))       # echte Uhr
m2.zeile(f"{D};RING;7;;0456;SIP0;")
m2.zeile(f"{D};CONNECT;7;12;;")
srv = am.rueckfrage_starten(m2, port=0)
port = srv.server_address[1]
pruefe("HTTP ja", urllib.request.urlopen(f"http://127.0.0.1:{port}/woanders?nummer=", timeout=5).read(), b"ja")
t0 = time.time()
pruefe("HTTP nein", urllib.request.urlopen(f"http://127.0.0.1:{port}/woanders?nummer=0170", timeout=10).read(), b"nein")
pruefe("HTTP nein wartet ~3 s", 2.5 < time.time() - t0 < 5, True)
try:
    urllib.request.urlopen(f"http://127.0.0.1:{port}/anderes", timeout=5); code = 200
except urllib.error.HTTPError as e:
    code = e.code
pruefe("HTTP falscher Pfad → 404", code, 404)
srv.shutdown()

with tempfile.NamedTemporaryFile("w", delete=False, suffix=".conf") as f:
    f.write("; Kommentar\n[globals](+)\nHA_WEBHOOK=abc\nHA_WEBHOOK_ANRUF=xyz123\n")
pruefe("Kennung lesen", am.webhook_kennung(f.name), "xyz123")
with open(f.name, "w") as g:
    g.write("[globals](+)\nHA_WEBHOOK=abc\n")
pruefe("ohne Kennung", am.webhook_kennung(f.name), None)
os.unlink(f.name)

print("FEHLER:", fehler) if fehler else print("alles in Ordnung")
sys.exit(1 if fehler else 0)
