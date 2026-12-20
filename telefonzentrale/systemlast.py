"""Auslastung des MX: Prozessor, Arbeitsspeicher, Temperatur.

Ein Timer ruft jede Minute ``python3 -m telefonzentrale.systemlast`` auf; das hängt einen
Messpunkt an /var/lib/telefonzentrale/systemlast.json (die letzten 48 Stunden).
Die Weboberfläche zeichnet daraus SVG-Diagramme auf dem Server – ohne JavaScript,
passend zur Sicherheitsrichtlinie der Seite (CSP ohne script-src).
"""
import glob
import json
import os
import time
from html import escape

from . import speicher as sp

DATEI = os.environ.get("TZ_SYSTEMLAST", "/var/lib/telefonzentrale/systemlast.json")
AUFBEWAHREN = 48 * 3600
LUECKE = 150                      # Sekunden ohne Messung → Linie unterbrechen
BEREICHE = {"1h": ("1 Stunde", 3600, 900), "6h": ("6 Stunden", 6 * 3600, 3600),
            "24h": ("24 Stunden", 24 * 3600, 4 * 3600), "48h": ("48 Stunden", 48 * 3600, 8 * 3600)}


# ---------------------------------------------------------------------
# Messen
# ---------------------------------------------------------------------
def cpu_zaehler(pfad="/proc/stat"):
    """(beschäftigt, gesamt) in Jiffies seit dem Start."""
    with open(pfad) as f:
        w = [int(x) for x in f.readline().split()[1:]]
    leer = w[3] + (w[4] if len(w) > 4 else 0)            # idle + iowait
    gesamt = sum(w[:8])                                    # ohne guest (steckt schon in user)
    return gesamt - leer, gesamt


def speicher_mb(pfad="/proc/meminfo"):
    """(belegt, gesamt) in MB – belegt = gesamt − verfügbar (wie „free“)."""
    w = {}
    with open(pfad) as f:
        for z in f:
            k, _, v = z.partition(":")
            w[k] = int(v.split()[0])
    return round((w["MemTotal"] - w["MemAvailable"]) / 1024), round(w["MemTotal"] / 1024)


def temperatur(basis="/sys/class"):
    """Prozessortemperatur in °C oder None: zuerst „Package id“ von coretemp/k10temp,
    sonst der Fühler x86_pkg_temp, sonst der höchste Wert aller Fühler."""
    def lies(p):
        try:
            with open(p) as f:
                return int(f.read().strip()) / 1000
        except (OSError, ValueError):
            return None
    for h in sorted(glob.glob(f"{basis}/hwmon/hwmon*")):
        try:
            with open(f"{h}/name") as f:
                name = f.read().strip()
        except OSError:
            continue
        if name in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
            for lab in sorted(glob.glob(f"{h}/temp*_label")):
                with open(lab) as f:
                    if f.read().strip().startswith(("Package id", "Tctl", "Tdie")):
                        t = lies(lab.replace("_label", "_input"))
                        if t is not None:
                            return round(t, 1)
            t = lies(f"{h}/temp1_input")
            if t is not None:
                return round(t, 1)
    werte = []
    for z in sorted(glob.glob(f"{basis}/thermal/thermal_zone*")):
        try:
            with open(f"{z}/type") as f:
                typ = f.read().strip()
        except OSError:
            continue
        t = lies(f"{z}/temp")
        if t is None or t <= 0:
            continue
        if typ == "x86_pkg_temp":
            return round(t, 1)
        werte.append(t)
    return round(max(werte), 1) if werte else None


def _laden(pfad=None):
    try:
        with open(pfad or DATEI, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def aufzeichnen(jetzt=None, pfad=None, quellen=None):
    """Einen Messpunkt anhängen: [Zeit, Prozessor %, RAM belegt MB, RAM gesamt MB, °C]."""
    q = quellen or {}
    jetzt = int(jetzt or time.time())
    d = _laden(pfad)
    besch, ges = q.get("cpu", cpu_zaehler)()
    vorher = d.get("zaehler")
    cpu = None
    if vorher and ges > vorher[1] and besch >= vorher[0]:
        cpu = round(100 * (besch - vorher[0]) / (ges - vorher[1]), 1)
    ram, ram_ges = q.get("ram", speicher_mb)()
    temp = q.get("temp", temperatur)()
    werte = [w for w in d.get("werte", []) if w[0] > jetzt - AUFBEWAHREN]
    if cpu is not None:                     # erster Lauf (nach Neustart): nur Zähler merken
        werte.append([jetzt, cpu, ram, ram_ges, temp])
    sp._atomar_schreiben(pfad or DATEI, json.dumps({"zaehler": [besch, ges], "werte": werte},
                                                   separators=(",", ":")), 0o644)
    return werte[-1] if werte and werte[-1][0] == jetzt else None


# ---------------------------------------------------------------------
# Auswerten und zeichnen
# ---------------------------------------------------------------------
def werte(bereich="24h", jetzt=None, pfad=None):
    jetzt = jetzt or time.time()
    return [w for w in _laden(pfad).get("werte", []) if w[0] > jetzt - BEREICHE[bereich][1]]


def _zahl(x, stellen=0):
    return f"{x:.{stellen}f}".replace(".", ",")


def _eimer(reihe, von, bis, anzahl):
    """Messpunkte in gleich breite Zeitabschnitte packen: [(start, ende, [werte…])…]."""
    breite = (bis - von) / anzahl
    eimer = [(von + i * breite, von + (i + 1) * breite, []) for i in range(anzahl)]
    for t, v in reihe:
        if v is None:
            continue
        i = min(anzahl - 1, max(0, int((t - von) / breite)))
        eimer[i][2].append((t, v))
    return eimer


def diagramm(titel, reihe, von, bis, einheit, y_von, y_bis, gitter, takt, stellen=0, eimer=180):
    """Liniendiagramm als SVG-Text. reihe = [(zeit, wert|None)…]."""
    B, H, L, R, O, U = 720, 150, 44, 10, 10, 24
    bx, by = B - L - R, H - O - U

    def x(t):
        return L + (t - von) / (bis - von) * bx

    def y(v):
        return O + by - (min(max(v, y_von), y_bis) - y_von) / (y_bis - y_von) * by

    teile = [f'<svg class="diagramm" viewBox="0 0 {B} {H}" role="img" aria-label="{escape(titel)}">']
    for g in gitter:                                            # Raster + Achsenbeschriftung
        teile.append(f'<line class="raster" x1="{L}" x2="{B - R}" y1="{y(g):.1f}" y2="{y(g):.1f}"/>'
                     f'<text class="achse" x="{L - 6}" y="{y(g) + 4:.1f}" text-anchor="end">{_zahl(g)}{einheit}</text>')
    # Zeitmarken an runden Uhrzeiten (Ortszeit)
    versatz = time.localtime(von).tm_gmtoff
    t0 = ((int(von) + versatz) // takt + 1) * takt - versatz
    while t0 < bis:
        teile.append(f'<line class="strich" x1="{x(t0):.1f}" x2="{x(t0):.1f}" y1="{O + by}" y2="{O + by + 4}"/>'
                     f'<text class="achse" x="{x(t0):.1f}" y="{H - 6}" text-anchor="middle">{time.strftime("%H:%M", time.localtime(t0))}</text>')
        t0 += takt
    # Linie aus Abschnittsmitteln; Lücken (MX aus) unterbrechen die Linie
    punkte, linie, flaeche, zuletzt, stueck = [], [], [], None, []          # stueck: (x, y Ø, y höchstens)
    abschnitte = _eimer(reihe, von, bis, eimer)
    for a, e, ws in abschnitte:
        if not ws:
            continue
        t = sum(w[0] for w in ws) / len(ws)
        v = sum(w[1] for w in ws) / len(ws)
        if zuletzt is not None and ws[0][0] - zuletzt > max(LUECKE, (bis - von) / eimer * 2):
            if stueck:
                linie.append(stueck)
            stueck = []
        stueck.append((x(t), y(v), y(max(w[1] for w in ws))))
        zuletzt = ws[-1][0]
        punkte.append((x(t), y(v)))
    if stueck:
        linie.append(stueck)
    for s in linie:
        pfad = " ".join(f"{'M' if i == 0 else 'L'}{px:.1f},{py:.1f}" for i, (px, py, _) in enumerate(s))
        if len(s) > 1:
            flaeche.append(f'<path class="flaeche" d="{pfad} L{s[-1][0]:.1f},{O + by} L{s[0][0]:.1f},{O + by} Z"/>')
            # Band bis zum Höchstwert je Abschnitt – kurze Spitzen gehen in der Mittelung sonst unter
            oben = " ".join(f"L{px:.1f},{pm:.1f}" for px, _, pm in s)
            unten = " ".join(f"L{px:.1f},{py:.1f}" for px, py, _ in reversed(s))
            flaeche.append(f'<path class="spanne" d="M{oben[1:]} {unten} Z"/>')
        teile.append(f'<path class="linie" d="{pfad}"/>')
    teile[1:1] = flaeche
    if punkte:
        teile.append(f'<circle class="jetzt" cx="{punkte[-1][0]:.1f}" cy="{punkte[-1][1]:.1f}" r="4"/>')
    # Schwebe-Ebene: je Abschnitt ein unsichtbares Feld mit Tooltip (native <title>)
    for a, e, ws in abschnitte:
        if not ws:
            continue
        vs = [w[1] for w in ws]
        zeit = time.strftime("%H:%M", time.localtime(a))
        text = f"{zeit}–{time.strftime('%H:%M', time.localtime(e))}  Ø {_zahl(sum(vs) / len(vs), stellen)}{einheit}"
        if len(vs) > 1:
            text += f", höchstens {_zahl(max(vs), stellen)}{einheit}"
        teile.append(f'<rect class="feld" x="{x(a):.1f}" y="{O}" width="{max(x(e) - x(a), 1):.1f}" height="{by}">'
                     f'<title>{escape(text)}</title></rect>')
    if not punkte:
        teile.append(f'<text class="achse" x="{L + bx / 2}" y="{O + by / 2}" text-anchor="middle">Noch keine Messwerte – der erste kommt nach 2 Minuten.</text>')
    teile.append("</svg>")
    return "".join(teile)


def ansicht(bereich="24h", jetzt=None, pfad=None):
    """Alles für die Seite: aktuelle Werte, drei Diagramme, Tabelle."""
    if bereich not in BEREICHE:
        bereich = "24h"
    jetzt = jetzt or time.time()
    w = werte(bereich, jetzt, pfad)
    von, bis = jetzt - BEREICHE[bereich][1], jetzt
    takt = BEREICHE[bereich][2]
    letzt = w[-1] if w else None
    ram_ges = (letzt[3] if letzt else None) or 1
    cpu = [(x[0], x[1]) for x in w]
    ram = [(x[0], 100 * x[2] / x[3]) for x in w if x[3]]
    temp = [(x[0], x[4]) for x in w if x[4] is not None]
    tv = [v for _, v in temp]
    t_von = min(30, (int(min(tv)) // 10) * 10) if tv else 30
    t_bis = max(70, (int(max(tv)) // 10 + 1) * 10) if tv else 70
    if (t_bis - t_von) % 20:
        t_bis += 10
    erg = {
        "bereich": bereich, "bereiche": {k: v[0] for k, v in BEREICHE.items()},
        "aktuell": letzt and {
            "zeit": time.strftime("%H:%M", time.localtime(letzt[0])), "cpu": _zahl(letzt[1]),
            "ram": _zahl(letzt[2] / 1024, 1), "ram_ges": _zahl(ram_ges / 1024, 1),
            "ram_proz": _zahl(100 * letzt[2] / ram_ges), "temp": None if letzt[4] is None else _zahl(letzt[4]),
        },
        "spitze": {"cpu": _zahl(max(v for _, v in cpu)) if cpu else None,
                   "ram": _zahl(max(v for _, v in ram)) if ram else None,
                   "temp": _zahl(max(tv)) if tv else None},
        "cpu": diagramm("Prozessor-Auslastung in Prozent", cpu, von, bis, " %", 0, 100, (0, 50, 100), takt),
        "ram": diagramm("Arbeitsspeicher belegt in Prozent", ram, von, bis, " %", 0, 100, (0, 50, 100), takt),
        "temp": diagramm("Prozessortemperatur in Grad Celsius", temp, von, bis, " °C", t_von, t_bis,
                         tuple(range(t_von, t_bis + 1, (t_bis - t_von) // 2)), takt) if tv or not w else None,
        "tabelle": [],
    }
    for a, e, ws in _eimer([(x[0], x) for x in w], von, bis, 12):   # Tabellenansicht: 12 Abschnitte
        if not ws:
            continue
        zs = [z for _, z in ws]
        ts = [z[4] for z in zs if z[4] is not None]
        erg["tabelle"].append({
            "zeit": f"{time.strftime('%H:%M', time.localtime(a))}–{time.strftime('%H:%M', time.localtime(e))}",
            "cpu": _zahl(sum(z[1] for z in zs) / len(zs)), "cpu_max": _zahl(max(z[1] for z in zs)),
            "ram": _zahl(sum(100 * z[2] / z[3] for z in zs) / len(zs)),
            "temp_max": _zahl(max(ts)) if ts else "–"})
    return erg


if __name__ == "__main__":
    aufzeichnen()
