"""Weboberfläche der Telefonzentrale."""
import functools
import base64
import hmac
import io
import json
import os
import re
import secrets
import signal
import sys
import subprocess
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash

from . import __version__
from . import fritz_telefonbuch as ft
from . import kontakte as kt
from . import ldap_verzeichnis as lv
from . import bereitstellung as bs
from . import speicher as sp
from . import systemlast as sl
from .ami import Ami, AmiFehler
from .proxy import NurLokalerProxy

KONFIG = {
    "ami_geheimnis": os.environ.get("TZ_AMI", "/etc/telefonzentrale/ami.conf"),
    "admin_hash": os.environ.get("TZ_ADMIN", "/etc/telefonzentrale/admin.hash"),
    "schluessel": os.environ.get("TZ_SCHLUESSEL", "/var/lib/telefonzentrale/sitzungsschluessel"),
    "server_ip": os.environ.get("TZ_SERVER", "192.168.178.155"),
}
LEERLAUF = timedelta(minutes=30)
HOECHSTENS = timedelta(hours=8)

app = Flask(__name__, template_folder="vorlagen", static_folder="statisch")
app.wsgi_app = NurLokalerProxy(app.wsgi_app)


def _schluessel():
    p = KONFIG["schluessel"]
    if not os.path.exists(p):
        with open(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(secrets.token_bytes(32))
    with open(p, "rb") as f:
        return f.read()


app.config.update(
    SECRET_KEY=_schluessel(),
    SESSION_COOKIE_NAME="__Host-telefonzentrale",
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    MAX_CONTENT_LENGTH=1024 * 1024,
)


def ami():
    return Ami(KONFIG["ami_geheimnis"])


# ---------------------------------------------------------------------
# Anmeldung, Sitzung, Schutz
# ---------------------------------------------------------------------
_fehlversuche = {}


def _gesperrt(ip):
    v = [t for t in _fehlversuche.get(ip, []) if t > time.time() - 600]
    _fehlversuche[ip] = v
    return len(v) >= 5


@app.before_request
def vorher():
    g.nonce = secrets.token_urlsafe(12)
    if request.endpoint in ("anmelden", "static", "bereitstellung_abrufen", "bereitstellung_kontakte") or request.blueprint == "carddav":
        return
    jetzt = datetime.now().timestamp()
    if not session.get("angemeldet"):
        return redirect(url_for("anmelden", weiter=request.path))
    if jetzt - session.get("seit", 0) > HOECHSTENS.total_seconds() or \
            jetzt - session.get("zuletzt", 0) > LEERLAUF.total_seconds():
        session.clear()
        flash("Sitzung abgelaufen. Bitte neu anmelden.")
        return redirect(url_for("anmelden"))
    session["zuletzt"] = jetzt
    if request.method == "POST":
        token = request.form.get("csrf", "")
        if not hmac.compare_digest(token, session.get("csrf", "-")):
            abort(400, "Formular abgelaufen. Bitte Seite neu laden.")


@app.after_request
def kopfzeilen(antwort):
    antwort.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
    antwort.headers["X-Content-Type-Options"] = "nosniff"
    antwort.headers["Referrer-Policy"] = "same-origin"
    antwort.headers["X-Frame-Options"] = "DENY"
    antwort.headers["Cache-Control"] = "no-store"
    return antwort


@app.context_processor
def fuer_vorlagen():
    return {"csrf": session.get("csrf", ""), "server_ip": KONFIG["server_ip"], "jetzt": datetime.now()}


@app.route("/anmelden", methods=["GET", "POST"])
def anmelden():
    fehler = None
    if request.method == "POST":
        ip = request.remote_addr or "?"
        if _gesperrt(ip):
            fehler = "Zu viele Fehlversuche. Bitte 10 Minuten warten."
        else:
            try:
                with open(KONFIG["admin_hash"], encoding="utf-8") as f:
                    h = f.read().strip()
            except FileNotFoundError:
                h = ""
            if h and check_password_hash(h, request.form.get("passwort", "")):
                session.clear()
                t = datetime.now().timestamp()
                session.update(angemeldet=True, seit=t, zuletzt=t, csrf=secrets.token_urlsafe(24))
                weiter = request.args.get("weiter", "/")
                if not re.fullmatch(r"/[A-Za-z0-9/_\-]*", weiter) or weiter.startswith("//"):
                    weiter = "/"
                return redirect(weiter)
            _fehlversuche.setdefault(ip, []).append(time.time())
            time.sleep(1)
            fehler = "Passwort falsch." if h else "Es ist noch kein Passwort gesetzt (siehe Anleitung: sudo telefonzentrale-passwort)."
    return render_template("anmelden.html", fehler=fehler)


@app.post("/abmelden")
def abmelden():
    session.clear()
    return redirect(url_for("anmelden"))


def fehler_anzeigen(f):
    @functools.wraps(f)
    def huelle(*a, **k):
        try:
            return f(*a, **k)
        except sp.Eingabefehler as e:
            flash(str(e), "fehler")
            return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else "/")
        except (AmiFehler, OSError) as e:
            return render_template("fehler.html", meldung=f"Asterisk ist nicht erreichbar oder hat abgelehnt: {e}"), 503
    return huelle


def uebernehmen(d, meldung):
    sp.speichern(d)
    sp.erzeugen(d)
    with ami() as a:
        sp.neu_laden(a)
    flash(meldung)


# ---------------------------------------------------------------------
# Übersicht
# ---------------------------------------------------------------------
def _kontakte(a):
    erg = {}
    for e in a.liste("PJSIPShowContacts"):
        if e.get("Event") != "ContactList":
            continue
        # Asterisk 22 liefert ObjectName „11;@<hash>“ (ältere: „11/sip:…“) und kein Aor-Feld
        aor = e.get("Aor") or e.get("Endpoint") or re.split(r"[/;]", e.get("ObjectName", ""))[0]
        uri = e.get("Uri", "")
        ip = re.search(r"@([\d.]+)", uri)
        erg.setdefault(aor, []).append({
            "status": e.get("Status", ""), "geraet": e.get("UserAgent", ""),
            "ip": ip.group(1) if ip else "", "rtt": e.get("RoundtripUsec", "")})
    return erg


@app.get("/")
@fehler_anzeigen
def uebersicht():
    d = sp.laden()
    with ami() as a:
        status = a.aktion("CoreStatus")
        einst = a.aktion("CoreSettings")
        kontakte = _kontakte(a)
        regs = a.liste("PJSIPShowRegistrationsOutbound")
        kanaele = a.liste("CoreShowChannels")
        nacht = "nacht" in a.db_familie("cfg")
        dnd, cf = a.db_familie("dnd"), a.db_familie("cf")
    amt = [{"name": r.get("ObjectName"), "status": r.get("Status", "?")} for r in regs
           if r.get("Event") == "OutboundRegistrationDetail"]
    gespraeche = {}
    for k in kanaele:
        lid = k.get("Linkedid") or k.get("Uniqueid")
        gespraeche.setdefault(lid, []).append(k)
    online = sum(1 for nr in d["nebenstellen"] if any(c["status"] != "Unreachable" for c in kontakte.get(nr, [])))
    heute = datetime.now().date()
    liste = sp.anrufliste(500)
    verpasst = [x for x in liste if x["richtung"] == "ein" and x["zeit"] and x["zeit"].date() == heute and x["status"] != "ANSWER" and x["status"] != "GESPERRT"]
    neue = {nr: sum(1 for m in sp.nachrichten(nr) if m["ordner"] == "INBOX") for nr in d["nebenstellen"] if d["nebenstellen"][nr].get("mailbox", True)}
    return render_template("uebersicht.html", d=d, version=einst.get("AsteriskVersion", "?"),
                           seit=f"{status.get('CoreStartupDate', '')} {status.get('CoreStartupTime', '')}",
                           amt=amt, online=online, gespraeche=list(gespraeche.values()), nacht=nacht,
                           verpasst=verpasst[:10], neue=neue, dnd=dnd, cf=cf, kontakte=kontakte,
                           letzte=liste[:8])


@app.post("/nacht")
@fehler_anzeigen
def nacht_umschalten():
    with ami() as a:
        if request.form.get("an") == "1":
            a.db_setzen("cfg", "nacht", "1")
            flash("Nachtschaltung ist eingeschaltet: Anrufe von außen gehen direkt auf den Anrufbeantworter.")
        else:
            a.db_loeschen("cfg", "nacht")
            flash("Nachtschaltung ist ausgeschaltet.")
    return redirect(request.form.get("zurueck") if request.form.get("zurueck") in ("/", "/verteilung") else "/")


# ---------------------------------------------------------------------
# Nebenstellen
# ---------------------------------------------------------------------
@app.get("/nebenstellen")
@fehler_anzeigen
def nebenstellen():
    d = sp.laden()
    with ami() as a:
        kontakte = _kontakte(a)
        dnd, cf = a.db_familie("dnd"), a.db_familie("cf")
    frei = [str(n) for n in range(10, 70) if str(n) not in d["nebenstellen"] and str(n) not in sp.RESERVIERT]
    return render_template("nebenstellen.html", d=d, kontakte=kontakte, dnd=dnd, cf=cf, frei=frei[:20])


@app.post("/nebenstellen/neu")
@fehler_anzeigen
def nebenstelle_neu():
    d = sp.laden()
    nr = request.form.get("nr", "").strip()
    if not sp.NEBENSTELLE.fullmatch(nr) or nr in sp.RESERVIERT:
        raise sp.Eingabefehler("Nebenstellen sind zweistellig von 10 bis 69.")
    if nr in d["nebenstellen"]:
        raise sp.Eingabefehler(f"Die Nebenstelle {nr} gibt es schon.")
    d["nebenstellen"][nr] = {"name": sp.sauberer_name(request.form.get("name")) or f"Nebenstelle {nr}",
                             "passwort": sp.neues_passwort(), "pin_start": sp.neue_pin(),
                             "mailbox": True, "max_geraete": 3}
    uebernehmen(d, f"Nebenstelle {nr} ist angelegt. Die Zugangsdaten stehen unten.")
    return redirect(url_for("zugang", nr=nr))


def _nr_pruefen(d, nr):
    if nr not in d["nebenstellen"]:
        abort(404)


@app.route("/nebenstellen/<nr>", methods=["GET", "POST"])
@fehler_anzeigen
def nebenstelle(nr):
    d = sp.laden()
    _nr_pruefen(d, nr)
    n = d["nebenstellen"][nr]
    if request.method == "POST":
        n["name"] = sp.sauberer_name(request.form.get("name")) or f"Nebenstelle {nr}"
        n["mailbox"] = request.form.get("mailbox") == "1"
        try:
            n["max_geraete"] = max(1, min(5, int(request.form.get("max_geraete", "3"))))
        except ValueError:
            raise sp.Eingabefehler("Anzahl Geräte bitte als Zahl von 1 bis 5.")
        uebernehmen(d, f"Nebenstelle {nr} ist gespeichert.")
        with ami() as a:
            if request.form.get("dnd") == "1":
                a.db_setzen("dnd", nr, "1")
            else:
                a.db_loeschen("dnd", nr)
            if request.form.get("telsperre") == "1":
                a.db_setzen("telsperre", nr, "1")
            else:
                a.db_loeschen("telsperre", nr)
            ziel = request.form.get("umleitung", "").strip()
            art = request.form.get("umleitung_art", "alle")
            if art not in sp.UMLEITUNG_ARTEN:
                art = "alle"
            if ziel:
                ziel = ziel if ziel in d["nebenstellen"] else sp.nummer_normal(ziel)
                if ziel == nr:
                    raise sp.Eingabefehler("Eine Nebenstelle kann nicht auf sich selbst umleiten.")
                a.db_setzen("cf", nr, ziel)
                a.db_setzen("cfart", nr, art)
            else:
                a.db_loeschen("cf", nr)
                a.db_loeschen("cfart", nr)
        return redirect(url_for("nebenstellen"))
    with ami() as a:
        dnd = nr in a.db_familie("dnd")
        umleitung = a.db_familie("cf").get(nr, "")
        umleitung_art = a.db_familie("cfart").get(nr, "alle")
        telsperre = nr in a.db_familie("telsperre")
    return render_template("nebenstelle.html", nr=nr, n=n, dnd=dnd, umleitung=umleitung,
                           umleitung_art=umleitung_art, arten=sp.UMLEITUNG_ARTEN, telsperre=telsperre,
                           begruessung=sp.hat_begruessung(nr))


@app.get("/nebenstellen/<nr>/zugang")
@fehler_anzeigen
def zugang(nr):
    d = sp.laden()
    _nr_pruefen(d, nr)
    l = bs.link(nr)
    urls = qr = None
    if l:
        urls = {"https": f"https://{KONFIG['server_ip']}:8443/bereitstellung/{l['token']}",
                "http": f"http://{KONFIG['server_ip']}:{bs.HTTP_PORT}/bereitstellung/{l['token']}"}
        st = bs.stand()
        svg = bs.qr_svg(urls["http"] if st["http_erlaubt"] else urls["https"])
        if svg:
            qr = "data:image/svg+xml;base64," + base64.b64encode(svg).decode()
    return render_template("zugang.html", nr=nr, n=d["nebenstellen"][nr], link=l, urls=urls, qr=qr,
                           http_erlaubt=bs.stand()["http_erlaubt"], ldap_da=lv.eingerichtet())


@app.get("/bereitstellung/<token>")
def bereitstellung_abrufen(token):
    status, inhalt = bs.antwort(token, request.remote_addr, "https", KONFIG["server_ip"])
    return Response(inhalt, status, mimetype="application/xml" if status == 200 else "text/plain",
                    headers={"Cache-Control": "no-store"})


@app.get("/bereitstellung/<token>/kontakte.vcf")
def bereitstellung_kontakte(token):
    status, inhalt = bs.kontakte(token, request.remote_addr, "https", KONFIG["server_ip"], _carddav_quelle)
    return Response(inhalt, status, mimetype="text/vcard" if status == 200 else "text/plain",
                    headers={"Cache-Control": "no-store"})


@app.post("/nebenstellen/<nr>/bereitstellung")
@fehler_anzeigen
def bereitstellung_aendern(nr):
    d = sp.laden()
    _nr_pruefen(d, nr)
    aktion = request.form.get("aktion")
    if aktion == "erzeugen":
        bs.link_erzeugen(nr)
        flash("Neuer Einrichtungslink erzeugt. Ein früherer Link gilt nicht mehr – Geräte, die ihn nutzen, brauchen den neuen.")
    elif aktion == "loeschen":
        bs.link_loeschen(nr)
        flash("Einrichtungslink gelöscht. Linphone behält seine Einstellungen, holt aber keine Änderungen mehr.")
    elif aktion in ("http_an", "http_aus"):
        bs.http_erlauben(aktion == "http_an")
        flash("Unverschlüsselter Abruf im Heimnetz " + ("eingeschaltet." if aktion == "http_an" else "ausgeschaltet."))
    return redirect(url_for("zugang", nr=nr) + "#bereitstellung")


@app.post("/nebenstellen/<nr>/neues-passwort")
@fehler_anzeigen
def neues_passwort(nr):
    d = sp.laden()
    _nr_pruefen(d, nr)
    d["nebenstellen"][nr]["passwort"] = sp.neues_passwort()
    uebernehmen(d, f"Neues Passwort für {nr}. Alle Geräte dieser Nebenstelle müssen es jetzt neu eintragen.")
    return redirect(url_for("zugang", nr=nr))


@app.route("/nebenstellen/<nr>/loeschen", methods=["GET", "POST"])
@fehler_anzeigen
def nebenstelle_loeschen(nr):
    d = sp.laden()
    _nr_pruefen(d, nr)
    if request.method == "GET":
        return render_template("bestaetigen.html", titel=f"Nebenstelle {nr} löschen?",
                               text=f"„{d['nebenstellen'][nr]['name']}“ wird entfernt. Angemeldete Geräte verlieren sofort die Verbindung. "
                                    "Nachrichten auf dem Anrufbeantworter bleiben auf dem Server erhalten.",
                               knopf="Endgültig löschen", ziel=url_for("nebenstelle_loeschen", nr=nr),
                               zurueck=url_for("nebenstelle", nr=nr))
    del d["nebenstellen"][nr]
    bs.link_loeschen(nr)
    d["eingang"]["ziele"] = [z for z in d["eingang"]["ziele"] if z != nr]
    if d["eingang"]["mailbox"] == nr:
        d["eingang"]["mailbox"] = ""
    d["menue"]["tasten"] = {t: z for t, z in d["menue"]["tasten"].items() if z != nr}
    uebernehmen(d, f"Nebenstelle {nr} ist gelöscht.")
    with ami() as a:
        for fam in ("dnd", "cf", "cfart", "telsperre"):
            a.db_loeschen(fam, nr)
    return redirect(url_for("nebenstellen"))


# ---------------------------------------------------------------------
# Anrufverteilung, Zeitplan, Sprachmenü
# ---------------------------------------------------------------------
@app.route("/verteilung", methods=["GET", "POST"])
@fehler_anzeigen
def verteilung():
    d = sp.laden()
    if request.method == "POST":
        e = d["eingang"]
        e["ziele"] = [z for z in request.form.getlist("ziele") if z in d["nebenstellen"]]
        e["danach"] = "menue" if request.form.get("danach") == "menue" else "mailbox"
        mb = request.form.get("mailbox", "")
        e["mailbox"] = mb if mb in d["nebenstellen"] else ""
        try:
            e["zeit"] = max(5, min(120, int(request.form.get("zeit", "25"))))
            d["intern"]["klingelzeit"] = max(5, min(120, int(request.form.get("klingelzeit", "25"))))
        except ValueError:
            raise sp.Eingabefehler("Klingeldauer bitte in Sekunden (5 bis 120).")
        zp = d["zeitplan"]
        zp["aktiv"] = request.form.get("zeitplan") == "1"
        for tag, name in sp.TAGE:
            if request.form.get(f"{tag}_an") == "1":
                von, bis = request.form.get(f"{tag}_von", ""), request.form.get(f"{tag}_bis", "")
                if not (sp.zeit_ok(von) and sp.zeit_ok(bis) and von < bis):
                    raise sp.Eingabefehler(f"{name}: Zeiten bitte als hh:mm, „von“ vor „bis“.")
                zp["tage"][tag] = [von, bis]
            else:
                zp["tage"][tag] = None
        if not e["ziele"]:
            flash("Hinweis: Es ist keine Nebenstelle ausgewählt – Anrufe von außen gehen direkt weiter.", "fehler")
        uebernehmen(d, "Anrufverteilung ist gespeichert.")
        return redirect(url_for("verteilung"))
    with ami() as a:
        nacht = "nacht" in a.db_familie("cfg")
    return render_template("verteilung.html", d=d, tage=sp.TAGE, nacht=nacht)


@app.route("/sprachmenue", methods=["GET", "POST"])
@fehler_anzeigen
def sprachmenue():
    d = sp.laden()
    if request.method == "POST":
        tasten = {}
        for t in "0123456789":
            z = request.form.get(f"taste_{t}", "")
            if z in d["nebenstellen"] or z in ("mailbox", "alle"):
                tasten[t] = z
        d["menue"]["tasten"] = tasten
        try:
            d["menue"]["runden"] = max(1, min(5, int(request.form.get("runden", "2"))))
        except ValueError:
            pass
        text = request.form.get("text", "").strip()
        stimme = request.form.get("stimme", "")
        vorher = d["ansage_stimmen"].get("menue", d["stimme"])
        if stimme in ("", "standard") or not sp.stimme_ok(stimme):
            d["ansage_stimmen"].pop("menue", None)
        else:
            d["ansage_stimmen"]["menue"] = stimme
        # Neu vorlesen bei neuem Text, anderer Stimme oder ausdrücklich per Knopf „Mit dieser Stimme vorlesen“
        if text and (" ".join(text.split()) != d["ansagen"].get("menue") or request.form.get("aktion") == "vorlesen"
                     or d["ansage_stimmen"].get("menue", d["stimme"]) != vorher):
            hinten = sp.ansage_erzeugen("menue", text, d["ansage_stimmen"].get("menue", d["stimme"]))
            d["ansagen"]["menue"] = " ".join(text.split())
            if hinten:
                flash("Die Ansage wird im Hintergrund erzeugt (2–5 Minuten). Bis dahin gilt die alte.")
        uebernehmen(d, "Sprachmenü ist gespeichert. Zum Anhören die 90 anrufen.")
        return redirect(url_for("sprachmenue"))
    return render_template("sprachmenue.html", d=d, stimmen=sp.stimmen(),
                           laeuft=sp.laeuft(os.path.join(sp.PFADE["ansagen"], "menue")))


# ---------------------------------------------------------------------
# Telefonbuch und Sperrliste (in der Asterisk-Datenbank)
# ---------------------------------------------------------------------
@app.template_filter("zeitpunkt")
def _zeitpunkt(sekunden):
    try:
        return datetime.fromtimestamp(float(sekunden)).strftime("%d.%m.%Y %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return "–"


def _abgleich_anstossen():
    """Telefonbuch-Abgleich (FRITZ!Box, LDAP-Verzeichnis) im Hintergrund starten (falls eingerichtet)."""
    if not ft.eingerichtet() and not lv.eingerichtet():
        return
    subprocess.Popen([sys.executable, "-m", "telefonzentrale.fritz_telefonbuch"],
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _db_liste(familie, vorlage, titel):
    @fehler_anzeigen
    def ansicht():
        if request.method == "POST":
            with ami() as a:
                if request.form.get("aktion") == "loeschen":
                    nummer = sp.nummer_normal(request.form.get("nummer"))
                    if familie == "telefonbuch":
                        kt.telefonbuch_setzen(a, nummer, None, "Weboberfläche")
                    else:
                        a.db_loeschen(familie, nummer)
                    flash("Eintrag entfernt.")
                else:
                    nummer = sp.nummer_normal(request.form.get("nummer"))
                    name = sp.sauberer_name(request.form.get("name")) or ("gesperrt" if familie == "sperre" else "")
                    if not name:
                        raise sp.Eingabefehler("Bitte einen Namen eingeben.")
                    if len(re.sub(r"\D", "", nummer)) < 3:
                        raise sp.Eingabefehler("Bitte eine gültige Telefonnummer eingeben.")
                    if familie == "telefonbuch":
                        kt.telefonbuch_setzen(a, nummer, name, "Weboberfläche")
                    else:
                        a.db_setzen(familie, nummer, name)
                    flash(f"{titel}: {nummer} gespeichert.")
            if familie == "telefonbuch":
                _abgleich_anstossen()
            return redirect(request.path)
        with ami() as a:
            eintraege = sorted(a.db_familie(familie).items(), key=lambda x: x[1].lower())
        extra = {}
        if familie == "telefonbuch":
            kt.verlauf_ausgangsstand(dict(eintraege))
            extra = {"abgleich": ft.status(), "abgleich_eingerichtet": ft.eingerichtet(),
                     "quellen": {q: (n, kt.eingerichtet(q), kt.stand(q)) for q, n in kt.QUELLEN.items()},
                     "anzahl_vorschlaege": len(kt.vorschlaege(dict(eintraege)))}
        return render_template(vorlage, eintraege=eintraege, **extra)
    return ansicht


app.add_url_rule("/telefonbuch", "telefonbuch", _db_liste("telefonbuch", "telefonbuch.html", "Telefonbuch"), methods=["GET", "POST"])


@app.get("/telefonbuch/ldap")
@fehler_anzeigen
def telefonbuch_ldap():
    k, fehler, anzahl = None, None, None
    if lv.eingerichtet():
        try:
            k = lv.konfig()
        except lv.LdapFehler as e:
            fehler = str(e)
    if k:
        try:
            import ldap3
            v = ldap3.Connection(ldap3.Server(lv.ADRESSE, connect_timeout=3), k["lese_dn"], k["lese_passwort"],
                                 receive_timeout=5, raise_exceptions=True)
            v.bind()
            v.search(lv.ZWEIG, "(objectClass=inetOrgPerson)", ldap3.LEVEL, attributes=["uid"], paged_size=1000)
            anzahl = len(v.entries)
            v.unbind()
        except Exception as e:  # noqa: BLE001 – nur zur Anzeige
            fehler = f"Verzeichnis nicht erreichbar: {e}"
    return render_template("ldap.html", k=k, fehler=fehler, anzahl=anzahl, host=request.host.rsplit(":", 1)[0],
                           basis=lv.BASIS, zweig=lv.ZWEIG)


@app.route("/telefonbuch/vorschlaege", methods=["GET", "POST"])
@fehler_anzeigen
def telefonbuch_vorschlaege():
    with ami() as a:
        buch = a.db_familie("telefonbuch")
        liste = kt.vorschlaege(buch)
        if request.method == "POST":
            aktion = request.form.get("aktion")
            gewaehlt = set(request.form.getlist("auswahl"))
            if aktion == "alle_annehmen":
                gewaehlt = {v["id"] for v in liste}
            angenommen = abgelehnt = 0
            for v in liste:
                if v["id"] not in gewaehlt:
                    continue
                if aktion in ("annehmen", "alle_annehmen"):
                    kt.annehmen(a, v, request.form.get(f"name_{v['id']}"))
                    angenommen += 1
                elif aktion == "ablehnen":
                    kt.ablehnen(v["schluessel"])
                    abgelehnt += 1
            if angenommen:
                _abgleich_anstossen()
            flash(f"{angenommen} Vorschläge angenommen, {abgelehnt} abgelehnt." if (angenommen or abgelehnt)
                  else "Nichts ausgewählt.")
            return redirect(url_for("telefonbuch_vorschlaege"))
    return render_template("vorschlaege.html", liste=liste, quellen=kt.QUELLEN,
                           staende={q: kt.stand(q) for q in kt.QUELLEN if kt.eingerichtet(q)})


@app.post("/telefonbuch/quellen/abrufen")
@fehler_anzeigen
def telefonbuch_quellen_abrufen():
    meldungen = [f"{kt.QUELLEN[q]}: {kt.abrufen(q)['meldung']}" for q in kt.QUELLEN if kt.eingerichtet(q)]
    flash(" · ".join(meldungen) or "Keine Quelle eingerichtet.")
    return redirect(url_for("telefonbuch_vorschlaege"))


@app.get("/telefonbuch/verlauf")
@app.get("/telefonbuch/verlauf/<nummer>")
@fehler_anzeigen
def telefonbuch_verlauf(nummer=None):
    if nummer is not None and not re.fullmatch(r"\+?[0-9]{3,25}", nummer):
        abort(404)
    with ami() as a:
        buch = a.db_familie("telefonbuch")
    eintraege = kt.verlauf(nummer, 500 if nummer else 300)
    return render_template("verlauf.html", eintraege=eintraege, nummer=nummer, aktuell=buch.get(nummer) if nummer else None)


@app.post("/telefonbuch/verlauf/wiederherstellen")
@fehler_anzeigen
def telefonbuch_verlauf_wiederherstellen():
    nummer, zeit = request.form.get("nummer", ""), request.form.get("zeit", "")
    version = next((e for e in kt.verlauf(nummer, 5000) if repr(e["zeit"]) == zeit), None)
    if version is None:
        raise sp.Eingabefehler("Diese Version gibt es nicht mehr.")
    stempel = datetime.fromtimestamp(version["zeit"]).strftime("%d.%m.%Y %H:%M")
    with ami() as a:
        kt.telefonbuch_setzen(a, nummer, version["neu"], f"Verlauf: Version vom {stempel} wiederhergestellt")
    _abgleich_anstossen()
    flash(f"{nummer}: Version vom {stempel} wiederhergestellt." if version["neu"] is not None
          else f"{nummer}: wieder entfernt (Stand vom {stempel}).")
    return redirect(url_for("telefonbuch_verlauf", nummer=nummer))


@app.route("/telefonbuch/abgleich", methods=["GET", "POST"])
@fehler_anzeigen
def telefonbuch_abgleich():
    erlauben = request.args.get("loeschen") == "erlauben"
    if request.method == "GET":
        if not erlauben:
            return redirect(url_for("telefonbuch"))
        return render_template("bestaetigen.html", titel="Abgleich mit Löschungen erlauben?",
                               text=ft.status().get("meldung", "") + " Gelöschte Einträge kommen nicht von selbst zurück. "
                                    "Eine Kopie des FRITZ!Box-Telefonbuchs liegt auf dem MX.",
                               knopf="Abgleichen und Löschungen erlauben",
                               ziel=url_for("telefonbuch_abgleich", loeschen="erlauben"), zurueck=url_for("telefonbuch"))
    st = ft.laufen(loeschen_erlauben=erlauben)
    flash(st["meldung"])
    return redirect(url_for("telefonbuch"))


app.add_url_rule("/sperrliste", "sperrliste", _db_liste("sperre", "sperrliste.html", "Sperrliste"), methods=["GET", "POST"])


# ---------------------------------------------------------------------
# Anrufliste
# ---------------------------------------------------------------------
@app.get("/anrufliste")
@fehler_anzeigen
def anrufliste():
    d = sp.laden()
    with ami() as a:
        buch = a.db_familie("telefonbuch")
    filter_ = request.args.get("filter", "")
    liste = sp.anrufliste(1000)
    if filter_ == "verpasst":
        liste = [x for x in liste if x["richtung"] == "ein" and x["status"] not in ("ANSWER", "GESPERRT")]
    elif filter_ in ("ein", "aus", "intern"):
        liste = [x for x in liste if x["richtung"] == filter_]
    namen = {nr: n["name"] for nr, n in d["nebenstellen"].items()}
    return render_template("anrufliste.html", liste=liste[:300], buch=buch, namen=namen, filter=filter_)


# ---------------------------------------------------------------------
# Anrufbeantworter
# ---------------------------------------------------------------------
@app.get("/anrufbeantworter")
@fehler_anzeigen
def anrufbeantworter():
    d = sp.laden()
    boxen = [(nr, n, sp.nachrichten(nr), sp.hat_begruessung(nr)) for nr, n in sorted(d["nebenstellen"].items()) if n.get("mailbox", True)]
    return render_template("anrufbeantworter.html", boxen=boxen, stimmen=sp.stimmen(), standard=d["stimme"])


@app.get("/anrufbeantworter/<nr>/<ordner>/<nid>.wav")
def nachricht_anhoeren(nr, ordner, nid):
    try:
        p = sp.nachricht_pfad(nr, ordner, nid)
    except sp.Eingabefehler:
        abort(404)
    if not os.path.exists(p):
        abort(404)
    return send_file(p, mimetype="audio/wav", download_name=f"nachricht-{nr}-{nid}.wav")


@app.post("/anrufbeantworter/<nr>/<ordner>/<nid>/loeschen")
@fehler_anzeigen
def nachricht_loeschen(nr, ordner, nid):
    sp.nachricht_loeschen(nr, ordner, nid)
    with ami() as a:
        a.aktion("VoicemailRefresh", Context="intern", Mailbox=nr)
    flash("Nachricht gelöscht.")
    return redirect(url_for("anrufbeantworter") + f"#box-{nr}")


@app.post("/anrufbeantworter/<nr>/begruessung")
@fehler_anzeigen
def begruessung(nr):
    d = sp.laden()
    _nr_pruefen(d, nr)
    if request.form.get("aktion") == "loeschen":
        sp.begruessung_loeschen(nr)
        flash("Eigene Begrüßung entfernt – es gilt wieder die Standardansage.")
    else:
        stimme = request.form.get("stimme", "")
        if not sp.stimme_ok(stimme):
            stimme = d["stimme"]
        if sp.begruessung_setzen(nr, request.form.get("text", ""), stimme):
            flash(f"Die Begrüßung für {nr} wird im Hintergrund erzeugt (2–5 Minuten).")
        else:
            flash(f"Begrüßung für {nr} ist gespeichert.")
    return redirect(url_for("anrufbeantworter") + f"#box-{nr}")


# ---------------------------------------------------------------------
# Ansagen
# ---------------------------------------------------------------------
@app.route("/ansagen", methods=["GET", "POST"])
@fehler_anzeigen
def ansagen():
    d = sp.laden()
    if request.method == "POST":
        if request.form.get("aktion") in ("stimme", "alle"):
            stimme = request.form.get("stimme", "")
            if not sp.stimme_ok(stimme):
                raise sp.Eingabefehler("Diese Stimme gibt es nicht.")
            d["stimme"] = stimme
            sp.speichern(d)
            if request.form.get("aktion") == "alle":
                hinten = False
                for name in sp.STANDARD_ANSAGEN:
                    if name not in d["ansage_stimmen"]:
                        hinten = sp.ansage_erzeugen(name, d["ansagen"][name], stimme) or hinten
                flash("Alle Ansagen werden nacheinander im Hintergrund erzeugt – das dauert eine Weile." if hinten
                      else "Alle Ansagen sind mit der neuen Stimme erzeugt.")
            else:
                flash("Standardstimme gespeichert. Sie gilt für neu erzeugte Ansagen.")
            return redirect(url_for("ansagen"))
        name = request.form.get("name", "")
        if name not in sp.STANDARD_ANSAGEN:
            abort(400)
        stimme = request.form.get("stimme", "")
        if stimme in ("", "standard") or not sp.stimme_ok(stimme):
            d["ansage_stimmen"].pop(name, None)
        else:
            d["ansage_stimmen"][name] = stimme
        text = sp.STANDARD_ANSAGEN[name] if request.form.get("aktion") == "standard" else request.form.get("text", "")
        hinten = sp.ansage_erzeugen(name, text, d["ansage_stimmen"].get(name, d["stimme"]))
        d["ansagen"][name] = " ".join(text.split())
        sp.speichern(d)
        flash(f"„{sp.ANSAGE_TITEL[name]}“ wird im Hintergrund erzeugt (2–5 Minuten)." if hinten
              else f"Ansage „{sp.ANSAGE_TITEL[name]}“ ist neu erzeugt.")
        return redirect(url_for("ansagen") + f"#{name}")
    laufend = {n for n in sp.STANDARD_ANSAGEN if sp.laeuft(os.path.join(sp.PFADE["ansagen"], n))}
    return render_template("ansagen.html", d=d, titel=sp.ANSAGE_TITEL, stimmen=sp.stimmen(), laufend=laufend)


@app.get("/ansagen/<name>.wav")
def ansage_anhoeren(name):
    if name not in sp.STANDARD_ANSAGEN:
        abort(404)
    p = os.path.join(sp.PFADE["ansagen"], name + ".wav16")
    if not os.path.exists(p):
        p = p[:-2]
    if not os.path.exists(p):
        abort(404)
    return send_file(p, mimetype="audio/wav", max_age=0, download_name=f"{name}.wav")


# ---------------------------------------------------------------------
# System
# ---------------------------------------------------------------------
def _letzte_zeilen(pfad, n):
    try:
        with open(pfad, encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except (FileNotFoundError, PermissionError):
        return []


@app.get("/system")
@fehler_anzeigen
def system():
    with ami() as a:
        einst = a.aktion("CoreSettings")
        status = a.aktion("CoreStatus")
        regs = [r for r in a.liste("PJSIPShowRegistrationsOutbound") if r.get("Event") == "OutboundRegistrationDetail"]
    sicherheit = []
    for z in _letzte_zeilen(sp.PFADE["sicherheitslog"], 400):
        if any(s in z for s in ("InvalidPassword", "InvalidAccountID", "ChallengeResponseFailed", "FailedACL")):
            m = re.search(r"^\[([^\]]+)\].*SecurityEvent=\"(\w+)\".*?AccountID=\"([^\"]*)\".*RemoteAddress=\"[^/]*/[^/]*/([^/\"]+)", z)
            if m:
                sicherheit.append({"zeit": m.group(1), "art": m.group(2), "konto": m.group(3), "von": m.group(4)})
    return render_template("system.html", einst=einst, status=status, regs=regs, version=__version__,
                           farbschemen=FARBSCHEMEN, gewaehlt=request.cookies.get("farbschema", "auto"),
                           update=_letzte_zeilen(sp.PFADE["updatelog"], 5), sicherheit=sicherheit[-30:][::-1],
                           last=sl.ansicht(request.args.get("bereich", "24h")))


@app.post("/system/neu-laden")
@fehler_anzeigen
def system_neu_laden():
    d = sp.laden()
    uebernehmen(d, "Konfiguration neu erzeugt und Asterisk neu geladen.")
    return redirect(url_for("system"))


FARBSCHEMEN = {
    "auto": ("Automatisch", "folgt Hell/Dunkel des Geräts"),
    "tag": ("Tag", "hell, klassisch"),
    "nacht": ("Nacht", "dunkel, klassisch"),
    "ozean": ("Ozean", "hell, Petrol"),
    "lavendel": ("Lavendel", "hell, Violett"),
    "wald": ("Wald", "dunkel, Grün"),
    "abendrot": ("Abendrot", "dunkel, Orange"),
    "terminal": ("Terminal", "Retro, grün auf schwarz"),
    "kontrast": ("Hoher Kontrast", "besonders gut lesbar"),
}


@app.context_processor
def _farbschema():
    s = request.cookies.get("farbschema", "auto")
    return {"farbschema": s if s in FARBSCHEMEN and s != "auto" else None}


@app.post("/darstellung")
def darstellung():
    # Gilt pro Browser (Cookie); Anmeldung und CSRF-Token prüft vorher() wie überall
    s = request.form.get("farbschema", "auto")
    if s not in FARBSCHEMEN:
        abort(400)
    antwort = redirect(url_for("system") + "#darstellung")
    antwort.set_cookie("farbschema", s, max_age=400 * 86400, secure=True, httponly=True, samesite="Strict", path="/")
    flash(f"Farbschema „{FARBSCHEMEN[s][0]}“ ist eingestellt (gilt für diesen Browser).")
    return antwort


@app.get("/system/sicherung")
@fehler_anzeigen
def sicherung_herunterladen():
    with ami() as a:
        s = sp.sicherung_erstellen(a)
    daten = json.dumps(s, ensure_ascii=False, indent=1).encode("utf-8")
    name = f"telefonzentrale-sicherung-{time.strftime('%Y-%m-%d-%H%M')}.json"
    return send_file(io.BytesIO(daten), mimetype="application/json", as_attachment=True, download_name=name, max_age=0)


MAX_SICHERUNG = 512 * 1024
AUSSTEHEND = os.path.join(os.path.dirname(sp.PFADE["daten"]), "wiederherstellen.json")


@app.post("/system/wiederherstellen")
@fehler_anzeigen
def wiederherstellen_pruefen():
    f = request.files.get("datei")
    if not f or not f.filename:
        raise sp.Eingabefehler("Bitte eine Sicherungsdatei auswählen.")
    try:
        obj = json.loads(f.read(MAX_SICHERUNG + 1)[:MAX_SICHERUNG + 1].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise sp.Eingabefehler("Die Datei ist keine gültige Sicherung (kein JSON).")
    d, astdb = sp.sicherung_pruefen(obj)
    marke = secrets.token_urlsafe(16)
    sp._atomar_schreiben(AUSSTEHEND, json.dumps({"marke": marke, "zeit": time.time(), "daten": d, "astdb": astdb},
                                                ensure_ascii=False), 0o600)
    session["wiederherstellen"] = marke
    return render_template("wiederherstellen.html", d=d, astdb=astdb, erstellt=str(obj.get("erstellt", "unbekannt"))[:19])


@app.post("/system/wiederherstellen/ausfuehren")
@fehler_anzeigen
def wiederherstellen_ausfuehren():
    try:
        with open(AUSSTEHEND, encoding="utf-8") as f:
            w = json.load(f)
    except (OSError, ValueError):
        raise sp.Eingabefehler("Keine Sicherung zum Wiederherstellen vorhanden. Bitte die Datei erneut hochladen.")
    finally:
        try:
            os.unlink(AUSSTEHEND)
        except FileNotFoundError:
            pass
    if not hmac.compare_digest(w.get("marke", ""), session.pop("wiederherstellen", "-")) or time.time() - w.get("zeit", 0) > 900:
        raise sp.Eingabefehler("Die Bestätigung ist abgelaufen. Bitte die Datei erneut hochladen.")
    d, astdb = sp.sicherung_pruefen({"format": sp.SICHERUNG_FORMAT, "version": 1, "daten": w["daten"], "astdb": w["astdb"]})
    with ami() as a:
        sp.sicherung_ablegen(sp.sicherung_erstellen(a), "vor-wiederherstellung")
        neu = sp.sicherung_einspielen(a, d, astdb)
    hinten = False
    for name in neu:
        hinten = sp.ansage_erzeugen(name, d["ansagen"][name], d["ansage_stimmen"].get(name, d["stimme"])) or hinten
    flash("Konfiguration wiederhergestellt. Der vorherige Stand ist auf dem MX gesichert."
          + (f" {len(neu)} Ansage(n) neu erzeugt." if neu else "")
          + (" Einige Ansagen entstehen noch im Hintergrund." if hinten else ""))
    return redirect(url_for("system"))


@app.route("/system/neustart/<dienst>", methods=["GET", "POST"])
@fehler_anzeigen
def neustart(dienst):
    if dienst not in ("asterisk-sanft", "asterisk-sofort", "weboberflaeche"):
        abort(404)
    if request.method == "GET":
        with ami() as a:
            gespraeche = a.aktion("CoreStatus").get("CoreCurrentCalls", "0")
        texte = {
            "asterisk-sanft": ("Telefonanlage neu starten?", "Asterisk startet neu, sobald gerade niemand telefoniert "
                               f"(zurzeit laufende Kanäle: {gespraeche}). Telefone melden sich danach von selbst wieder an.", "Neu starten, wenn frei"),
            "asterisk-sofort": ("Telefonanlage sofort neu starten?", f"Alle laufenden Gespräche werden getrennt (zurzeit laufende Kanäle: {gespraeche}). "
                                "Die Anlage ist etwa 10 Sekunden nicht erreichbar.", "Sofort neu starten"),
            "weboberflaeche": ("Weboberfläche neu starten?", "Die Weboberfläche lädt ihr Programm neu. Telefonate sind nicht betroffen; "
                               "die Seite ist ein paar Sekunden nicht erreichbar.", "Weboberfläche neu starten"),
        }[dienst]
        return render_template("bestaetigen.html", titel=texte[0], text=texte[1], knopf=texte[2],
                               ziel=url_for("neustart", dienst=dienst), zurueck=url_for("system"))
    if dienst == "weboberflaeche":
        # gunicorn lädt bei SIGHUP Programm und Worker neu – kurz nach der Antwort
        threading.Timer(1.0, os.kill, (os.getppid(), signal.SIGHUP)).start()
        flash("Die Weboberfläche startet neu. Falls die Seite kurz nicht lädt: ein paar Sekunden warten.")
        return redirect(url_for("system"))
    try:
        with ami() as a:
            a.befehl("core restart when convenient" if dienst == "asterisk-sanft" else "core restart now")
    except AmiFehler:
        pass  # Asterisk trennt beim Neustart sofort die Verbindung – das ist hier der Erfolgsfall
    flash("Asterisk startet neu, sobald niemand telefoniert." if dienst == "asterisk-sanft"
          else "Asterisk startet neu. Nach etwa 10 Sekunden ist die Anlage wieder da.")
    return redirect(url_for("system"))


# ---------------------------------------------------------------------
# Anleitung
# ---------------------------------------------------------------------
ANLEITUNGEN = [
    ("erste-schritte", "Erste Schritte", "So funktioniert die Anlage"),
    ("linphone-handy", "Linphone (Android, iPhone)", "Kostenlose App fürs Handy"),
    ("linphone-pc", "Linphone (Windows, Linux)", "Kostenloses Programm für den Rechner"),
    ("microsip", "MicroSIP (Windows)", "Kleines, schnelles Softphone für Windows"),
    ("gnome-calls", "GNOME Anrufe (Linux)", "Eingebaute Telefon-App vieler Linux-Desktops"),
    ("openscape", "OpenScape Desk Phone (SIP)", "Tischtelefone von Siemens/Unify/Mitel"),
    ("tischtelefone", "Andere SIP-Tischtelefone", "Yealink, Snom, Grandstream, Gigaset"),
    ("funktionen", "Funktionscodes", "Was man am Telefon eintippen kann"),
    ("unterwegs", "Von unterwegs telefonieren", "Über die VPN-Verbindung der FRITZ!Box"),
    ("probleme", "Wenn etwas nicht klappt", "Häufige Fehler und ihre Lösung"),
    ("kontakte", "Google & Outlook.com-Kontakte", "Kontakte als Quelle einbinden, mit Freigabe"),
    ("ldap", "Telefonbuch am Telefon (LDAP)", "Linphone, OpenScape, Yealink, Snom ans Verzeichnis anbinden"),
    ("dateien", "Dateien auf dem MX", "Wo Einstellungen, Daten und Protokolle liegen"),
]


@app.get("/anleitung")
@app.get("/anleitung/<seite>")
def anleitung(seite=None):
    d = sp.laden()
    nr = request.args.get("nr", "")
    if nr not in d["nebenstellen"]:
        nr = next(iter(sorted(d["nebenstellen"])), "10")
    if seite is None:
        return render_template("anleitung/index.html", seiten=ANLEITUNGEN, d=d)
    if seite not in {s for s, _, _ in ANLEITUNGEN}:
        abort(404)
    titel = next(t for s, t, _ in ANLEITUNGEN if s == seite)
    return render_template(f"anleitung/{seite}.html", seiten=ANLEITUNGEN, seite=seite, titel=titel, d=d, nr=nr)


@app.errorhandler(404)
def nicht_gefunden(_):
    return render_template("fehler.html", meldung="Diese Seite gibt es nicht."), 404


def _carddav_quelle():
    with ami() as a:
        buch = a.db_familie("telefonbuch")
    return buch, sp.laden()["nebenstellen"]


from . import carddav  # noqa: E402

app.register_blueprint(carddav.blueprint(KONFIG["server_ip"], _carddav_quelle, verschluesselt=True))
