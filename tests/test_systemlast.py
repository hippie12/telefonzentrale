"""Test: Auslastung messen, speichern und als SVG zeichnen.

Aufruf (im Projektordner):  python3 tests/test_systemlast.py
Arbeitet nur mit nachgebauten /proc- und /sys-Dateien in einem Temp-Ordner.
"""
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

tmp = tempfile.mkdtemp(prefix="lasttest-")
os.environ["TZ_DATEN"] = os.path.join(tmp, "daten.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from telefonzentrale import systemlast as sl  # noqa: E402


def pruef(titel, bed):
    print(("OK      " if bed else "FEHLER  ") + titel)
    if not bed:
        sys.exit(1)


def datei(pfad, inhalt):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    with open(pfad, "w") as f:
        f.write(inhalt)


# 1) Messen aus nachgebauten Dateien
datei(f"{tmp}/stat", "cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 2 3\n")
pruef("CPU-Zähler: beschäftigt ohne idle/iowait", sl.cpu_zaehler(f"{tmp}/stat") == (200, 1000))
datei(f"{tmp}/meminfo", "MemTotal:        8192000 kB\nMemFree:  100 kB\nMemAvailable:    6144000 kB\n")
pruef("RAM belegt = gesamt − verfügbar", sl.speicher_mb(f"{tmp}/meminfo") == (2000, 8000))

s = f"{tmp}/sys"
datei(f"{s}/thermal/thermal_zone0/type", "acpitz\n"); datei(f"{s}/thermal/thermal_zone0/temp", "27800\n")
datei(f"{s}/thermal/thermal_zone1/type", "x86_pkg_temp\n"); datei(f"{s}/thermal/thermal_zone1/temp", "41000\n")
pruef("Temperatur: x86_pkg_temp, wenn kein coretemp", sl.temperatur(s) == 41.0)
datei(f"{s}/hwmon/hwmon1/name", "coretemp\n")
datei(f"{s}/hwmon/hwmon1/temp1_label", "Package id 0\n"); datei(f"{s}/hwmon/hwmon1/temp1_input", "36000\n")
datei(f"{s}/hwmon/hwmon1/temp2_label", "Core 0\n"); datei(f"{s}/hwmon/hwmon1/temp2_input", "50000\n")
pruef("Temperatur: coretemp „Package id“ hat Vorrang", sl.temperatur(s) == 36.0)
pruef("Temperatur: keine Fühler → None", sl.temperatur(f"{tmp}/leer") is None)

# 2) Aufzeichnen: erster Lauf merkt nur Zähler, danach Prozent aus der Differenz
pfad = f"{tmp}/systemlast.json"
zaehler = iter([(200, 1000), (300, 1400), (300, 1800)])
q = {"cpu": lambda: next(zaehler), "ram": lambda: (2000, 8000), "temp": lambda: 40.0}
pruef("erster Lauf: kein Messpunkt", sl.aufzeichnen(1_000_000, pfad, q) is None)
pruef("zweiter Lauf: 25 % Prozessor", sl.aufzeichnen(1_000_060, pfad, q) == [1_000_060, 25.0, 2000, 8000, 40.0])
pruef("dritter Lauf: 0 %", sl.aufzeichnen(1_000_120, pfad, q)[1] == 0.0)
pruef("Datei für die Weboberfläche lesbar (0644)", oct(os.stat(pfad).st_mode & 0o777) == "0o644" or os.name == "nt")
q2 = {"cpu": lambda: (10, 50), "ram": lambda: (1, 2), "temp": lambda: None}
sl.aufzeichnen(1_000_180, pfad, q2)
pruef("Zähler kleiner (Neustart): kein falscher Wert", len(sl.werte("1h", 1_000_200, pfad)) == 2)
sl.aufzeichnen(1_000_000 + sl.AUFBEWAHREN + 90, pfad, {"cpu": lambda: (20, 60), "ram": lambda: (1, 2), "temp": lambda: None})
pruef("älter als 48 h wird verworfen", all(w[0] > 1_000_090 for w in sl._laden(pfad)["werte"]))

# 3) Ansicht und SVG
jetzt = 2_000_000
reihe = [[jetzt - 3600 + i * 60, (i * 7) % 100, 2000 + i, 8000, 35 + i % 10] for i in range(60)]
reihe = reihe[:20] + reihe[30:]                                       # Lücke: MX 10 Minuten aus
datei(pfad, '{"zaehler":[0,0],"werte":' + str(reihe).replace(" ", "") + "}")
a = sl.ansicht("1h", jetzt, pfad)
for k in ("cpu", "ram", "temp"):
    try:
        ET.fromstring(a[k])
        gut = True
    except ET.ParseError:
        gut = False
    pruef(f"{k}: gültiges SVG", gut)
pruef("Lücke unterbricht die Linie (2 Linienstücke)", a["cpu"].count('class="linie"') == 2)
pruef("Tooltips vorhanden", a["cpu"].count("<title>") >= 40)
pruef("aktuelle Werte mit Komma", a["aktuell"]["ram_ges"] == "7,8" and a["aktuell"]["cpu"].isdigit())
pruef("Tabelle mit höchstens 12 Zeilen", 0 < len(a["tabelle"]) <= 12)
pruef("kein Skript im SVG (CSP)", "<script" not in a["cpu"] + a["ram"] + a["temp"] and "style=" not in a["cpu"])
pruef("unbekannter Zeitraum → 24 h", sl.ansicht("x; rm", jetzt, pfad)["bereich"] == "24h")
leer = sl.ansicht("24h", jetzt, f"{tmp}/gibtsnicht.json")
pruef("ohne Daten: Hinweis statt Fehler", leer["aktuell"] is None and "Noch keine Messwerte" in leer["cpu"])
y = [float(m) for m in re.findall(r'class="raster" x1="\d+" x2="\d+" y1="([\d.]+)"', a["cpu"])]
pruef("Raster 0/50/100 % gleichmäßig", len(y) == 3 and abs((y[0] - y[1]) - (y[1] - y[2])) < 0.2)
print("ALLE TESTS BESTANDEN")
