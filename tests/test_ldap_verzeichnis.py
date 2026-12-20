"""Test: Spiegeln ins LDAP-Verzeichnis gegen ein simuliertes Verzeichnis (ldap3 MOCK_SYNC).

Aufruf (Linux, im Projektordner, python3-ldap3 installiert):  python3 tests/test_ldap_verzeichnis.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ldap3  # noqa: E402
from telefonzentrale import ldap_verzeichnis as lv  # noqa: E402


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


s = ldap3.Server("mock")
c = ldap3.Connection(s, "cn=schreiber,dc=telefonanlage,dc=local", "x", client_strategy=ldap3.MOCK_SYNC)
c.strategy.add_entry(lv.ZWEIG, {"objectClass": ["organizationalUnit"], "ou": "telefonbuch"})
c.bind()


def inhalt():
    c.search(lv.ZWEIG, "(objectClass=inetOrgPerson)", ldap3.LEVEL, attributes=["uid", "cn", "ou", "telephoneNumber"])
    return {str(e.uid): (str(e.cn), str(e.ou), str(e.telephoneNumber)) for e in c.entries}


buch = {"0821111111": "Oma", "01702222222": "Praxis\x07", "*610": "Dienst"}
neben = {"10": {"name": "Handy"}, "11": {"name": ""}}
e = lv.spiegeln(buch, neben, c)
i = inhalt()
pruef("erste Spiegelung: 2 Telefonbuch + 2 Nebenstellen, Sondernummer übersprungen",
      e["neu"] == 4 and set(i) == {"0821111111", "01702222222", "10", "11"})
pruef("Steuerzeichen entfernt, Nebenstelle ohne Namen benannt",
      i["01702222222"][0] == "Praxis" and i["11"][0] == "Nebenstelle 11" and i["10"][1] == "Nebenstellen")
pruef("telephoneNumber gesetzt", i["0821111111"][2] == "0821111111")
e = lv.spiegeln(buch, neben, c)
pruef("zweiter Lauf ohne Änderung schreibt nichts", (e["neu"], e["geaendert"], e["entfernt"]) == (0, 0, 0))
buch["0821111111"] = "Erna"
del buch["01702222222"]
e = lv.spiegeln(buch, neben, c)
i = inhalt()
pruef("Umbenennen und Entfernen werden nachgezogen",
      (e["geaendert"], e["entfernt"]) == (1, 1) and i["0821111111"][0] == "Erna" and "01702222222" not in i)
print("ALLE TESTS BESTANDEN")
