"""CardDAV-Adressbuch (nur lesen) mit Telefonbuch und Nebenstellen.

Für Linphone (Kontaktliste), DAVx⁵ (Android-Telefonbuch), Thunderbird u. a.
  Adressbuch:  /carddav/telefonbuch/
  Anmeldung:   Nebenstelle + SIP-Passwort (HTTP-Digest, über HTTPS auch Basic)
Geschrieben wird nie – PUT/DELETE/PROPPATCH/MKCOL werden abgelehnt.
"""
import base64
import hashlib
import hmac
import re
import secrets
import time
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlparse

from flask import Blueprint, Response, redirect, request

from . import bereitstellung as bs

# Gleicher Realm wie Asterisk (PJSIP default_realm): Linphone legt Zugangsdaten je Realm ab.
# Ein eigener CardDAV-Realm überschrieb dort den Realm des SIP-Kontos – danach scheiterte die
# SIP-Anmeldung mit 401 (am 20.12.2026 an Nebenstelle 11 passiert).
REALM = "asterisk"
BASIS = "/carddav/"
BUCH = "/carddav/telefonbuch/"
D, C, CS = "DAV:", "urn:ietf:params:xml:ns:carddav", "http://calendarserver.org/ns/"
NS_UUID = uuid.UUID("6f1d3c2e-8a4b-4c55-9a1e-2f0c7b7d5e10")
METHODEN = ["OPTIONS", "GET", "HEAD", "PROPFIND", "REPORT", "PUT", "DELETE", "PROPPATCH", "MKCOL", "POST", "MOVE", "COPY"]
_GEHEIM = secrets.token_bytes(32)   # für Digest-Nonces; nach Neustart einfach neu (stale)

ET.register_namespace("d", D)
ET.register_namespace("card", C)
ET.register_namespace("cs", CS)


# --------------------------------------------------------------------- vCards
def _text(s):
    return (str(s).replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;"))


def _falten(zeile):
    b = zeile.encode("utf-8")
    if len(b) <= 75:
        return zeile
    teile, aktuell = [], ""
    for z in zeile:
        if len((aktuell + z).encode("utf-8")) > (75 if not teile else 74):
            teile.append(aktuell)
            aktuell = ""
        aktuell += z
    teile.append(aktuell)
    return "\r\n ".join(teile)


def vcard(nr, name, art, server):
    z = ["BEGIN:VCARD", "VERSION:4.0", f"UID:urn:uuid:{uuid.uuid5(NS_UUID, nr)}",
         f"FN:{_text(name)}", f"N:{_text(name)};;;;", f"TEL;TYPE=voice:{_text(nr)}",
         f"IMPP:sip:{nr}@{server}", f"CATEGORIES:{_text(art)}", "PRODID:-//Telefonzentrale//CardDAV//DE",
         "END:VCARD"]
    return "\r\n".join(_falten(x) for x in z) + "\r\n"


def _sauber(s):
    """Steuerzeichen raus, höchstens 64 Zeichen (Satzzeichen bleiben – vCard maskiert sie)."""
    return re.sub(r"[\x00-\x1f\x7f]", "", str(s or "")).strip()[:64]


def karten(telefonbuch, nebenstellen, server):
    """{nr: (vcard, etag)} – Nebenstellen gewinnen bei gleicher Nummer."""
    soll = {}
    for nr, name in telefonbuch.items():
        if re.fullmatch(r"\+?[0-9]{2,25}", nr):
            soll[nr] = (_sauber(name) or nr, "Telefonbuch")
    for nr, n in nebenstellen.items():
        soll[nr] = (_sauber(n.get("name")) or f"Nebenstelle {nr}", "Nebenstellen")
    erg = {}
    for nr, (name, art) in sorted(soll.items()):
        v = vcard(nr, name, art, server)
        erg[nr] = (v, '"' + hashlib.sha1(v.encode()).hexdigest() + '"')
    return erg


def ctag(k):
    return hashlib.sha1("".join(e for _, e in k.values()).encode()).hexdigest()


def href(nr):
    return BUCH + quote(nr, safe="") + ".vcf"


# ---------------------------------------------------------------- Anmeldung
def _nonce():
    t = str(int(time.time()))
    return base64.b64encode(f"{t}:{hmac.new(_GEHEIM, t.encode(), 'sha256').hexdigest()}".encode()).decode()


def _nonce_ok(n):
    try:
        t, sig = base64.b64decode(n).decode().split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return None
    if not hmac.compare_digest(sig, hmac.new(_GEHEIM, t.encode(), "sha256").hexdigest()):
        return None
    return time.time() - int(t) < 600   # True = frisch, False = abgelaufen (stale)


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


def _digest_werte(kopf):
    return {m.group(1).lower(): m.group(2) if m.group(2) is not None else m.group(3)
            for m in re.finditer(r'(\w+)=(?:"([^"]*)"|([^\s,]+))', kopf)}


def anmelden(nebenstellen, verschluesselt):
    """Nebenstelle oder (None, stale)."""
    kopf = request.headers.get("Authorization", "")
    ip = request.remote_addr
    if bs.gesperrt(ip):
        return None, False
    if kopf.startswith("Digest "):
        w = _digest_werte(kopf[7:])
        nr = w.get("username", "")
        n = nebenstellen.get(nr)
        frisch = _nonce_ok(w.get("nonce", ""))
        if n and frisch is not None and w.get("realm") == REALM:
            ha1 = _md5(f"{nr}:{REALM}:{n['passwort']}")
            ha2 = _md5(f"{request.method}:{w.get('uri', '')}")
            if w.get("qop"):
                soll = _md5(f"{ha1}:{w['nonce']}:{w.get('nc', '')}:{w.get('cnonce', '')}:{w['qop']}:{ha2}")
            else:
                soll = _md5(f"{ha1}:{w['nonce']}:{ha2}")
            pfad_ok = unquote(urlparse(w.get("uri", "")).path) == unquote(request.path)
            if pfad_ok and hmac.compare_digest(soll, w.get("response", "")):
                if not frisch:
                    return None, True
                return nr, False
    elif kopf.startswith("Basic ") and verschluesselt:
        try:
            nr, pw = base64.b64decode(kopf[6:]).decode().split(":", 1)
        except (ValueError, UnicodeDecodeError):
            nr, pw = "", ""
        n = nebenstellen.get(nr)
        if n and hmac.compare_digest(pw, n["passwort"]):
            return nr, False
    if kopf:
        bs._fehlversuche.setdefault(ip, []).append(time.time())
    return None, False


def _abweisen(stale, verschluesselt):
    r = Response("Anmeldung nötig: Nebenstelle und SIP-Passwort.\n", 401, mimetype="text/plain")
    r.headers.add("WWW-Authenticate", f'Digest realm="{REALM}", qop="auth", algorithm=MD5, '
                                      f'nonce="{_nonce()}"' + (", stale=true" if stale else ""))
    if verschluesselt:
        r.headers.add("WWW-Authenticate", f'Basic realm="{REALM}", charset="UTF-8"')
    return r


# --------------------------------------------------------------------- WebDAV
def _q(ns, name):
    return f"{{{ns}}}{name}"


def _gewuenschte(wurzel):
    """Liste der angefragten Eigenschaften (None = allprop)."""
    if wurzel is None or wurzel.find(_q(D, "allprop")) is not None:
        return None
    p = wurzel.find(_q(D, "prop"))
    return [k.tag for k in p] if p is not None else None


def _antwort(ms, href_, werte, gewuenscht):
    """<response> mit 200- und 404-propstat."""
    r = ET.SubElement(ms, _q(D, "response"))
    ET.SubElement(r, _q(D, "href")).text = href_
    namen = gewuenscht if gewuenscht is not None else list(werte)
    da = ET.Element(_q(D, "prop"))
    fehlt = ET.Element(_q(D, "prop"))
    for tag in namen:
        if tag in werte:
            el = ET.SubElement(da, tag)
            w = werte[tag]
            if callable(w):
                w(el)
            elif w is not None:
                el.text = w
        else:
            ET.SubElement(fehlt, tag)
    for prop, status in ((da, "HTTP/1.1 200 OK"), (fehlt, "HTTP/1.1 404 Not Found")):
        if len(prop):
            ps = ET.SubElement(r, _q(D, "propstat"))
            ps.append(prop)
            ET.SubElement(ps, _q(D, "status")).text = status


def _href_in(pfad):
    return lambda el: ET.SubElement(el, _q(D, "href")).__setattr__("text", pfad)


def _typ(*arten):
    def f(el):
        for ns, n in arten:
            ET.SubElement(el, _q(ns, n))
    return f


def _rechte(el):
    for r in ("read", "read-current-user-privilege-set"):
        ET.SubElement(ET.SubElement(el, _q(D, "privilege")), _q(D, r))


def _berichte(el):
    for ns, n in ((C, "addressbook-multiget"), (C, "addressbook-query"), (D, "sync-collection")):
        ET.SubElement(ET.SubElement(ET.SubElement(el, _q(D, "supported-report")), _q(D, "report")), _q(ns, n))


def _sammlung_werte(nr_ich, k, art):
    w = {
        _q(D, "current-user-principal"): _href_in(BASIS),
        _q(D, "principal-URL"): _href_in(BASIS),
        _q(C, "addressbook-home-set"): _href_in(BASIS),
        _q(D, "current-user-privilege-set"): _rechte,
        _q(D, "owner"): _href_in(BASIS),
    }
    if art == "basis":
        w[_q(D, "resourcetype")] = _typ((D, "collection"), (D, "principal"))
        w[_q(D, "displayname")] = f"Nebenstelle {nr_ich}"
    else:
        t = ctag(k)
        w.update({
            _q(D, "resourcetype"): _typ((D, "collection"), (C, "addressbook")),
            _q(D, "displayname"): "Telefonanlage",
            _q(C, "addressbook-description"): "Telefonbuch und Nebenstellen der Telefonanlage (nur lesen)",
            _q(CS, "getctag"): t,
            _q(D, "sync-token"): f"https://telefonanlage.local/sync/{t}",
            _q(D, "supported-report-set"): _berichte,
            _q(C, "supported-address-data"):
                lambda el: [ET.SubElement(el, _q(C, "address-data-type"), {"content-type": "text/vcard", "version": v})
                            for v in ("4.0", "3.0")],
            _q(C, "max-resource-size"): "102400",
            _q(D, "getcontenttype"): "httpd/unix-directory",
        })
    return w


def _karte_werte(v, etag, mit_daten):
    w = {_q(D, "getetag"): etag, _q(D, "getcontenttype"): "text/vcard; charset=utf-8",
         _q(D, "resourcetype"): None, _q(D, "getcontentlength"): str(len(v.encode()))}
    if mit_daten:
        w[_q(C, "address-data")] = v
    return w


def _xml(ms, status=207):
    daten = b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(ms, encoding="utf-8")
    return Response(daten, status, mimetype="application/xml", headers={"Cache-Control": "no-store"})


def _wurzel():
    if not request.data:
        return None
    try:
        return ET.fromstring(request.data)
    except ET.ParseError:
        return False


# ------------------------------------------------------------------ Blueprint
def blueprint(server_ip, quelle, erlaubt=lambda: True, verschluesselt=True, name="carddav"):
    """quelle() -> (telefonbuch, nebenstellen)."""
    bp = Blueprint(name, __name__)

    @bp.route("/.well-known/carddav", methods=METHODEN)
    def bekannt():
        return redirect(BASIS, 301)

    @bp.route("/carddav", methods=METHODEN, strict_slashes=False)
    @bp.route("/carddav/<path:pfad>", methods=METHODEN)
    def dav(pfad=""):
        if not erlaubt():
            return Response("Über diese Adresse ausgeschaltet.\n", 403, mimetype="text/plain")
        if request.method == "OPTIONS":
            return Response("", 200, headers={"DAV": "1, 3, addressbook", "Allow": ", ".join(METHODEN[:5])})
        buch, neben = quelle()
        nr_ich, stale = anmelden(neben, verschluesselt)
        if nr_ich is None:
            return _abweisen(stale, verschluesselt)
        pfad = "/carddav/" + pfad
        if request.method not in ("GET", "HEAD", "PROPFIND", "REPORT"):
            return Response("Dieses Adressbuch kann nur gelesen werden.\n", 403, mimetype="text/plain")
        k = karten(buch, neben, server_ip)
        art = "basis" if pfad.rstrip("/") == BASIS.rstrip("/") else "buch" if pfad.rstrip("/") == BUCH.rstrip("/") else "karte"
        if art == "karte":
            m = re.fullmatch(re.escape(BUCH) + r"([^/]+)\.vcf", pfad)
            nr = unquote(m.group(1)) if m else None
            if nr not in k:
                return Response("Nicht gefunden\n", 404, mimetype="text/plain")
        if request.method in ("GET", "HEAD"):
            if art != "karte":
                return Response(f"CardDAV-Adressbuch der Telefonanlage: {BUCH}\n", 200, mimetype="text/plain")
            v, etag = k[nr]
            return Response("" if request.method == "HEAD" else v, 200, mimetype="text/vcard",
                            headers={"ETag": etag, "Cache-Control": "no-store"})
        w = _wurzel()
        if w is False:
            return Response("Ungültiges XML\n", 400, mimetype="text/plain")
        ms = ET.Element(_q(D, "multistatus"))
        if request.method == "PROPFIND":
            gew = _gewuenschte(w)
            tiefe = request.headers.get("Depth", "1")
            if art == "karte":
                v, etag = k[nr]
                _antwort(ms, href(nr), _karte_werte(v, etag, True), gew)
                return _xml(ms)
            _antwort(ms, BASIS if art == "basis" else BUCH, _sammlung_werte(nr_ich, k, art), gew)
            if tiefe != "0":
                if art == "basis":
                    _antwort(ms, BUCH, _sammlung_werte(nr_ich, k, "buch"), gew)
                else:
                    for nr_, (v, etag) in k.items():
                        _antwort(ms, href(nr_), _karte_werte(v, etag, False), gew)
            return _xml(ms)
        # REPORT
        if w is None or art != "buch":
            return Response("REPORT nur auf dem Adressbuch\n", 400, mimetype="text/plain")
        gew = _gewuenschte(w)
        mit_daten = gew is None or _q(C, "address-data") in gew
        if w.tag == _q(C, "addressbook-multiget"):
            for h in w.findall(_q(D, "href")):
                pf = urlparse(unquote(h.text or "")).path
                m = re.fullmatch(re.escape(BUCH) + r"([^/]+)\.vcf", pf)
                nr_ = m.group(1) if m else None
                if nr_ in k:
                    _antwort(ms, href(nr_), _karte_werte(*k[nr_], mit_daten), gew)
                else:
                    r = ET.SubElement(ms, _q(D, "response"))
                    ET.SubElement(r, _q(D, "href")).text = h.text
                    ET.SubElement(r, _q(D, "status")).text = "HTTP/1.1 404 Not Found"
            return _xml(ms)
        if w.tag == _q(C, "addressbook-query"):
            for nr_, (v, etag) in k.items():
                _antwort(ms, href(nr_), _karte_werte(v, etag, mit_daten), gew)
            return _xml(ms)
        if w.tag == _q(D, "sync-collection"):
            jetzt = f"https://telefonanlage.local/sync/{ctag(k)}"
            alt = (w.findtext(_q(D, "sync-token")) or "").strip()
            if alt and alt != jetzt:
                # Kein Änderungsprotokoll: Client soll komplett neu abgleichen
                fehler = ET.Element(_q(D, "error"))
                ET.SubElement(fehler, _q(D, "valid-sync-token"))
                return _xml(fehler, 403)
            if not alt:
                for nr_, (v, etag) in k.items():
                    _antwort(ms, href(nr_), _karte_werte(v, etag, mit_daten), gew)
            ET.SubElement(ms, _q(D, "sync-token")).text = jetzt
            return _xml(ms)
        return Response("Dieser Bericht wird nicht unterstützt\n", 403, mimetype="text/plain")

    return bp
