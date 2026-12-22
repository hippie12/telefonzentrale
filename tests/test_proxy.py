"""Test: Adresse des Aufrufers hinter einem lokalen Reverse Proxy.

Aufruf (im Projektordner):  python3 tests/test_proxy.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from flask import Flask, request  # noqa: E402
from telefonzentrale.proxy import NurLokalerProxy  # noqa: E402

app = Flask(__name__)
app.wsgi_app = NurLokalerProxy(app.wsgi_app)


@app.route("/ip")
def ip():
    return request.remote_addr


c = app.test_client()


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


def abruf(von, xff=None):
    kopf = {"X-Forwarded-For": xff} if xff is not None else {}
    return c.get("/ip", headers=kopf, environ_base={"REMOTE_ADDR": von}).get_data(as_text=True)


pruef("Proxy auf 127.0.0.1 → Adresse aus X-Forwarded-For", abruf("127.0.0.1", "192.168.178.190") == "192.168.178.190")
pruef("Proxy auf ::1 → Adresse aus X-Forwarded-For", abruf("::1", "192.168.178.190") == "192.168.178.190")
pruef("mehrere Einträge → der letzte (vom Proxy gesetzt) zählt", abruf("127.0.0.1", "1.2.3.4, 192.168.178.20") == "192.168.178.20")
pruef("direkter Zugriff: X-Forwarded-For wird ignoriert", abruf("192.168.178.50", "127.0.0.1") == "192.168.178.50")
pruef("Proxy ohne Kopf → bleibt 127.0.0.1", abruf("127.0.0.1") == "127.0.0.1")
pruef("Unsinn im Kopf → bleibt 127.0.0.1", abruf("127.0.0.1", "kein-ip<script>") == "127.0.0.1")
print("Alle Proxy-Tests bestanden.")
