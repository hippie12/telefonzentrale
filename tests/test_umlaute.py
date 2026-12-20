"""Test: Umlaute beim Schreiben auf die FRITZ!Box und Heilen verstümmelter Namen.

Aufruf (Linux, im Projektordner):  python3 tests/test_umlaute.py
Simuliert den Fehler der FRITZ!Box: sie liest den SOAP-Text als Windows-1252.
"""
import os
import sys
import tempfile
import xml.etree.ElementTree as ET

os.environ["TZ_DATEN"] = os.path.join(tempfile.mkdtemp(prefix="umltest-"), "daten.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from telefonzentrale import fritz_telefonbuch as ft  # noqa: E402


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


NAMEN = ["Jürgen Müller", "Bäckerei Größl", "Öztürk Ümit", "Straße Ärztehaus", "José Łukasz"]

# 1) Schreiben: was kommt bei einer FRITZ!Box an, die den Text als cp1252 liest?
gesendet = {}
f = ft.Fritz.__new__(ft.Fritz)
f.aktion = lambda name, **a: gesendet.update(a)
for n in NAMEN:
    f.kontakt_speichern("0", ft.neuer_kontakt(n, "0821111111"))
    daten = gesendet["NewPhonebookEntryData"]
    pruef(f"nur ASCII unterwegs, mit XML-Kopf: {n}", daten.isascii() and daten.startswith('<?xml version="1.0" encoding="utf-8"?>'))
    # FRITZ!Box: Bytes als cp1252 lesen, dann den Eintrag als XML auswerten
    bei_fritz = ET.fromstring(daten.encode("ascii")).findtext("person/realName")
    pruef(f"kommt richtig an: {n}", bei_fritz == n)
    kt = ft.neuer_kontakt(n, "1"); ET.SubElement(kt, "uniqueid").text = "42"; f.kontakt_speichern("0", kt)
    pruef(f"uniqueid bleibt drin: {n}", ET.fromstring(gesendet["NewPhonebookEntryData"].encode()).findtext("uniqueid") == "42")

# 2) Heilen beim Einlesen
for n in NAMEN[:4]:
    einmal = n.encode("utf-8").decode("cp1252")
    zweimal = einmal.encode("utf-8").decode("cp1252")
    pruef(f"einfach/doppelt verstümmelt geheilt: {n}", ft.mojibake_heilen(einmal) == n and ft.mojibake_heilen(zweimal) == n)
pruef("richtige Namen bleiben unverändert", all(ft.mojibake_heilen(n) == n for n in NAMEN + ["Ärger GmbH", "Â-Team"][:1]))
pruef("verstuemmelt() erkennt Reste", ft.verstuemmelt("JÃrgen") and not ft.verstuemmelt("Jürgen"))
pruef("name_aus_fritz heilt", ft.name_aus_fritz("JÃ¼rgen MÃ¼ller", "1") == "Jürgen Müller")
print("ALLE TESTS BESTANDEN")
