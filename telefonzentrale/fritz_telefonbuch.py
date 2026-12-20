"""Abgleich des Telefonbuchs der Anlage (astdb „telefonbuch“) mit einem
Telefonbuch der FRITZ!Box – in beide Richtungen.

Drei-Wege-Abgleich: Verglichen werden FRITZ!Box (F), Anlage (L) und der Stand
nach dem letzten erfolgreichen Abgleich (S). Nur so lässt sich unterscheiden,
ob ein Eintrag auf einer Seite neu ist oder auf der anderen gelöscht wurde.

- neu auf einer Seite            → auf der anderen anlegen
- auf einer Seite gelöscht       → auf der anderen löschen
- Name auf einer Seite geändert  → auf der anderen übernehmen
- auf beiden Seiten geändert     → FRITZ!Box gewinnt (wird als Konflikt gemeldet)
- erster Abgleich (S fehlt)      → nur zusammenführen, nichts löschen

Sicherungen: Löschschutz bei auffällig vielen Löschungen oder leerer FRITZ!Box,
Kopie des FRITZ!Box-Telefonbuchs vor jedem Lauf, Zustand wird erst nach
erfolgreichem Schreiben gespeichert.

Aufruf: python3 -m telefonzentrale.fritz_telefonbuch [--loeschen-erlauben]
"""
import fcntl
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from . import kontakte as kontaktquellen
from . import speicher as sp
from .ami import Ami, _lies_geheimnis

KONFIG = os.environ.get("TZ_FRITZ_TELEFONBUCH", "/etc/telefonzentrale/fritzbox-telefonbuch.conf")
AMI_GEHEIMNIS = os.environ.get("TZ_AMI", "/etc/telefonzentrale/ami.conf")
VERZ = os.path.dirname(sp.PFADE["daten"])
STAND = os.path.join(VERZ, "fritz-telefonbuch-stand.json")
STATUS = os.path.join(VERZ, "fritz-telefonbuch-status.json")
SPERRE = os.path.join(VERZ, "fritz-telefonbuch.sperre")
KOPIE = os.path.join(VERZ, "fritz-telefonbuch-kopie.xml")
ERSTE_KOPIE = os.path.join(VERZ, "fritz-telefonbuch-vor-erstem-abgleich.xml")

DIENST = "urn:dslforum-org:service:X_AVM-DE_OnTel:1"
LOESCHSCHUTZ_MIN = 5        # so viele Löschungen gehen immer
LOESCHSCHUTZ_ANTEIL = 0.3   # darüber hinaus höchstens 30 % des letzten Stands


class FritzFehler(Exception):
    pass


class Angehalten(Exception):
    """Abgleich bewusst angehalten (Löschschutz)."""


def eingerichtet():
    return os.path.exists(KONFIG)


def konfig():
    k = _lies_geheimnis(KONFIG)
    for f in ("host", "benutzer", "passwort"):
        if not k.get(f):
            raise FritzFehler(f"In {KONFIG} fehlt „{f}“.")
    k.setdefault("telefonbuch", "0")
    return k


# ---------------------------------------------------------------------
# TR-064
# ---------------------------------------------------------------------
class Fritz:
    def __init__(self, host, benutzer, passwort, zeitlimit=15):
        if not re.fullmatch(r"[A-Za-z0-9.\-]+", host):
            raise FritzFehler("Ungültige FRITZ!Box-Adresse.")
        self.basis = f"http://{host}:49000"
        self.host = host
        pm = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        pm.add_password(None, self.basis, benutzer, passwort)
        self.opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(pm))
        self.zeitlimit = zeitlimit

    def aktion(self, name, **argumente):
        teile = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in argumente.items())
        koerper = ('<?xml version="1.0" encoding="utf-8"?>'
                   '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                   's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                   f'<u:{name} xmlns:u="{DIENST}">{teile}</u:{name}></s:Body></s:Envelope>')
        anfrage = urllib.request.Request(self.basis + "/upnp/control/x_contact", data=koerper.encode("utf-8"),
                                         headers={"Content-Type": 'text/xml; charset="utf-8"',
                                                  "SOAPAction": f'"{DIENST}#{name}"'})
        try:
            with self.opener.open(anfrage, timeout=self.zeitlimit) as r:
                antwort = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise FritzFehler("FRITZ!Box: Anmeldung abgelehnt (Benutzer/Kennwort oder Rechte prüfen).")
            inhalt = e.read().decode("utf-8", "replace")
            m = re.search(r"<errorDescription>([^<]*)</errorDescription>", inhalt)
            raise FritzFehler(f"FRITZ!Box: {name} fehlgeschlagen ({e.code}{': ' + m.group(1) if m else ''}).")
        except (urllib.error.URLError, OSError) as e:
            raise FritzFehler(f"FRITZ!Box nicht erreichbar ({getattr(e, 'reason', e)}).")
        werte = {}
        for el in ET.fromstring(antwort).iter():
            if el.tag.split("}")[-1].startswith("New"):
                werte[el.tag.split("}")[-1]] = el.text or ""
        return werte

    def telefonbuecher(self):
        """{id: name} aller Telefonbücher."""
        erg = {}
        for i in (self.aktion("GetPhonebookList").get("NewPhonebookList") or "").split(","):
            if i.strip().isdigit():
                erg[i.strip()] = self.telefonbuch_xml(i.strip()).find("phonebook").get("name", f"Telefonbuch {i}")
        return erg

    def telefonbuch_xml(self, buch_id):
        url = self.aktion("GetPhonebook", NewPhonebookID=buch_id).get("NewPhonebookURL", "")
        # Die FRITZ!Box liefert eine URL mit Sitzungskennung; nur die eigene Box zulassen
        if not url.startswith((f"http://{self.host}:49000/", f"https://{self.host}:49443/")):
            raise FritzFehler("FRITZ!Box lieferte eine unerwartete Telefonbuch-Adresse.")
        try:
            with urllib.request.urlopen(url.replace("https://", "http://").replace(":49443/", ":49000/"),
                                        timeout=self.zeitlimit) as r:
                roh = r.read()
        except (urllib.error.URLError, OSError) as e:
            raise FritzFehler(f"Telefonbuch konnte nicht geladen werden ({getattr(e, 'reason', e)}).")
        self.roh = roh
        return ET.fromstring(roh)

    def kontakt_speichern(self, buch_id, kontakt):
        # Ohne XML-Kopf liest die FRITZ!Box den Eintrag als Windows-1252 („ü“ → „Ã¼“) UND übersieht
        # <uniqueid> – sie legt dann einen neuen Kontakt an, statt den vorhandenen zu ändern.
        # (Am 20.12.2026 an FRITZ!OS 7.62 nachgeprüft.) Darum immer mit Kopf; Nicht-ASCII zusätzlich
        # als Zeichenreferenz, damit unterwegs kein Zeichensatz eine Rolle spielt.
        daten = ('<?xml version="1.0" encoding="utf-8"?>'
                 + ET.tostring(kontakt, encoding="unicode").encode("ascii", "xmlcharrefreplace").decode("ascii"))
        return self.aktion("SetPhonebookEntryUID", NewPhonebookID=buch_id, NewPhonebookEntryData=daten)

    def kontakt_loeschen(self, buch_id, uid):
        return self.aktion("DeletePhonebookEntryUID", NewPhonebookID=buch_id, NewPhonebookEntryUniqueID=uid)


# ---------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------
def nummer_aus_fritz(text):
    """Nummer aus der FRITZ!Box vereinheitlichen; interne Nummern (**610 …) überspringen."""
    t = (text or "").strip()
    if not t or t[0] in "*#":
        return ""
    n = sp.nummer_normal(t)
    return n if len(re.sub(r"\D", "", n)) >= 3 else ""


MOJIBAKE = re.compile("[ÃÂ][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013\u2014\u2018-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a\u20ac\u2122]")


def mojibake_heilen(text):
    """„Ã¼“ → „ü“ (auch mehrfach verstümmelt), sonst unverändert."""
    t = text or ""
    for _ in range(4):
        if not MOJIBAKE.search(t):
            break
        for zs in ("cp1252", "latin-1"):
            try:
                t = t.encode(zs).decode("utf-8")
                break
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
        else:
            break
    return t


def verstuemmelt(text):
    """Sieht nach kaputten Umlauten aus (auch, wenn Teile schon fehlen: „Ã“ mitten im Namen)."""
    return bool(re.search("[ÃÂ]", text or ""))


def name_aus_fritz(text, nummer):
    return sp.sauberer_name(mojibake_heilen(text or "")) or nummer


def neuer_kontakt(name, nummer):
    k = ET.Element("contact")
    ET.SubElement(k, "category").text = "0"
    ET.SubElement(ET.SubElement(k, "person"), "realName").text = name
    tel = ET.SubElement(k, "telephony", nid="1")
    ET.SubElement(tel, "number", type="mobile" if re.match(r"01[5-7]", nummer) else "home", prio="1", id="0").text = nummer
    ET.SubElement(k, "services")
    ET.SubElement(k, "setup")
    return k


def _nummern_neu_zaehlen(kontakt):
    tel = kontakt.find("telephony")
    if tel is None:
        return
    for i, n in enumerate(tel.findall("number")):
        n.set("id", str(i))
    tel.set("nid", str(len(tel.findall("number"))))


def _json_lesen(pfad, standard):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return standard


def _json_schreiben(pfad, wert):
    sp._atomar_schreiben(pfad, json.dumps(wert, ensure_ascii=False, indent=1), 0o600)


def status():
    return _json_lesen(STATUS, {})


# ---------------------------------------------------------------------
# Abgleich
# ---------------------------------------------------------------------
def abgleichen(loeschen_erlauben=False, fritz=None, ami=None):
    k = konfig()
    buch = k["telefonbuch"]
    fritz = fritz or Fritz(k["host"], k["benutzer"], k["passwort"])
    eigene_ami = ami is None
    ami = ami or Ami(AMI_GEHEIMNIS)
    if eigene_ami:
        ami.__enter__()
    try:
        return _abgleichen(fritz, ami, buch, loeschen_erlauben)
    finally:
        if eigene_ami:
            ami.__exit__(None, None, None)


def _abgleichen(fritz, ami, buch, loeschen_erlauben):
    # --- Stände einlesen -------------------------------------------
    wurzel = fritz.telefonbuch_xml(buch)
    sp._atomar_schreiben(KOPIE, fritz.roh.decode("utf-8", "replace"), 0o600)
    kontakte = {}                       # uid -> Element
    F = {}                              # nummer -> {"name", "uids"}
    namen_uid = {}                      # name -> uid (zum Anhängen neuer Nummern)
    for kt in wurzel.iter("contact"):
        uid = (kt.findtext("uniqueid") or "").strip()
        if not uid:
            continue
        kontakte[uid] = kt
        roh_name = kt.findtext("person/realName") or ""
        for n in kt.findall("telephony/number"):
            nr = nummer_aus_fritz(n.text)
            if not nr:
                continue
            e = F.setdefault(nr, {"name": name_aus_fritz(roh_name, nr), "uids": []})
            if uid not in e["uids"]:
                e["uids"].append(uid)
        namen_uid.setdefault(name_aus_fritz(roh_name, ""), uid)
    L = ami.db_familie("telefonbuch")
    zustand = _json_lesen(STAND, None)
    erstes = zustand is None or zustand.get("telefonbuch") != buch
    S = {} if erstes else zustand.get("eintraege", {})

    if not F and S and not loeschen_erlauben:
        raise Angehalten(f"Das FRITZ!Box-Telefonbuch ist leer, beim letzten Abgleich hatte es {len(S)} Einträge. "
                         "Abgleich angehalten, damit nichts verloren geht.")

    # --- planen -----------------------------------------------------
    plan = {"lokal_setzen": {}, "lokal_loeschen": [], "fritz_neu": {}, "fritz_umbenennen": {},
            "fritz_loeschen": []}
    konflikte = []
    neu_S = {}
    for nr in sorted(set(F) | set(L) | set(S)):
        f = F[nr]["name"] if nr in F else None
        l, s = L.get(nr), S.get(nr)
        if f is not None and l is not None:
            if f == l:
                neu_S[nr] = f
            elif erstes or s is None or l == s:
                plan["lokal_setzen"][nr] = f
                neu_S[nr] = f
                if erstes or s is None:
                    konflikte.append(f"{nr}: unterschiedliche Namen – FRITZ!Box-Name übernommen")
            elif f == s:
                plan["fritz_umbenennen"][nr] = l
                neu_S[nr] = l
            else:
                plan["lokal_setzen"][nr] = f
                neu_S[nr] = f
                konflikte.append(f"{nr}: auf beiden Seiten geändert – FRITZ!Box-Name übernommen")
        elif f is not None:
            if s is None or erstes or f != s:      # neu auf der FRITZ!Box (oder dort geändert → Änderung schlägt Löschung)
                plan["lokal_setzen"][nr] = f
                neu_S[nr] = f
            else:                                   # in der Anlage gelöscht
                plan["fritz_loeschen"].append(nr)
        elif l is not None:
            if s is None or erstes or l != s:      # neu in der Anlage (oder dort geändert)
                plan["fritz_neu"][nr] = l
                neu_S[nr] = l
            else:                                   # auf der FRITZ!Box gelöscht
                plan["lokal_loeschen"].append(nr)

    loeschungen = len(plan["lokal_loeschen"]) + len(plan["fritz_loeschen"])
    grenze = max(LOESCHSCHUTZ_MIN, int(LOESCHSCHUTZ_ANTEIL * len(S)))
    if loeschungen > grenze and not loeschen_erlauben:
        raise Angehalten(f"{loeschungen} Einträge würden gelöscht ({len(plan['lokal_loeschen'])} in der Anlage, "
                         f"{len(plan['fritz_loeschen'])} auf der FRITZ!Box). Das ist mehr als üblich – "
                         "Abgleich angehalten. Bitte prüfen und dann „Löschungen erlauben“.")

    if erstes and not os.path.exists(ERSTE_KOPIE):
        sp._atomar_schreiben(ERSTE_KOPIE, fritz.roh.decode("utf-8", "replace"), 0o600)

    # --- zuerst die FRITZ!Box schreiben ------------------------------
    geaendert, geloescht = set(), set()
    for nr, name in plan["fritz_umbenennen"].items():
        for uid in F[nr]["uids"]:
            kontakte[uid].find("person/realName").text = name
            geaendert.add(uid)
    for nr in plan["fritz_loeschen"]:
        for uid in F[nr]["uids"]:
            kt = kontakte[uid]
            tel = kt.find("telephony")
            for n in list(tel.findall("number")):
                if nummer_aus_fritz(n.text) == nr:
                    tel.remove(n)
            if not any(nummer_aus_fritz(n.text) for n in tel.findall("number")) and \
                    not tel.findall("number") and kt.find("services/email") is None:
                geloescht.add(uid)
            else:
                _nummern_neu_zaehlen(kt)
                geaendert.add(uid)
    # Verstümmelte Umlaute auf der FRITZ!Box (alte Schreibfehler) richtig neu schreiben
    reparatur_fritz = 0
    for uid, kt in kontakte.items():
        el = kt.find("person/realName")
        roh = el.text if el is not None else ""
        if uid in geloescht or not verstuemmelt(roh):
            continue
        heil = mojibake_heilen(roh)
        if verstuemmelt(heil):          # Teile verloren: Namen der Anlage nehmen, falls eindeutig gut
            nrn = [nummer_aus_fritz(n.text) for n in kt.findall("telephony/number")]
            gute = {neu_S.get(nr) for nr in nrn if nr and neu_S.get(nr) and not verstuemmelt(neu_S.get(nr))}
            heil = gute.pop() if len(gute) == 1 else None
        if heil and heil != roh:
            el.text = heil
            geaendert.add(uid)
            reparatur_fritz += 1
    neue = []
    for nr, name in plan["fritz_neu"].items():
        uid = namen_uid.get(name)
        if uid and uid not in geloescht:                    # gleicher Name vorhanden → Nummer dort anhängen
            kt = kontakte[uid]
            tel = kt.find("telephony")
            if tel is None:
                tel = ET.SubElement(kt, "telephony")
            ET.SubElement(tel, "number", type="mobile" if re.match(r"01[5-7]", nr) else "home",
                          prio="0", id="0").text = nr
            _nummern_neu_zaehlen(kt)
            geaendert.add(uid)
        else:
            neue.append(neuer_kontakt(name, nr))
    for uid in sorted(geaendert - geloescht):
        fritz.kontakt_speichern(buch, kontakte[uid])
    for uid in sorted(geloescht):
        fritz.kontakt_loeschen(buch, uid)
    for kt in neue:
        fritz.kontakt_speichern(buch, kt)

    # --- dann die Anlage ---------------------------------------------
    for nr, name in plan["lokal_setzen"].items():
        kontaktquellen.telefonbuch_setzen(ami, nr, name, "FRITZ!Box", alt=L.get(nr))
    for nr in plan["lokal_loeschen"]:
        kontaktquellen.telefonbuch_setzen(ami, nr, None, "FRITZ!Box", alt=L.get(nr))

    _json_schreiben(STAND, {"telefonbuch": buch, "zeit": time.time(), "eintraege": neu_S})
    return {
        "neu_anlage": sum(1 for nr in plan["lokal_setzen"] if nr not in L),
        "geaendert_anlage": sum(1 for nr in plan["lokal_setzen"] if nr in L),
        "geloescht_anlage": len(plan["lokal_loeschen"]),
        "neu_fritz": len(plan["fritz_neu"]),
        "geaendert_fritz": len(plan["fritz_umbenennen"]),
        "geloescht_fritz": len(plan["fritz_loeschen"]),
        "eintraege": len(neu_S),
        "erstes": erstes,
        "konflikte": konflikte[:50],
        "umlaute_repariert_fritz": reparatur_fritz,
    }


def laufen(loeschen_erlauben=False):
    """Ein Abgleich mit Sperre und Statusdatei. Rückgabe: Status-dict."""
    if not eingerichtet():
        st = {"zeit": time.time(), "ok": False, "eingerichtet": False,
              "meldung": "Noch nicht eingerichtet: auf dem MX „sudo fritzbox-telefonbuch-einrichten“ ausführen."}
        return st
    with open(SPERRE, "w") as sperre:
        fcntl.flock(sperre, fcntl.LOCK_EX)
        alt = status()
        try:
            erg = abgleichen(loeschen_erlauben)
            st = {"zeit": time.time(), "ok": True, "eingerichtet": True, "ergebnis": erg,
                  "letzte_aenderung": time.time() if any(erg[k] for k in erg if k.startswith(("neu", "geaendert", "geloescht")))
                  else alt.get("letzte_aenderung"),
                  "meldung": "Abgeglichen."}
        except Angehalten as e:
            st = {"zeit": time.time(), "ok": False, "eingerichtet": True, "angehalten": True, "meldung": str(e)}
        except (FritzFehler, sp.Eingabefehler, OSError, ET.ParseError) as e:
            st = {"zeit": time.time(), "ok": False, "eingerichtet": True, "meldung": str(e)}
        except Exception as e:  # noqa: BLE001 – Status muss immer geschrieben werden
            st = {"zeit": time.time(), "ok": False, "eingerichtet": True, "meldung": f"Unerwarteter Fehler: {type(e).__name__}: {e}"}
        _json_schreiben(STATUS, st)
        return st


def umlaute_reparieren():
    """Einmalig: verstümmelte Umlaute im Telefonbuch aus Google bzw. dem Verlauf wiederherstellen
    und anschließend auf die FRITZ!Box schreiben. Rückgabe: (repariert, offen)."""
    with open(SPERRE, "w") as sperre:
        fcntl.flock(sperre, fcntl.LOCK_EX)
        quellen = {}
        for q in kontaktquellen.QUELLEN:
            quellen.update(kontaktquellen.stand(q).get("eintraege", {}))
        k = konfig()
        fritz = Fritz(k["host"], k["benutzer"], k["passwort"]) if eingerichtet() else None
        F = {}
        if fritz:
            for kt in fritz.telefonbuch_xml(k["telefonbuch"]).iter("contact"):
                for n in kt.findall("telephony/number"):
                    nr = nummer_aus_fritz(n.text)
                    if nr:
                        F[nr] = sp.sauberer_name(kt.findtext("person/realName") or "") or nr
        repariert, offen = 0, 0
        with Ami(AMI_GEHEIMNIS) as ami:
            L = ami.db_familie("telefonbuch")
            zustand = _json_lesen(STAND, None)
            for nr, name in L.items():
                if not verstuemmelt(name):
                    continue
                gut = quellen.get(nr) if quellen.get(nr) and not verstuemmelt(quellen.get(nr)) else None
                if not gut:
                    gut = next((e["neu"] for e in kontaktquellen.verlauf(nr, 5000)
                                if e["neu"] and not verstuemmelt(e["neu"])), None)
                if not gut:
                    heil = mojibake_heilen(name)
                    gut = heil if not verstuemmelt(heil) else None
                if not gut:
                    offen += 1
                    continue
                kontaktquellen.telefonbuch_setzen(ami, nr, gut, "Reparatur: Umlaute", alt=name)
                # Stand = FRITZ-Fassung → der nächste Abgleich sieht „nur in der Anlage geändert“
                # und schreibt den richtigen Namen auf die FRITZ!Box
                if zustand and nr in F:
                    zustand.setdefault("eintraege", {})[nr] = F[nr]
                repariert += 1
            if zustand:
                _json_schreiben(STAND, zustand)
    return repariert, offen


if __name__ == "__main__":
    if "--umlaute-reparieren" in sys.argv:
        r, o = umlaute_reparieren()
        print(f"Umlaute repariert: {r}, nicht automatisch lösbar: {o}")
    st = laufen("--loeschen-erlauben" in sys.argv)
    e = st.get("ergebnis", {})
    print(st["meldung"], {k: v for k, v in e.items() if isinstance(v, (int, bool))})
    # Danach das LDAP-Verzeichnis für die Telefone nachziehen (falls eingerichtet)
    from . import ldap_verzeichnis
    ldap_ok, ldap_meldung = ldap_verzeichnis.laufen()
    print(ldap_meldung)
    sys.exit(0 if (st["ok"] or not st.get("eingerichtet", True)) and ldap_ok else 1)
