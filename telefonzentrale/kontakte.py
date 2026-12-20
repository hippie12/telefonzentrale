"""Weitere Kontaktquellen (Google, Microsoft/Outlook.com), Vorschläge mit
Freigabe und Versionsverlauf des Telefonbuchs.

Grundsätze
- Google und Microsoft sind reine Quellen: Es wird nur gelesen (Rechte
  contacts.readonly bzw. Contacts.Read), dort wird nie etwas geändert.
- Berücksichtigt werden nur Kontakte einer Gruppe (Google-Label bzw.
  Outlook-Kategorie), Standard „Telefonanlage“.
- Nichts geht ohne Freigabe ins Telefonbuch: Ein Abruf speichert nur den
  Stand der Quelle. Die Vorschläge (neu / Name ändern / entfernt) werden beim
  Anzeigen aus Quelle, Telefonbuch und abgelehnten Vorschlägen berechnet.
  Abgelehnte Vorschläge kommen erst wieder, wenn sich der Wert in der Quelle
  erneut ändert.
- Jede Änderung am Telefonbuch – gleich woher – landet im Verlauf und kann
  wiederhergestellt werden.

Aufruf (Timer): python3 -m telefonzentrale.kontakte abrufen
"""
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import speicher as sp

VERZ = os.path.join(os.path.dirname(sp.PFADE["daten"]), "quellen")
VERLAUF = os.path.join(os.path.dirname(sp.PFADE["daten"]), "telefonbuch-verlauf.jsonl")
ABGELEHNT = os.path.join(VERZ, "abgelehnt.json")
VERLAUF_MAX = 5000

QUELLEN = {"google": "Google Kontakte", "microsoft": "Outlook.com-Kontakte"}

GOOGLE_SCOPE = "https://www.googleapis.com/auth/contacts.readonly"
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_REDIRECT = "http://127.0.0.1:8765/"
MS_BASIS = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
MS_SCOPE = "Contacts.Read offline_access"


class QuellenFehler(Exception):
    pass


# ---------------------------------------------------------------------
# Dateien
# ---------------------------------------------------------------------
def _lesen(pfad, standard):
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return standard


def _schreiben(pfad, wert):
    os.makedirs(os.path.dirname(pfad), mode=0o700, exist_ok=True)
    sp._atomar_schreiben(pfad, json.dumps(wert, ensure_ascii=False, indent=1), 0o600)


def zugang_pfad(q):
    return os.path.join(VERZ, f"{q}-zugang.json")


def stand_pfad(q):
    return os.path.join(VERZ, f"{q}-stand.json")


def eingerichtet(q):
    return os.path.exists(zugang_pfad(q))


def stand(q):
    return _lesen(stand_pfad(q), {})


# ---------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------
def _http(url, daten=None, token=None, zeitlimit=20):
    kopf = {"Accept": "application/json"}
    if token:
        kopf["Authorization"] = f"Bearer {token}"
    koerper = None
    if daten is not None:
        koerper = urllib.parse.urlencode(daten).encode()
        kopf["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=koerper, headers=kopf), timeout=zeitlimit) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            inhalt = json.loads(e.read().decode("utf-8", "replace"))
        except ValueError:
            inhalt = {}
        fehler = inhalt.get("error")
        if isinstance(fehler, dict):
            fehler = fehler.get("message") or fehler.get("status")
        beschreibung = inhalt.get("error_description", "")
        raise QuellenFehler(f"HTTP {e.code}: {fehler or ''} {beschreibung}".strip(), ) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise QuellenFehler(f"Keine Verbindung ({getattr(e, 'reason', e)})") from None


# ---------------------------------------------------------------------
# Anmeldung (für das Einrichtungswerkzeug)
# ---------------------------------------------------------------------
def google_anmeldelink(client_id):
    """Gibt (Link, Prüfwert, Zustand) für die Anmeldung zurück (PKCE)."""
    pruef = secrets.token_urlsafe(48)
    herausf = base64.urlsafe_b64encode(hashlib.sha256(pruef.encode()).digest()).rstrip(b"=").decode()
    zustand = secrets.token_urlsafe(16)
    link = GOOGLE_AUTH + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": GOOGLE_REDIRECT, "response_type": "code",
        "scope": GOOGLE_SCOPE, "access_type": "offline", "prompt": "consent",
        "code_challenge": herausf, "code_challenge_method": "S256", "state": zustand})
    return link, pruef, zustand


def google_code_tauschen(client_id, client_secret, adresse, pruef, zustand):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(adresse.strip()).query)
    if q.get("error"):
        raise QuellenFehler(f"Google meldet: {q['error'][0]}")
    if q.get("state", [""])[0] != zustand or not q.get("code"):
        raise QuellenFehler("Die eingefügte Adresse passt nicht zu dieser Anmeldung (bitte die komplette Adresse kopieren).")
    t = _http(GOOGLE_TOKEN, {"client_id": client_id, "client_secret": client_secret, "code": q["code"][0],
                             "code_verifier": pruef, "redirect_uri": GOOGLE_REDIRECT, "grant_type": "authorization_code"})
    if not t.get("refresh_token"):
        raise QuellenFehler("Google hat keinen dauerhaften Schlüssel geliefert (refresh_token fehlt).")
    return t["refresh_token"]


def microsoft_geraetecode(client_id):
    return _http(MS_BASIS + "/devicecode", {"client_id": client_id, "scope": MS_SCOPE})


def microsoft_warten(client_id, geraet):
    ende = time.time() + int(geraet.get("expires_in", 900))
    pause = int(geraet.get("interval", 5))
    while time.time() < ende:
        time.sleep(pause)
        try:
            t = _http(MS_BASIS + "/token", {"client_id": client_id, "device_code": geraet["device_code"],
                                            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
            return t["refresh_token"]
        except QuellenFehler as e:
            if "authorization_pending" in str(e):
                continue
            if "slow_down" in str(e):
                pause += 5
                continue
            raise
    raise QuellenFehler("Zeit für die Anmeldung abgelaufen.")


# ---------------------------------------------------------------------
# Kontakte holen
# ---------------------------------------------------------------------
def _eintraege_aus(paare):
    """[(name, nummer_roh)] → {nummer: name}; erste Nennung gewinnt."""
    erg = {}
    for name, roh in paare:
        t = (roh or "").strip()
        if not t or t[0] in "*#":
            continue
        nr = sp.nummer_normal(t)
        if len(re.sub(r"\D", "", nr)) < 3:
            continue
        erg.setdefault(nr, sp.sauberer_name(name or "") or nr)
    return erg


def google_holen(z):
    token = _http(GOOGLE_TOKEN, {"client_id": z["client_id"], "client_secret": z["client_secret"],
                                 "refresh_token": z["refresh_token"], "grant_type": "refresh_token"})["access_token"]
    gruppen = _http("https://people.googleapis.com/v1/contactGroups?pageSize=1000", token=token).get("contactGroups", [])
    gesucht = z.get("gruppe", "Telefonanlage").strip().lower()
    gruppe = next((g for g in gruppen if gesucht in ((g.get("name") or "").lower(), (g.get("formattedName") or "").lower())), None)
    if not gruppe:
        raise QuellenFehler(f"Label „{z.get('gruppe')}“ gibt es in Google Kontakte nicht.")
    mitglieder = _http(f"https://people.googleapis.com/v1/{gruppe['resourceName']}?maxMembers=5000",
                       token=token).get("memberResourceNames", [])
    paare = []
    for i in range(0, len(mitglieder), 200):
        teil = "&".join("resourceNames=" + urllib.parse.quote(m, safe="") for m in mitglieder[i:i + 200])
        antwort = _http(f"https://people.googleapis.com/v1/people:batchGet?{teil}&personFields=names,phoneNumbers", token=token)
        for r in antwort.get("responses", []):
            p = r.get("person") or {}
            name = next((n.get("displayName") for n in p.get("names", []) if n.get("displayName")), "")
            for t in p.get("phoneNumbers", []):
                paare.append((name, t.get("canonicalForm") or t.get("value")))
    return _eintraege_aus(paare)


def microsoft_holen(z):
    t = _http(MS_BASIS + "/token", {"client_id": z["client_id"], "refresh_token": z["refresh_token"],
                                    "grant_type": "refresh_token", "scope": MS_SCOPE})
    if t.get("refresh_token") and t["refresh_token"] != z["refresh_token"]:
        z["refresh_token"] = t["refresh_token"]          # Microsoft erneuert den Schlüssel bei jeder Nutzung
        _schreiben(zugang_pfad("microsoft"), z)
    gesucht = z.get("gruppe", "Telefonanlage").strip().lower()
    url = ("https://graph.microsoft.com/v1.0/me/contacts?$top=500"
           "&$select=displayName,homePhones,businessPhones,mobilePhone,categories")
    paare, seiten = [], 0
    while url and seiten < 40:
        antwort = _http(url, token=t["access_token"])
        for k in antwort.get("value", []):
            if gesucht not in [c.lower() for c in k.get("categories") or []]:
                continue
            for nr in [k.get("mobilePhone")] + (k.get("homePhones") or []) + (k.get("businessPhones") or []):
                paare.append((k.get("displayName"), nr))
        url = antwort.get("@odata.nextLink")
        seiten += 1
    return _eintraege_aus(paare)


HOLEN = {"google": google_holen, "microsoft": microsoft_holen}


def abrufen(q, holen=None):
    """Stand einer Quelle abrufen und speichern. Ändert nie das Telefonbuch."""
    alt = stand(q)
    try:
        neu = (holen or HOLEN[q])(_lesen(zugang_pfad(q), {}))
    except QuellenFehler as e:
        st = dict(alt, zeit=time.time(), ok=False, meldung=str(e))
        _schreiben(stand_pfad(q), st)
        return st
    if alt.get("eintraege") and not neu:
        st = dict(alt, zeit=time.time(), ok=False,
                  meldung="Die Gruppe ist plötzlich leer – zur Sicherheit wird der alte Stand behalten.")
        _schreiben(stand_pfad(q), st)
        return st
    entfernt = dict(alt.get("entfernt", {}))
    for nr, name in (alt.get("eintraege") or {}).items():
        if nr not in neu:
            entfernt[nr] = name
    for nr in neu:
        entfernt.pop(nr, None)
    st = {"zeit": time.time(), "ok": True, "meldung": f"{len(neu)} Nummern in der Gruppe.",
          "eintraege": neu, "entfernt": entfernt}
    _schreiben(stand_pfad(q), st)
    return st


# ---------------------------------------------------------------------
# Vorschläge
# ---------------------------------------------------------------------
def _schluessel(q, art, nr, wert):
    return f"{q}|{art}|{nr}|{wert}"


def vorschlag_id(schluessel):
    return hashlib.sha256(schluessel.encode()).hexdigest()[:16]


def vorschlaege(telefonbuch):
    """Aktuelle Vorschläge aus allen eingerichteten Quellen."""
    abgelehnt = _lesen(ABGELEHNT, {})
    erg = []
    for q in QUELLEN:
        if not eingerichtet(q):
            continue
        s = stand(q)
        for nr, name in sorted((s.get("eintraege") or {}).items(), key=lambda x: x[1].lower()):
            lokal = telefonbuch.get(nr)
            if lokal == name:
                continue
            art = "neu" if lokal is None else "aendern"
            k = _schluessel(q, art, nr, name)
            if k not in abgelehnt:
                erg.append({"id": vorschlag_id(k), "schluessel": k, "quelle": q, "art": art,
                            "nummer": nr, "lokal": lokal, "vorschlag": name})
        for nr, name in sorted((s.get("entfernt") or {}).items()):
            if telefonbuch.get(nr) == name:
                k = _schluessel(q, "entfernt", nr, name)
                if k not in abgelehnt:
                    erg.append({"id": vorschlag_id(k), "schluessel": k, "quelle": q, "art": "entfernt",
                                "nummer": nr, "lokal": name, "vorschlag": None})
    return erg


def ablehnen(schluessel):
    a = _lesen(ABGELEHNT, {})
    a[schluessel] = time.time()
    if len(a) > 5000:                                   # Älteste vergessen
        a = dict(sorted(a.items(), key=lambda x: x[1])[-5000:])
    _schreiben(ABGELEHNT, a)


def annehmen(ami, v, name=None):
    """Vorschlag übernehmen; name = von Hand geänderter Name (optional)."""
    quelle = f"{QUELLEN[v['quelle']]} (Vorschlag)"
    if v["art"] == "entfernt":
        telefonbuch_setzen(ami, v["nummer"], None, quelle, alt=v["lokal"])
        return
    name = sp.sauberer_name(name or "") or v["vorschlag"]
    if name != v["vorschlag"]:
        # Von Hand geändert: dieselbe Quell-Fassung nicht erneut vorschlagen –
        # weder als „neu“ noch (weil der Name jetzt abweicht) als „Name geändert“
        ablehnen(v["schluessel"])
        ablehnen(_schluessel(v["quelle"], "aendern", v["nummer"], v["vorschlag"]))
        quelle = f"{QUELLEN[v['quelle']]} (Vorschlag, Name angepasst)"
    telefonbuch_setzen(ami, v["nummer"], name, quelle, alt=v["lokal"])


# ---------------------------------------------------------------------
# Verlauf
# ---------------------------------------------------------------------
def verlauf_eintragen(nr, alt, neu, quelle):
    if alt == neu:
        return
    os.makedirs(os.path.dirname(VERLAUF), exist_ok=True)
    zeile = json.dumps({"zeit": time.time(), "nummer": nr, "alt": alt, "neu": neu, "quelle": quelle},
                       ensure_ascii=False)
    fd = os.open(VERLAUF, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(zeile + "\n")


def verlauf(nummer=None, anzahl=300):
    try:
        with open(VERLAUF, encoding="utf-8") as f:
            zeilen = f.readlines()
    except FileNotFoundError:
        return []
    if len(zeilen) > VERLAUF_MAX + 500:                 # gelegentlich kürzen
        zeilen = zeilen[-VERLAUF_MAX:]
        sp._atomar_schreiben(VERLAUF, "".join(zeilen), 0o600)
    erg = []
    for z in reversed(zeilen):
        try:
            e = json.loads(z)
        except ValueError:
            continue
        if nummer is None or e.get("nummer") == nummer:
            erg.append(e)
            if len(erg) >= anzahl:
                break
    return erg


def verlauf_ausgangsstand(telefonbuch):
    """Einmalig: aktuellen Stand als Ausgangspunkt des Verlaufs festhalten."""
    if os.path.exists(VERLAUF):
        return
    for nr, name in sorted(telefonbuch.items()):
        verlauf_eintragen(nr, None, name, "Ausgangsstand")
    if not telefonbuch:
        open(VERLAUF, "a").close()


def telefonbuch_setzen(ami, nr, name, quelle, alt=...):
    """Einzige Stelle, die das Telefonbuch ändert – mit Verlaufseintrag.
    name=None löscht. alt kann mitgegeben werden, sonst wird er gelesen."""
    if alt is ...:
        alt = ami.db_familie("telefonbuch").get(nr)
    if name is None:
        ami.db_loeschen("telefonbuch", nr)
    else:
        ami.db_setzen("telefonbuch", nr, name)
    verlauf_eintragen(nr, alt, name, quelle)


if __name__ == "__main__":
    if sys.argv[1:2] == ["abrufen"]:
        fehler = False
        for q in QUELLEN:
            if eingerichtet(q):
                st = abrufen(q)
                print(f"{QUELLEN[q]}: {st['meldung']}")
                fehler |= not st["ok"]
        sys.exit(1 if fehler else 0)
    print("Aufruf: python3 -m telefonzentrale.kontakte abrufen")
