"""Telefonbuch und Nebenstellen ins LDAP-Verzeichnis spiegeln (für Telefone).

Das Verzeichnis ist nur eine Kopie: Quelle ist immer das Telefonbuch der
Anlage (astdb „telefonbuch“) plus die Nebenstellen. Einträge liegen unter
ou=telefonbuch,dc=telefonanlage,dc=local als inetOrgPerson:
  uid=<nummer>, cn/sn/displayName=<name>, telephoneNumber=<nummer>,
  ou=Telefonbuch|Nebenstellen
Geschrieben wird nur, was sich geändert hat.
"""
import os
import re
import sys

from . import speicher as sp
from .ami import Ami

KONFIG = os.environ.get("TZ_LDAP", "/etc/telefonzentrale/ldap.conf")
AMI_GEHEIMNIS = os.environ.get("TZ_AMI", "/etc/telefonzentrale/ami.conf")
BASIS = "dc=telefonanlage,dc=local"
ZWEIG = f"ou=telefonbuch,{BASIS}"
ADRESSE = os.environ.get("TZ_LDAP_ADRESSE", "ldap://127.0.0.1")


class LdapFehler(Exception):
    pass


def eingerichtet():
    return os.path.exists(KONFIG)


def konfig():
    k = {}
    try:
        with open(KONFIG, encoding="utf-8") as f:
            for z in f:
                z = z.strip()
                if z and not z.startswith((";", "#")) and "=" in z:
                    a, b = z.split("=", 1)
                    k[a.strip()] = b.strip()
    except OSError as e:
        raise LdapFehler(f"{KONFIG} nicht lesbar: {e}") from e
    for f in ("lese_dn", "lese_passwort", "schreib_dn", "schreib_passwort"):
        if not k.get(f):
            raise LdapFehler(f"In {KONFIG} fehlt „{f}“.")
    return k


def _wert(text):
    """Name für LDAP: keine Steuerzeichen, nicht leer, höchstens 64 Zeichen."""
    t = re.sub(r"[\x00-\x1f\x7f]", "", str(text or "")).strip()
    return t[:64]


def soll_eintraege(telefonbuch, nebenstellen):
    """{nummer: (name, art)} – Nebenstellen gewinnen bei gleicher Nummer."""
    soll = {}
    for nr, name in telefonbuch.items():
        if re.fullmatch(r"\+?[0-9]{2,25}", nr):
            soll[nr] = (_wert(name) or nr, "Telefonbuch")
    for nr, n in nebenstellen.items():
        soll[nr] = (_wert(n.get("name")) or f"Nebenstelle {nr}", "Nebenstellen")
    return soll


def _attribute(nr, name, art):
    return {"objectClass": ["top", "person", "organizationalPerson", "inetOrgPerson"],
            "uid": nr, "cn": name, "sn": name, "displayName": name,
            "telephoneNumber": nr, "ou": art}


def spiegeln(telefonbuch, nebenstellen, verbindung=None):
    """Verzeichnis auf den Soll-Stand bringen. Rückgabe: Zähler."""
    import ldap3  # erst hier: Weboberfläche läuft auch ohne das Paket
    eigene = verbindung is None
    if eigene:
        k = konfig()
        verbindung = ldap3.Connection(ldap3.Server(ADRESSE, connect_timeout=5), k["schreib_dn"],
                                      k["schreib_passwort"], receive_timeout=10, raise_exceptions=True)
        try:
            verbindung.bind()
        except ldap3.core.exceptions.LDAPException as e:
            raise LdapFehler(f"Anmeldung am LDAP-Verzeichnis fehlgeschlagen: {e}") from e
    try:
        verbindung.search(ZWEIG, "(objectClass=inetOrgPerson)", ldap3.LEVEL,
                          attributes=["uid", "cn", "ou"], paged_size=1000)
        ist = {}
        for e in verbindung.entries:
            uid = str(e.uid.value) if e.uid else None
            if uid:
                ist[uid] = (str(e.cn.value), str(e.ou.value) if e.ou else "", e.entry_dn)
        soll = soll_eintraege(telefonbuch, nebenstellen)
        erg = {"neu": 0, "geaendert": 0, "entfernt": 0, "gesamt": len(soll)}
        for nr, (name, art) in soll.items():
            dn = f"uid={ldap3.utils.dn.escape_rdn(nr)},{ZWEIG}"
            if nr not in ist:
                verbindung.add(dn, attributes=_attribute(nr, name, art))
                erg["neu"] += 1
            elif ist[nr][:2] != (name, art):
                verbindung.modify(ist[nr][2], {a: [(ldap3.MODIFY_REPLACE, [v])] for a, v in
                                               (("cn", name), ("sn", name), ("displayName", name), ("ou", art))})
                erg["geaendert"] += 1
        for nr, (_, _, dn) in ist.items():
            if nr not in soll:
                verbindung.delete(dn)
                erg["entfernt"] += 1
        return erg
    except ldap3.core.exceptions.LDAPException as e:
        raise LdapFehler(f"LDAP: {e}") from e
    finally:
        if eigene:
            verbindung.unbind()


def laufen():
    """Einmal spiegeln (für Zeitgeber und Weboberfläche). Rückgabe: (ok, meldung)."""
    if not eingerichtet():
        return True, "LDAP-Verzeichnis nicht eingerichtet."
    try:
        with Ami(AMI_GEHEIMNIS) as a:
            buch = a.db_familie("telefonbuch")
        erg = spiegeln(buch, sp.laden()["nebenstellen"])
        return True, (f"LDAP: {erg['gesamt']} Einträge (neu {erg['neu']}, geändert {erg['geaendert']}, "
                      f"entfernt {erg['entfernt']}).")
    except Exception as e:  # noqa: BLE001 – der FRITZ-Abgleich darf nicht daran scheitern
        return False, f"LDAP-Fehler: {e}"


if __name__ == "__main__":
    ok, meldung = laufen()
    print(meldung)
    sys.exit(0 if ok else 1)
