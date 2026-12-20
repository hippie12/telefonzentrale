"""Fernkonfiguration (Remote Provisioning) für Linphone.

Je Nebenstelle ein geheimer Link. Linphone holt darüber beim Einrichten und
bei jedem Start eine XML-Konfiguration (lpconfig) mit SIP-Konto, Passwort und
– falls eingerichtet – dem LDAP-Telefonbuch.
Gespeichert in /var/lib/telefonzentrale/bereitstellung.json:
  {"http_erlaubt": bool, "links": {nr: {"token", "erstellt", "abrufe": [[zeit, ip, weg], …]}}}
"""
import fcntl
import hmac
import json
import os
import secrets
import time
from xml.sax.saxutils import escape

from . import speicher as sp
from . import ldap_verzeichnis as lv

DATEI = os.path.join(os.path.dirname(sp.PFADE["daten"]), "bereitstellung.json")
HTTP_PORT = 8080
_fehlversuche = {}   # ip -> [zeit, …]  (ein Worker, darum reicht der Speicher)


def _laden():
    try:
        with open(DATEI, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d.setdefault("http_erlaubt", False)
    d.setdefault("links", {})
    return d


def _speichern(d):
    tmp = DATEI + ".neu"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATEI)


def _aendern(fn):
    with open(DATEI + ".sperre", "w") as s:
        fcntl.flock(s, fcntl.LOCK_EX)
        d = _laden()
        erg = fn(d)
        _speichern(d)
        return erg


def stand():
    return _laden()


def link(nr):
    return _laden()["links"].get(nr)


def link_erzeugen(nr):
    """Neuen Link (ein alter wird ungültig)."""
    def f(d):
        d["links"][nr] = {"token": secrets.token_urlsafe(24), "erstellt": time.time(), "abrufe": []}
        return d["links"][nr]
    return _aendern(f)


def link_loeschen(nr):
    _aendern(lambda d: d["links"].pop(nr, None))


def http_erlauben(an):
    _aendern(lambda d: d.__setitem__("http_erlaubt", bool(an)))


def gesperrt(ip):
    jetzt = time.time()
    v = [t for t in _fehlversuche.get(ip, []) if jetzt - t < 600]
    _fehlversuche[ip] = v
    return len(v) >= 20


def nebenstelle_zum_token(token, ip, weg):
    """Nebenstelle zum Token oder None; merkt Abruf bzw. Fehlversuch."""
    if gesperrt(ip):
        return None
    d = _laden()
    treffer = None
    for nr, l in d["links"].items():
        if hmac.compare_digest(l.get("token", ""), token or ""):
            treffer = nr
    if treffer is None:
        _fehlversuche.setdefault(ip, []).append(time.time())
        return None

    def f(d):
        l = d["links"].get(treffer)
        if l:
            l["abrufe"] = ([[time.time(), ip, weg]] + l.get("abrufe", []))[:10]
    _aendern(f)
    return treffer


def _eintrag(name, wert):
    return f'    <entry name="{name}" overwrite="true">{escape(str(wert))}</entry>'


def xml(nr, n, server, kontakte_url=None):
    """lpconfig-XML für eine Nebenstelle."""
    name = sp.sauberer_name(n.get("name")) or f"Nebenstelle {nr}"
    abschnitte = [
        ("sip", [("default_proxy", 0)]),
        ("proxy_0", [("reg_proxy", f"<sip:{server};transport=udp>"),
                     ("reg_route", f"<sip:{server};transport=udp;lr>"),
                     ("reg_identity", f'"{name}" <sip:{nr}@{server}>'),
                     ("reg_expires", 3600), ("reg_sendregister", 1), ("publish", 0),
                     ("dial_escape_plus", 0), ("quality_reporting_enabled", 0)]),
        ("auth_info_0", [("username", nr), ("userid", nr), ("passwd", n["passwort"]),
                         ("domain", server), ("realm", "")]),
    ]
    if kontakte_url:
        # Kontaktliste (vCards) beim Start laden – erscheint in Linphone unter „Kontakte“
        abschnitte.append(("misc", [("contacts-vcard-list", kontakte_url)]))
    if lv.eingerichtet():
        try:
            k = lv.konfig()
            abschnitte.append(("remote_contact_directory_0", [
                ("enabled", 1), ("type", "ldap"), ("uri", f"ldap://{server}:389"),
                ("timeout", 5), ("min_characters", 2), ("results_limit", 50), ("delay", 500),
                ("ldap_auth_method", 1), ("ldap_bind_dn", k["lese_dn"]), ("ldap_password", k["lese_passwort"]),
                ("ldap_base_object", lv.ZWEIG), ("ldap_filter", "(|(cn=*%s*)(telephoneNumber=*%s*))"),
                ("ldap_name_attribute", "cn"), ("ldap_sip_attribute", "telephoneNumber"),
                ("ldap_sip_domain", server), ("ldap_use_tls", 0), ("ldap_use_sal", 0),
                ("ldap_verify_server_certificates", 0), ("ldap_debug", 0)]))
        except lv.LdapFehler:
            pass
    z = ['<?xml version="1.0" encoding="UTF-8"?>',
         '<config xmlns="http://www.linphone.org/xsds/lpconfig.xsd" '
         'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
         'xsi:schemaLocation="http://www.linphone.org/xsds/lpconfig.xsd lpconfig.xsd">']
    for abschnitt, eintraege in abschnitte:
        z.append(f'  <section name="{abschnitt}">')
        z += [_eintrag(a, b) for a, b in eintraege]
        z.append("  </section>")
    z.append("</config>")
    return "\n".join(z) + "\n"


def antwort(token, ip, weg, server):
    """(status, inhalt) für einen Abruf – gemeinsam für HTTPS und HTTP."""
    nr = nebenstelle_zum_token(token, ip, weg)
    if nr is None:
        return 404, "Nicht gefunden\n"
    n = sp.laden()["nebenstellen"].get(nr)
    if not n:
        return 404, "Nicht gefunden\n"
    basis = f"https://{server}:8443" if weg == "https" else f"http://{server}:{HTTP_PORT}"
    return 200, xml(nr, n, server, f"{basis}/bereitstellung/{token}/kontakte.vcf")


def kontakte(token, ip, weg, server, quelle):
    """(status, vCard-Liste) zum Token – Telefonbuch und Nebenstellen."""
    from . import carddav
    if nebenstelle_zum_token(token, ip, weg + "-kontakte") is None:
        return 404, "Nicht gefunden\n"
    buch, neben = quelle()
    return 200, "".join(v for v, _ in carddav.karten(buch, neben, server).values())


def qr_svg(text):
    """QR-Code als SVG (python3-qrcode), sonst None."""
    try:
        import io
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    puffer = io.BytesIO()
    qrcode.make(text, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=8, border=2).save(puffer)
    return puffer.getvalue()
