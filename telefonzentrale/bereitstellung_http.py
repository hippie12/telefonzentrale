"""Unverschlüsselte Fernkonfiguration und CardDAV im Heimnetz (Port 8080).

Eigener, winziger Dienst: kennt nur /bereitstellung/<token> und /carddav/ und antwortet nur,
wenn „unverschlüsselt erlauben“ in der Weboberfläche eingeschaltet ist.
"""
from flask import Flask, Response, request

from . import bereitstellung as bs
from . import carddav
from .app import KONFIG, _carddav_quelle

app = Flask(__name__)
app.register_blueprint(carddav.blueprint(KONFIG["server_ip"], _carddav_quelle,
                                         erlaubt=lambda: bs.stand()["http_erlaubt"], verschluesselt=False))


@app.get("/bereitstellung/<token>")
def abrufen(token):
    if not bs.stand()["http_erlaubt"]:
        return Response("Unverschlüsselte Bereitstellung ist ausgeschaltet.\n", 403, mimetype="text/plain")
    status, inhalt = bs.antwort(token, request.remote_addr, "http", KONFIG["server_ip"])
    return Response(inhalt, status, mimetype="application/xml" if status == 200 else "text/plain",
                    headers={"Cache-Control": "no-store"})


@app.get("/bereitstellung/<token>/kontakte.vcf")
def kontakte(token):
    if not bs.stand()["http_erlaubt"]:
        return Response("Unverschlüsselte Bereitstellung ist ausgeschaltet.\n", 403, mimetype="text/plain")
    status, inhalt = bs.kontakte(token, request.remote_addr, "http", KONFIG["server_ip"], _carddav_quelle)
    return Response(inhalt, status, mimetype="text/vcard" if status == 200 else "text/plain",
                    headers={"Cache-Control": "no-store"})


@app.errorhandler(404)
def nicht_da(_):
    return Response("Nicht gefunden\n", 404, mimetype="text/plain")
