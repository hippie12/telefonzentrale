"""Kleiner Client für das Asterisk Manager Interface (nur über 127.0.0.1)."""
import itertools
import socket

_zaehler = itertools.count(1)


class AmiFehler(Exception):
    pass


def _lies_geheimnis(pfad):
    werte = {}
    with open(pfad, encoding="utf-8") as f:
        for zeile in f:
            if "=" in zeile and not zeile.lstrip().startswith(";"):
                k, v = zeile.split("=", 1)
                werte[k.strip()] = v.strip()
    return werte


class Ami:
    def __init__(self, geheimnis_datei, host="127.0.0.1", port=5038, zeitlimit=5):
        g = _lies_geheimnis(geheimnis_datei)
        self.benutzer, self.passwort = g["benutzer"], g["passwort"]
        self.host, self.port, self.zeitlimit = host, port, zeitlimit
        self.sock, self.puffer = None, b""

    # -- Verbindung ---------------------------------------------------
    def __enter__(self):
        self.sock = socket.create_connection((self.host, self.port), self.zeitlimit)
        self.sock.settimeout(self.zeitlimit)
        self._zeile()  # Begrüßung
        a = self.aktion("Login", Username=self.benutzer, Secret=self.passwort, Events="off")
        if a.get("Response") != "Success":
            raise AmiFehler("Anmeldung am Asterisk-Manager fehlgeschlagen")
        return self

    def __exit__(self, *_):
        try:
            self._senden("Logoff")
        except OSError:
            pass
        self.sock.close()

    def _zeile(self):
        while b"\r\n" not in self.puffer:
            d = self.sock.recv(65536)
            if not d:
                raise AmiFehler("Verbindung zu Asterisk getrennt")
            self.puffer += d
        z, self.puffer = self.puffer.split(b"\r\n", 1)
        return z.decode("utf-8", "replace")

    def _nachricht(self):
        werte, ausgabe = {}, []
        while True:
            z = self._zeile()
            if z == "":
                if werte or ausgabe:
                    break
                continue
            k, _, v = z.partition(": ")
            if k == "Output":
                ausgabe.append(v)
            else:
                werte[k] = v
        if ausgabe:
            werte["Output"] = ausgabe
        return werte

    def _senden(self, aktion, **felder):
        aid = str(next(_zaehler))
        teile = [f"Action: {aktion}", f"ActionID: {aid}"]
        for k, v in felder.items():
            v = str(v)
            if "\r" in v or "\n" in v:
                raise AmiFehler("Ungültiges Zeichen im Wert")
            teile.append(f"{k}: {v}")
        self.sock.sendall(("\r\n".join(teile) + "\r\n\r\n").encode("utf-8"))
        return aid

    # -- Aktionen -----------------------------------------------------
    def aktion(self, aktion, **felder):
        aid = self._senden(aktion, **felder)
        while True:
            n = self._nachricht()
            if n.get("ActionID") == aid and "Response" in n:
                return n

    def liste(self, aktion, **felder):
        """Aktionen, die eine Folge von Ereignissen liefern (EventList)."""
        aid = self._senden(aktion, **felder)
        ereignisse, antwort = [], None
        while True:
            n = self._nachricht()
            if n.get("ActionID") != aid:
                continue
            if "Response" in n:
                antwort = n
                if n.get("Response") != "Success" or n.get("EventList") != "start":
                    return ereignisse
                continue
            if n.get("EventList") == "Complete":
                return ereignisse
            ereignisse.append(n)

    def befehl(self, befehl):
        a = self.aktion("Command", Command=befehl)
        return a.get("Output", [])

    # -- Datenbank (astdb) ---------------------------------------------
    def db_setzen(self, familie, schluessel, wert):
        return self.aktion("DBPut", Family=familie, Key=schluessel, Val=wert).get("Response") == "Success"

    def db_loeschen(self, familie, schluessel):
        self.aktion("DBDel", Family=familie, Key=schluessel)

    def db_familie(self, familie):
        """Alle Einträge einer Familie als dict."""
        werte = {}
        for z in self.befehl(f"database show {familie}"):
            if z.startswith(f"/{familie}/") and " : " in z:
                k, v = z.split(" : ", 1)
                werte[k[len(familie) + 2:].strip()] = v.strip()
        return werte
