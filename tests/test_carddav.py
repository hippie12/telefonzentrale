"""Test: CardDAV-Adressbuch (nur lesen) mit Digest-Anmeldung, ohne Asterisk.

Aufruf (Linux, im Projektordner):  python3 tests/test_carddav.py
"""
import hashlib
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

TMP = tempfile.mkdtemp(prefix="cdtest-")
os.environ["TZ_DATEN"] = os.path.join(TMP, "daten.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from flask import Flask  # noqa: E402
from telefonzentrale import carddav as cd  # noqa: E402

BUCH = {"0821111111": "Oma; Erna", "01702222222": "Praxis Dr. Müller, Allgemeinmedizin und Naturheilverfahren (Hausarztpraxis)", "*610": "x"}
NEBEN = {"11": {"name": "PC", "passwort": "geheim11"}}
app = Flask(__name__)
app.register_blueprint(cd.blueprint("192.168.178.155", lambda: (dict(BUCH), dict(NEBEN)), verschluesselt=False))
c = app.test_client()


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


def digest(methode, pfad, nr="11", pw="geheim11", body=None, tiefe="1"):
    r = c.open(pfad, method=methode, data=body, headers={"Depth": tiefe})
    if r.status_code != 401:
        return r
    nonce = re.search(r'nonce="([^"]+)"', r.headers.get_all("WWW-Authenticate")[0]).group(1)
    ha1, ha2 = md5(f"{nr}:{cd.REALM}:{pw}"), md5(f"{methode}:{pfad}")
    antw = md5(f"{ha1}:{nonce}:00000001:abc:auth:{ha2}")
    kopf = (f'Digest username="{nr}", realm="{cd.REALM}", nonce="{nonce}", uri="{pfad}", '
            f'qop=auth, nc=00000001, cnonce="abc", response="{antw}", algorithm=MD5')
    return c.open(pfad, method=methode, data=body, headers={"Depth": tiefe, "Authorization": kopf})


r = c.open("/carddav/", method="PROPFIND")
pruef("ohne Anmeldung 401 mit Digest, kein Basic über HTTP",
      r.status_code == 401 and any(h.startswith("Digest") for h in r.headers.get_all("WWW-Authenticate"))
      and not any(h.startswith("Basic") for h in r.headers.get_all("WWW-Authenticate")))
pruef("falsches Passwort abgewiesen", digest("PROPFIND", "/carddav/", pw="falsch").status_code == 401)
r = digest("PROPFIND", "/carddav/", body=b'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav"><d:prop><d:current-user-principal/><c:addressbook-home-set/></d:prop></d:propfind>')
pruef("Erkennung: Principal und Adressbuch-Ordner", r.status_code == 207 and b"/carddav/telefonbuch/" in r.data)
r = digest("PROPFIND", "/carddav/telefonbuch/", tiefe="1",
           body=b'<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/"><d:prop><d:getetag/><cs:getctag/><d:resourcetype/></d:prop></d:propfind>')
x = ET.fromstring(r.data)
hrefs = [h.text for h in x.iter("{DAV:}href")]
pruef("Adressbuch listet 3 Karten (Sondernummer weg) mit ETags", r.status_code == 207 and len(hrefs) == 4
      and b"addressbook" in r.data and len([e for e in x.iter("{DAV:}getetag") if e.text]) == 3)
r = digest("REPORT", "/carddav/telefonbuch/", body=('<c:addressbook-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav">'
           '<d:prop><d:getetag/><c:address-data/></d:prop><d:href>/carddav/telefonbuch/0821111111.vcf</d:href>'
           '<d:href>/carddav/telefonbuch/gibtsnicht.vcf</d:href></c:addressbook-multiget>').encode())
daten = [a.text for a in ET.fromstring(r.data).iter("{urn:ietf:params:xml:ns:carddav}address-data")]
pruef("multiget liefert vCard, Sonderzeichen maskiert, unbekannte 404",
      len(daten) == 1 and r"FN:Oma\; Erna" in daten[0] and "TEL;TYPE=voice:0821111111" in daten[0] and b"404" in r.data)
r = digest("GET", "/carddav/telefonbuch/01702222222.vcf")
pruef("GET einer Karte", r.status_code == 200 and "FN:Praxis Dr. Müller\\, Allgemeinmedizin" in r.get_data(as_text=True))
lang = cd.vcard("1", "Ä" * 60, "Telefonbuch", "x")
pruef("lange Zeilen nach 75 Bytes gefaltet (auch Umlaute)", "\r\n " in lang and all(len(z.encode()) <= 75 for z in lang.split("\r\n")))
r = digest("REPORT", "/carddav/telefonbuch/", body=b'<d:sync-collection xmlns:d="DAV:"><d:sync-token/><d:prop><d:getetag/></d:prop></d:sync-collection>')
tok = ET.fromstring(r.data).findtext("{DAV:}sync-token")
pruef("sync-collection: erster Abgleich mit Token", r.status_code == 207 and tok and r.data.count(b"<d:response>") == 3)
body = f'<d:sync-collection xmlns:d="DAV:"><d:sync-token>{tok}</d:sync-token><d:prop><d:getetag/></d:prop></d:sync-collection>'.encode()
pruef("gleicher Token: keine Änderungen", digest("REPORT", "/carddav/telefonbuch/", body=body).data.count(b"<d:response>") == 0)
BUCH["0821111111"] = "Erna"
pruef("nach Änderung: Token ungültig → Client gleicht neu ab", digest("REPORT", "/carddav/telefonbuch/", body=body).status_code == 403)
pruef("schreiben verboten (PUT/DELETE)", digest("PUT", "/carddav/telefonbuch/neu.vcf", body=b"BEGIN:VCARD").status_code == 403
      and digest("DELETE", "/carddav/telefonbuch/0821111111.vcf").status_code == 403)
pruef(".well-known leitet um", c.get("/.well-known/carddav").status_code == 301)
print("ALLE TESTS BESTANDEN")
