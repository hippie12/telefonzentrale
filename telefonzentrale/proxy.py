"""Betrieb hinter einem Reverse Proxy auf demselben Rechner (z. B. nginx).

Kommt eine Anfrage von 127.0.0.1/::1, gilt der letzte Eintrag aus
X-Forwarded-For als Adresse des Aufrufers. Von allen anderen Adressen wird
der Kopf ignoriert – wer direkt auf Port 8443 zugreift, kann seine Adresse
also nicht fälschen (wichtig für die Sperre nach Fehlversuchen).
"""
import ipaddress

LOKAL = ("127.0.0.1", "::1")


class NurLokalerProxy:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        if environ.get("REMOTE_ADDR") in LOKAL:
            weitergeleitet = environ.get("HTTP_X_FORWARDED_FOR", "").split(",")[-1].strip()
            try:
                environ["REMOTE_ADDR"] = str(ipaddress.ip_address(weitergeleitet))
            except ValueError:
                pass
        return self.wsgi_app(environ, start_response)
