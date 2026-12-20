"""Test des Telefonbuch-Abgleichs mit simulierter FRITZ!Box und Anlage.

Aufruf (auf Linux, im Projektordner):  python3 tests/test_fritz_telefonbuch.py
Läuft vollständig in einem temporären Ordner, berührt keine echten Daten.
"""
import copy
import os
import sys
import tempfile
import xml.etree.ElementTree as ET

TMP = tempfile.mkdtemp(prefix="fbtest-")
os.environ["TZ_DATEN"] = os.path.join(TMP, "daten.json")
os.environ["TZ_FRITZ_TELEFONBUCH"] = os.path.join(TMP, "fb.conf")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from telefonzentrale import fritz_telefonbuch as ft  # noqa: E402

with open(os.environ["TZ_FRITZ_TELEFONBUCH"], "w") as f:
    f.write("host=x\nbenutzer=u\npasswort=p\ntelefonbuch=0\n")


class FakeFritz:
    def __init__(self):
        self.k, self.n, self.fail = {}, 100, False

    def add(self, name, *nums):
        self.n += 1
        kt = ft.neuer_kontakt(name, nums[0])
        for x in nums[1:]:
            ET.SubElement(kt.find("telephony"), "number", type="home").text = x
        ET.SubElement(kt, "uniqueid").text = str(self.n)
        self.k[str(self.n)] = kt

    def telefonbuch_xml(self, buch):
        w = ET.Element("phonebooks")
        pb = ET.SubElement(w, "phonebook", name="Telefonbuch")
        for kt in self.k.values():
            pb.append(copy.deepcopy(kt))
        self.roh = ET.tostring(w)
        return w

    def kontakt_speichern(self, buch, kt):
        if self.fail:
            raise ft.FritzFehler("Schreiben fehlgeschlagen (Test)")
        kt = copy.deepcopy(kt)
        u = kt.findtext("uniqueid")
        if not u:
            self.n += 1
            u = str(self.n)
            ET.SubElement(kt, "uniqueid").text = u
        self.k[u] = kt

    def kontakt_loeschen(self, buch, uid):
        self.k.pop(uid)

    def flach(self):
        r = {}
        for kt in self.k.values():
            for n in kt.findall("telephony/number"):
                if ft.nummer_aus_fritz(n.text):
                    r[ft.nummer_aus_fritz(n.text)] = kt.findtext("person/realName")
        return r

    def uid(self, name):
        return next(u for u, k in self.k.items() if k.findtext("person/realName") == name)


class FakeAmi:
    def __init__(self):
        self.d = {}

    def db_familie(self, f):
        return dict(self.d)

    def db_setzen(self, f, k, v):
        self.d[k] = v

    def db_loeschen(self, f, k):
        self.d.pop(k, None)


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


F, A = FakeFritz(), FakeAmi()


def lauf(**kw):
    return ft.abgleichen(fritz=F, ami=A, **kw)


def angehalten(**kw):
    try:
        lauf(**kw)
    except ft.Angehalten:
        return True
    return False


F.add("Oma Erna", "0821 111111")
F.add("Praxis", "+49 821 222222", "0170 3333333")
F.add("FRITZ intern", "**610")
F.add("Konflikt Fritz", "0821 444444")
A.d = {"0821555555": "Klempner", "0821444444": "Konflikt Lokal"}

e = lauf()
pruef("erster Abgleich führt zusammen, löscht nichts", e["erstes"] and e["geloescht_anlage"] == 0 and e["geloescht_fritz"] == 0)
pruef("FRITZ-Einträge in der Anlage, interne **-Nummern nicht", {"0821111111", "0821222222", "01703333333"} <= set(A.d) and "610" not in A.d)
pruef("Anlagen-Eintrag auf der FRITZ!Box", F.flach().get("0821555555") == "Klempner")
pruef("Konflikt beim ersten Abgleich: FRITZ-Name gewinnt", A.d["0821444444"] == "Konflikt Fritz" and len(e["konflikte"]) == 1)
e = lauf()
pruef("zweiter Lauf ändert nichts", not any(e[k] for k in e if k.startswith(("neu", "geaendert", "geloescht"))))
F.add("Neu auf Fritz", "0821 666666"); lauf()
pruef("neu auf FRITZ!Box -> Anlage", A.d.get("0821666666") == "Neu auf Fritz")
A.d["0821777777"] = "Neu lokal"; lauf()
pruef("neu in Anlage -> FRITZ!Box", F.flach().get("0821777777") == "Neu lokal")
F.k[F.uid("Oma Erna")].find("person/realName").text = "Oma Erna Huber"; lauf()
pruef("umbenannt auf FRITZ!Box -> Anlage", A.d["0821111111"] == "Oma Erna Huber")
A.d["0821555555"] = "Klempner Meier"; lauf()
pruef("umbenannt in Anlage -> FRITZ!Box", F.flach()["0821555555"] == "Klempner Meier")
del A.d["01703333333"]; lauf()
pruef("in Anlage gelöscht -> Nummer aus FRITZ-Kontakt entfernt, Kontakt bleibt",
      "01703333333" not in F.flach() and F.flach().get("0821222222") == "Praxis")
del A.d["0821777777"]; lauf()
pruef("einzige Nummer gelöscht -> FRITZ-Kontakt gelöscht", "0821777777" not in F.flach()
      and not any(k.findtext("person/realName") == "Neu lokal" for k in F.k.values()))
F.kontakt_loeschen(0, F.uid("Neu auf Fritz")); lauf()
pruef("auf FRITZ!Box gelöscht -> in Anlage gelöscht", "0821666666" not in A.d)
A.d["01701234567"] = "Praxis"; lauf()
pruef("neue Nummer mit vorhandenem Namen -> an Kontakt angehängt",
      sum(1 for k in F.k.values() if k.findtext("person/realName") == "Praxis") == 1 and F.flach().get("01701234567") == "Praxis")
F.k[F.uid("Konflikt Fritz")].find("person/realName").text = "Beidseitig F"; A.d["0821444444"] = "Beidseitig L"
e = lauf()
pruef("beidseitig geändert -> FRITZ gewinnt, Hinweis", A.d["0821444444"] == "Beidseitig F" and e["konflikte"])
F.k[F.uid("Beidseitig F")].find("person/realName").text = "Geändert F"; del A.d["0821444444"]; lauf()
pruef("auf FRITZ geändert, in Anlage gelöscht -> Änderung gewinnt", A.d.get("0821444444") == "Geändert F")
vorher_F, vorher_A = copy.deepcopy(F.k), dict(A.d)
F.k.clear()
pruef("leere FRITZ!Box -> angehalten, nichts gelöscht", angehalten() and A.d == vorher_A)
F.k = vorher_F
for i in range(10):
    A.d[f"08219000{i:02d}"] = f"Massen {i}"
lauf()
for i in range(10):
    del A.d[f"08219000{i:02d}"]
pruef("Massenlöschung (10) -> angehalten, FRITZ!Box unverändert",
      angehalten() and all(f"08219000{i:02d}" in F.flach() for i in range(10)))
lauf(loeschen_erlauben=True)
pruef("mit Freigabe -> gelöscht", not any(k.startswith("08219000") for k in F.flach()))
A.d["0821888888"] = "Schreibtest"; F.fail = True
try:
    lauf()
    pruef("Schreibfehler wird gemeldet", False)
except ft.FritzFehler:
    pass
F.fail = False; lauf()
pruef("nach Schreibfehler holt der nächste Lauf es nach", F.flach().get("0821888888") == "Schreibtest")
pruef("Kopien des FRITZ-Telefonbuchs angelegt", os.path.exists(ft.KOPIE) and os.path.exists(ft.ERSTE_KOPIE))
print("ALLE TESTS BESTANDEN")
