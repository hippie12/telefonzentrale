"""Einstellungen der Telefonzentrale speichern und für Asterisk erzeugen."""
import copy
import csv
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime

PFADE = {
    "daten": os.environ.get("TZ_DATEN", "/var/lib/telefonzentrale/daten.json"),
    "asterisk_web": os.environ.get("TZ_ASTERISK_WEB", "/etc/asterisk/web"),
    "ansagen": os.environ.get("TZ_ANSAGEN", "/var/lib/asterisk/sounds/web"),
    "voicemail": os.environ.get("TZ_VOICEMAIL", "/var/spool/asterisk/voicemail/intern"),
    "anrufliste": os.environ.get("TZ_ANRUFLISTE", "/var/log/asterisk/anrufliste.csv"),
    "sicherheitslog": os.environ.get("TZ_SICHERHEITSLOG", "/var/log/asterisk/sicherheit.log"),
    "updatelog": "/var/log/asterisk-update.log",
}

RESERVIERT = {"70", "80", "81", "90", "91", "92"}
NEBENSTELLE = re.compile(r"^[1-6][0-9]$")
TAGE = [("mon", "Montag"), ("tue", "Dienstag"), ("wed", "Mittwoch"), ("thu", "Donnerstag"),
        ("fri", "Freitag"), ("sat", "Samstag"), ("sun", "Sonntag")]

STANDARD_ANSAGEN = {
    "menue": "Willkommen. Drücken Sie die 1, 2 oder 3 für die gewünschte Person. "
             "Um eine Nachricht zu hinterlassen, drücken Sie die 0.",
    "nachtansage": "Guten Tag. Sie rufen außerhalb unserer Erreichbarkeit an. "
                   "Bitte hinterlassen Sie nach dem Signalton eine Nachricht. Wir rufen zurück.",
    "nicht-erreichbar": "Dieser Teilnehmer ist zurzeit nicht erreichbar.",
    "ungueltig": "Diese Taste ist nicht belegt.",
    "echo-ansage": "Echotest. Sprechen Sie, Sie hören sich selbst. Zum Beenden legen Sie auf.",
    "dnd-an": "Der Anrufschutz ist eingeschaltet.",
    "dnd-aus": "Der Anrufschutz ist ausgeschaltet.",
    "umleitung-an": "Die Rufumleitung ist eingeschaltet.",
    "umleitung-aus": "Die Rufumleitung ist ausgeschaltet.",
    "nacht-an": "Die Nachtschaltung ist eingeschaltet.",
    "nacht-aus": "Die Nachtschaltung ist ausgeschaltet.",
    "sperre-an": "Das Telefon ist gesperrt. Externe Gespräche sind erst nach dem Entsperren mit Raute sechs sechs möglich. Notrufe gehen immer.",
    "sperre-aus": "Das Telefon ist entsperrt.",
    "dienste-zurueck": "Anrufschutz und Rufumleitung sind ausgeschaltet.",
}
ALTE_ANSAGEN = {"dnd-an": "Nicht stören ist eingeschaltet.", "dnd-aus": "Nicht stören ist ausgeschaltet."}
ANSAGE_TITEL = {
    "menue": "Sprachmenü (Anrufer von außen)",
    "nachtansage": "Nachtschaltung",
    "nicht-erreichbar": "Nebenstelle nicht erreichbar",
    "ungueltig": "Falsche Taste im Sprachmenü",
    "echo-ansage": "Echotest (91)",
    "dnd-an": "Anrufschutz ein (*97)",
    "dnd-aus": "Anrufschutz aus (#97)",
    "umleitung-an": "Umleitung ein (*11, *12, *13)",
    "umleitung-aus": "Umleitung aus (#1)",
    "nacht-an": "Nachtschaltung ein (*44)",
    "nacht-aus": "Nachtschaltung aus (#44)",
    "sperre-an": "Telefon sperren (*66) – auch beim Wählen im gesperrten Zustand",
    "sperre-aus": "Telefon entsperren (#66)",
    "dienste-zurueck": "Dienste zurücksetzen (#0)",
}
UMLEITUNG_ARTEN = {"alle": "alle Anrufe", "extern": "nur externe Anrufe", "intern": "nur interne Anrufe"}

GRUNDDATEN = {
    "nebenstellen": {},
    "eingang": {"ziele": [], "zeit": 25, "danach": "mailbox", "mailbox": ""},
    "intern": {"klingelzeit": 25},
    "zeitplan": {"aktiv": False, "tage": {t: ["08:00", "18:00"] if t not in ("sat", "sun") else None for t, _ in TAGE}},
    "menue": {"tasten": {}, "runden": 2},
    "ansagen": dict(STANDARD_ANSAGEN),
    "stimme": "pico",
    "ansage_stimmen": {},
}

_sperre = threading.Lock()


class Eingabefehler(ValueError):
    pass


# ---------------------------------------------------------------------
# Laden und Speichern
# ---------------------------------------------------------------------
def laden():
    try:
        with open(PFADE["daten"], encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        d = {}
    erg = copy.deepcopy(GRUNDDATEN)
    for k, v in d.items():
        if isinstance(v, dict) and isinstance(erg.get(k), dict):
            erg[k].update(v)
        else:
            erg[k] = v
    for k, v in STANDARD_ANSAGEN.items():
        erg["ansagen"].setdefault(k, v)
    return erg


def _atomar_schreiben(pfad, inhalt, modus=0o640):
    verz = os.path.dirname(pfad)
    fd, tmp = tempfile.mkstemp(dir=verz, prefix=".neu-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(inhalt)
        os.chmod(tmp, modus)
        os.replace(tmp, pfad)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def speichern(d):
    with _sperre:
        _atomar_schreiben(PFADE["daten"], json.dumps(d, ensure_ascii=False, indent=2), 0o600)


# ---------------------------------------------------------------------
# Hilfen für Eingaben
# ---------------------------------------------------------------------
def sauberer_name(text, laenge=40):
    text = re.sub(r"[^\w .\-äöüÄÖÜß]", "", (text or "").strip())
    return re.sub(r"\s+", " ", text)[:laenge].strip()


def nummer_normal(text):
    """Telefonnummer vereinheitlichen: nur Ziffern/+, +49 und 0049 werden zu 0."""
    n = re.sub(r"[^\d+]", "", text or "")
    if n.startswith("+49"):
        n = "0" + n[3:]
    elif n.startswith("0049"):
        n = "0" + n[4:]
    if not re.fullmatch(r"\+?\d{2,20}", n):
        raise Eingabefehler("Bitte eine gültige Telefonnummer eingeben.")
    return n


def neues_passwort():
    return secrets.token_urlsafe(18).replace("-", "x").replace("_", "y")


def neue_pin():
    return "".join(secrets.choice("0123456789") for _ in range(6))


def zeit_ok(t):
    return bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t or ""))


# ---------------------------------------------------------------------
# Konfiguration für Asterisk erzeugen
# ---------------------------------------------------------------------
def _pjsip(d):
    z = ["; Erzeugt von der Telefonzentrale – bitte nicht von Hand ändern.", ""]
    for nr, n in sorted(d["nebenstellen"].items()):
        name = sauberer_name(n.get("name")) or f"Nebenstelle {nr}"
        z += [f"[{nr}](nebenstelle)", f"auth={nr}", f"aors={nr}", f'callerid="{name}" <{nr}>']
        if n.get("mailbox", True):
            z.append(f"mailboxes={nr}@intern")
        z += ["", f"[{nr}](zugang)", f"username={nr}", f"password={n['passwort']}", "",
              f"[{nr}](ort)", f"max_contacts={int(n.get('max_geraete', 3))}", ""]
    return "\n".join(z)


def _postfaecher(d):
    z = ["; Erzeugt von der Telefonzentrale – PIN-Änderungen am Telefon",
         "; liegen im Postfach-Ordner (secret.conf) und gehen vor."]
    for nr, n in sorted(d["nebenstellen"].items()):
        if n.get("mailbox", True):
            name = sauberer_name(n.get("name")).replace(",", " ") or f"Nebenstelle {nr}"
            z.append(f"{nr} => {n.get('pin_start', '000000')},{name}")
    return "\n".join(z) + "\n"


def _globals(d):
    e = d["eingang"]
    ziele = [z for z in e["ziele"] if z in d["nebenstellen"]]
    mailbox = e["mailbox"] if e["mailbox"] in d["nebenstellen"] else (ziele[0] if ziele else "")
    return "\n".join([
        "; Erzeugt von der Telefonzentrale",
        f"KLINGELN={int(d['intern']['klingelzeit'])}",
        f"EINGANG_ZIELE={'&'.join(ziele)}",
        f"EINGANG_ZEIT={int(e['zeit'])}",
        f"EINGANG_DANACH={'menue' if e['danach'] == 'menue' else 'mailbox'}",
        f"EINGANG_MAILBOX={mailbox}",
    ]) + "\n"


def _extensions(d):
    z = ["; Erzeugt von der Telefonzentrale – bitte nicht von Hand ändern.", "", "[web-nebenstellen]"]
    alle = sorted(d["nebenstellen"])
    for nr in alle:
        z += [f"exten => {nr},hint,PJSIP/{nr}",
              f"exten => {nr},1,Gosub(nebenstelle,s,1({nr}))",
              " same => n,Hangup()"]
    if alle:
        z += [f"exten => 70,1,Gosub(klingeln,s,1({'&'.join(alle)},${{KLINGELN}}))", " same => n,Hangup()"]

    # Zeitplan
    zp = d["zeitplan"]
    z += ["", "[web-zeitplan]"]
    if not zp.get("aktiv"):
        z += ["exten => s,1,Set(TAG=1)", " same => n,Return()"]
    else:
        z.append("exten => s,1,Set(TAG=0)")
        for tag, _ in TAGE:
            spanne = zp["tage"].get(tag)
            if spanne and zeit_ok(spanne[0]) and zeit_ok(spanne[1]) and spanne[0] < spanne[1]:
                h, m = map(int, spanne[1].split(":"))
                m -= 1
                if m < 0:
                    h, m = h - 1, 59
                z.append(f" same => n,GotoIfTime({spanne[0]}-{h:02d}:{m:02d},{tag},*,*,Europe/Berlin?tag)")
        z += [" same => n,Return()", " same => n(tag),Set(TAG=1)", " same => n,Return()"]

    # Sprachmenü
    m = d["menue"]
    z += ["", "[web-menue]",
          "exten => s,1,Answer()",
          " same => n,Set(MENUE_RUNDE=0)",
          " same => n,Wait(1)",
          " same => n,Set(TIMEOUT(digit)=3)",
          " same => n,Set(TIMEOUT(response)=6)",
          " same => n(start),Background(web/menue)",
          " same => n,WaitExten()"]
    for taste, ziel in sorted(m["tasten"].items()):
        if not re.fullmatch(r"[0-9]", taste):
            continue
        if ziel == "mailbox":
            z += [f"exten => {taste},1,VoiceMail(${{EINGANG_MAILBOX}}@intern,u)", " same => n,Hangup()"]
        elif ziel == "alle" and alle:
            z += [f"exten => {taste},1,Goto(web-nebenstellen,70,1)"]
        elif ziel in d["nebenstellen"]:
            z += [f"exten => {taste},1,Goto(web-nebenstellen,{ziel},1)"]
    z += ["exten => i,1,Playback(web/ungueltig)", " same => n,Goto(s,start)",
          "exten => t,1,Set(MENUE_RUNDE=$[${MENUE_RUNDE} + 1])",
          f" same => n,GotoIf($[${{MENUE_RUNDE}} < {int(m.get('runden', 2))}]?s,start)",
          " same => n,VoiceMail(${EINGANG_MAILBOX}@intern,u)",
          " same => n,Hangup()", ""]
    return "\n".join(z)


def erzeugen(d):
    """Schreibt alle erzeugten Dateien. Rückgabe: Liste der Dateien."""
    w = PFADE["asterisk_web"]
    dateien = {
        "nebenstellen.conf": _pjsip(d),
        "postfaecher.conf": _postfaecher(d),
        "globals_web.conf": _globals(d),
        "extensions_web.conf": _extensions(d),
    }
    for name, inhalt in dateien.items():
        _atomar_schreiben(os.path.join(w, name), inhalt, 0o640)
    return list(dateien)


def neu_laden(ami):
    ami.befehl("module reload res_pjsip.so")
    ami.befehl("voicemail reload")
    ami.befehl("dialplan reload")


# ---------------------------------------------------------------------
# Ansagen: Sprachausgabe mit pico2wave, Piper oder Coqui XTTS
# ---------------------------------------------------------------------
TTS = {
    "piper_python": "/opt/tts/piper/bin/python",
    "piper_stimmen": "/opt/tts/stimmen/piper",
    "xtts_python": "/opt/tts/xtts/bin/python",
    "xtts_modelle": "/opt/tts/stimmen/xtts",
    "xtts_sprecher": "/opt/tts/stimmen/xtts/sprecher.json",
}
PIPER_NAMEN = {"de_DE-thorsten-high": "Thorsten (männlich, hohe Qualität)",
               "de_DE-kerstin-medium": "Kerstin (weiblich)"}


def stimmen():
    """Verfügbare Stimmen: Liste von (Kennung, Anzeigename, langsam?)."""
    erg = [("pico", "Pico – einfache Computerstimme", False)]
    if os.path.exists(TTS["piper_python"]) and os.path.isdir(TTS["piper_stimmen"]):
        for f in sorted(os.listdir(TTS["piper_stimmen"])):
            if f.endswith(".onnx"):
                n = f[:-5]
                erg.append((f"piper:{n}", "Piper – " + PIPER_NAMEN.get(n, n), False))
    if os.path.exists(TTS["xtts_python"]) and os.path.exists(TTS["xtts_sprecher"]):
        try:
            with open(TTS["xtts_sprecher"], encoding="utf-8") as f:
                for s in json.load(f):
                    erg.append((f"xtts:{s}", f"Coqui XTTS – {s} (langsam, 2–5 Min.)", True))
        except (OSError, ValueError):
            pass
    return erg


def stimme_ok(kennung):
    return any(k == kennung for k, _, _ in stimmen())


def _roh_erzeugen(stimme, text, roh):
    if stimme.startswith("piper:"):
        modell = os.path.join(TTS["piper_stimmen"], stimme[6:] + ".onnx")
        subprocess.run([TTS["piper_python"], "-m", "piper", "-m", modell, "-f", roh, "--", text],
                       check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif stimme.startswith("xtts:"):
        env = dict(os.environ, COQUI_TOS_AGREED="1", TTS_HOME=TTS["xtts_modelle"],
                   HOME="/var/lib/telefonzentrale", MPLCONFIGDIR="/var/lib/telefonzentrale/cache",
                   NUMBA_CACHE_DIR="/var/lib/telefonzentrale/cache", OMP_NUM_THREADS="4")
        subprocess.run([TTS["xtts_python"], "/opt/tts/xtts-sprechen.py", stimme[5:], text, roh],
                       check=True, timeout=900, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(["pico2wave", "-l", "de-DE", "-w", roh, "--", text], check=True, timeout=60,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def sprechen(stimme, text, ziel):
    """Erzeugt ziel.wav (8 kHz) und ziel.wav16 (16 kHz, HD) – ziel ohne Endung."""
    with tempfile.TemporaryDirectory() as t:
        roh = os.path.join(t, "roh.wav")
        _roh_erzeugen(stimme, text, roh)
        for endung, rate in (("wav16", "16000"), ("wav", "8000")):
            neu = os.path.join(t, "neu." + endung)
            subprocess.run(["sox", roh, "-t", "wav", "-r", rate, "-c", "1", "-b", "16", neu, "norm", "-3"],
                           check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with open(neu, "rb") as q, open(f"{ziel}.{endung}.neu", "wb") as z:
                z.write(q.read())
            os.chmod(f"{ziel}.{endung}.neu", 0o664)
        for endung in ("wav16", "wav"):
            os.replace(f"{ziel}.{endung}.neu", f"{ziel}.{endung}")


def laeuft(ziel):
    p = ziel + ".laeuft"
    if not os.path.exists(p):
        return False
    if time.time() - os.path.getmtime(p) > 1200:  # hängengebliebener Auftrag
        os.unlink(p)
        return False
    return True


def ansage_erzeugen(name, text, stimme="pico", ziel=None):
    """Erzeugt eine Ansage. Langsame Stimmen laufen im Hintergrund; Rückgabe True = im Hintergrund."""
    if not re.fullmatch(r"[a-z0-9\-]+", name):
        raise Eingabefehler("Ungültiger Ansagename")
    text = " ".join((text or "").split())
    if not text or len(text) > 600:
        raise Eingabefehler("Der Ansagetext muss 1 bis 600 Zeichen lang sein.")
    if not stimme_ok(stimme):
        stimme = "pico"
    ziel = ziel or os.path.join(PFADE["ansagen"], name)
    if not stimme.startswith("xtts:"):
        sprechen(stimme, text, ziel)
        return False
    if laeuft(ziel):
        raise Eingabefehler("Für diese Ansage läuft schon eine Erzeugung. Bitte warten.")
    with open(ziel + ".laeuft", "w") as f:
        f.write(stimme)
    auftrag = json.dumps({"stimme": stimme, "text": text, "ziel": ziel})
    subprocess.Popen([sys.executable, "-m", "telefonzentrale.auftrag", auftrag],
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


# ---------------------------------------------------------------------
# Anrufbeantworter
# ---------------------------------------------------------------------
def nachrichten(nr):
    erg = []
    basis = os.path.join(PFADE["voicemail"], nr)
    for ordner, titel in (("INBOX", "neu"), ("Old", "gehört")):
        p = os.path.join(basis, ordner)
        if not os.path.isdir(p):
            continue
        for f in sorted(os.listdir(p)):
            if not re.fullmatch(r"msg\d{4}\.txt", f):
                continue
            info = {}
            with open(os.path.join(p, f), encoding="utf-8", errors="replace") as fh:
                for zeile in fh:
                    k, _, v = zeile.partition("=")
                    info[k.strip()] = v.strip()
            try:
                zeit = datetime.fromtimestamp(int(info.get("origtime", "0")))
            except ValueError:
                zeit = None
            erg.append({"ordner": ordner, "status": titel, "id": f[3:7], "zeit": zeit,
                        "von": info.get("callerid", ""), "dauer": int(info.get("duration", "0") or 0),
                        "hat_wav": os.path.exists(os.path.join(p, f[:-4] + ".wav"))})
    erg.sort(key=lambda x: x["zeit"] or datetime.min, reverse=True)
    return erg


def nachricht_pfad(nr, ordner, nid, endung="wav"):
    if not (NEBENSTELLE.fullmatch(nr) and ordner in ("INBOX", "Old") and re.fullmatch(r"\d{4}", nid)):
        raise Eingabefehler("Ungültige Nachricht")
    return os.path.join(PFADE["voicemail"], nr, ordner, f"msg{nid}.{endung}")


def nachricht_loeschen(nr, ordner, nid):
    basis = nachricht_pfad(nr, ordner, nid, "txt")[:-4]
    for endung in ("txt", "wav", "WAV", "gsm"):
        if os.path.exists(f"{basis}.{endung}"):
            os.unlink(f"{basis}.{endung}")


def begruessung_setzen(nr, text, stimme="pico"):
    if not NEBENSTELLE.fullmatch(nr):
        raise Eingabefehler("Ungültige Nebenstelle")
    verz = os.path.join(PFADE["voicemail"], nr)
    os.makedirs(verz, exist_ok=True)
    for alt in ("unavail.WAV", "unavail.gsm"):
        if os.path.exists(os.path.join(verz, alt)):
            os.unlink(os.path.join(verz, alt))
    return ansage_erzeugen("begruessung", text, stimme, os.path.join(verz, "unavail"))


def begruessung_loeschen(nr):
    verz = os.path.join(PFADE["voicemail"], nr)
    for alt in ("unavail.wav", "unavail.wav16", "unavail.WAV", "unavail.gsm"):
        p = os.path.join(verz, alt)
        if os.path.exists(p):
            os.unlink(p)


def hat_begruessung(nr):
    verz = os.path.join(PFADE["voicemail"], nr)
    return any(os.path.exists(os.path.join(verz, f)) for f in ("unavail.wav", "unavail.WAV", "unavail.gsm"))


# ---------------------------------------------------------------------
# Anrufliste
# ---------------------------------------------------------------------
STATUS_TEXT = {"ANSWER": "angenommen", "NOANSWER": "nicht angenommen", "BUSY": "besetzt",
               "CANCEL": "aufgelegt", "CHANUNAVAIL": "nicht erreichbar", "CONGESTION": "Leitung gestört",
               "NACHT": "Nachtschaltung", "GESPERRT": "gesperrt", "FERTIG": "beendet"}


def anrufliste(anzahl=300):
    try:
        with open(PFADE["anrufliste"], encoding="utf-8", errors="replace", newline="") as f:
            zeilen = list(csv.reader(f, delimiter="|"))
    except FileNotFoundError:
        return []
    erg = []
    for z in zeilen[-anzahl:]:
        if len(z) < 8:
            continue
        try:
            zeit = datetime.strptime(z[0], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            zeit = None
        erg.append({"zeit": zeit, "richtung": z[1], "von": z[2], "name": z[3], "ziel": z[4],
                    "status": z[5], "status_text": STATUS_TEXT.get(z[5], z[5].lower()),
                    "dauer": int(z[6] or 0) if z[6].isdigit() else 0, "angenommen": z[7]})
    erg.reverse()
    return erg


# ---------------------------------------------------------------------
# Sicherung und Wiederherstellung der Konfiguration
# ---------------------------------------------------------------------
SICHERUNG_FORMAT = "telefonzentrale-sicherung"
SICHERUNG_FAMILIEN = ("dnd", "cf", "cfart", "telsperre", "cfg", "telefonbuch", "sperre")
_SICHER_TEXT = re.compile(r"^[^\x00-\x1f\x7f;\[\]=,<>\"\\]*$")  # nichts, was eine Konfigurationsdatei aufbrechen könnte


def sicherung_erstellen(ami):
    d = laden()
    astdb = {f: ami.db_familie(f) for f in SICHERUNG_FAMILIEN}
    return {"format": SICHERUNG_FORMAT, "version": 1,
            "erstellt": time.strftime("%Y-%m-%d %H:%M:%S"), "daten": d, "astdb": astdb}


def _text_pruefen(wert, wo, laenge=80):
    if not isinstance(wert, str) or len(wert) > laenge or not _SICHER_TEXT.match(wert):
        raise Eingabefehler(f"Sicherung ungültig: unerlaubter Wert bei „{wo}“.")
    return wert


def sicherung_pruefen(obj):
    """Prüft eine hochgeladene Sicherung streng. Rückgabe: (daten, astdb)."""
    if not isinstance(obj, dict) or obj.get("format") != SICHERUNG_FORMAT or obj.get("version") != 1:
        raise Eingabefehler("Das ist keine Sicherung der Telefonzentrale (oder eine unbekannte Version).")
    roh = obj.get("daten")
    if not isinstance(roh, dict):
        raise Eingabefehler("Sicherung ungültig: Einstellungen fehlen.")
    d = copy.deepcopy(GRUNDDATEN)
    for k in GRUNDDATEN:
        if k in roh:
            if type(roh[k]) is not type(GRUNDDATEN[k]):
                raise Eingabefehler(f"Sicherung ungültig: „{k}“ hat das falsche Format.")
            if isinstance(roh[k], dict):
                d[k].update(roh[k])
            else:
                d[k] = roh[k]
    # Nebenstellen
    neben = {}
    for nr, n in d["nebenstellen"].items():
        if not NEBENSTELLE.fullmatch(str(nr)) or not isinstance(n, dict):
            raise Eingabefehler(f"Sicherung ungültig: Nebenstelle „{nr}“.")
        pw, pin = n.get("passwort", ""), str(n.get("pin_start", ""))
        if not re.fullmatch(r"[A-Za-z0-9]{12,64}", str(pw)) or not re.fullmatch(r"\d{4,10}", pin):
            raise Eingabefehler(f"Sicherung ungültig: Passwort oder PIN von Nebenstelle {nr}.")
        try:
            mg = max(1, min(5, int(n.get("max_geraete", 3))))
        except (TypeError, ValueError):
            raise Eingabefehler(f"Sicherung ungültig: Geräteanzahl von Nebenstelle {nr}.")
        neben[nr] = dict(n, name=sauberer_name(str(n.get("name", ""))) or f"Nebenstelle {nr}",
                         passwort=pw, pin_start=pin, mailbox=bool(n.get("mailbox", True)), max_geraete=mg)
    d["nebenstellen"] = neben
    # Anrufverteilung, Zeiten, Menü
    e = d["eingang"]
    if not isinstance(e.get("ziele"), list):
        raise Eingabefehler("Sicherung ungültig: Anrufverteilung.")
    e["ziele"] = [z for z in e["ziele"] if z in neben]
    e["mailbox"] = e.get("mailbox") if e.get("mailbox") in neben else ""
    e["danach"] = e.get("danach") if e.get("danach") in ("mailbox", "menue") else "mailbox"
    try:
        e["zeit"] = max(5, min(120, int(e.get("zeit", 25))))
        d["intern"]["klingelzeit"] = max(5, min(120, int(d["intern"].get("klingelzeit", 25))))
        d["menue"]["runden"] = max(1, min(5, int(d["menue"].get("runden", 2))))
    except (TypeError, ValueError):
        raise Eingabefehler("Sicherung ungültig: Klingelzeiten.")
    zp = d["zeitplan"]
    zp["aktiv"] = bool(zp.get("aktiv"))
    tage = zp.get("tage") if isinstance(zp.get("tage"), dict) else {}
    zp["tage"] = {}
    for t, _ in TAGE:
        v = tage.get(t)
        if v is not None and not (isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) and zeit_ok(x) for x in v)):
            raise Eingabefehler("Sicherung ungültig: Zeitplan.")
        zp["tage"][t] = v
    if not isinstance(d["menue"].get("tasten"), dict):
        raise Eingabefehler("Sicherung ungültig: Sprachmenü.")
    d["menue"]["tasten"] = {t: z for t, z in d["menue"]["tasten"].items()
                            if re.fullmatch(r"[0-9]", str(t)) and (z in ("mailbox", "alle") or z in neben)}
    # Ansagen und Stimmen
    d["ansagen"] = {k: " ".join(str(d["ansagen"].get(k) or v).split())[:600] for k, v in STANDARD_ANSAGEN.items()}
    d["stimme"] = d["stimme"] if stimme_ok(d["stimme"]) else "pico"
    d["ansage_stimmen"] = {k: v for k, v in d["ansage_stimmen"].items() if k in STANDARD_ANSAGEN and stimme_ok(v)}
    # Schalter aus der Asterisk-Datenbank
    roh_db = obj.get("astdb") or {}
    if not isinstance(roh_db, dict):
        raise Eingabefehler("Sicherung ungültig: Schalter.")
    astdb = {}
    for fam in SICHERUNG_FAMILIEN:
        werte = roh_db.get(fam) or {}
        if not isinstance(werte, dict):
            raise Eingabefehler(f"Sicherung ungültig: „{fam}“.")
        astdb[fam] = {_text_pruefen(str(k), fam, 30): _text_pruefen(str(v), fam) for k, v in werte.items()}
        if any("/" in k or " " in k for k in astdb[fam]):
            raise Eingabefehler(f"Sicherung ungültig: Schlüssel in „{fam}“.")
    return d, astdb


def sicherung_ablegen(obj, anlass):
    """Legt eine Sicherung auf dem MX ab (die letzten 10 bleiben)."""
    verz = os.path.join(os.path.dirname(PFADE["daten"]), "sicherungen")
    os.makedirs(verz, mode=0o700, exist_ok=True)
    _atomar_schreiben(os.path.join(verz, f"{time.strftime('%Y-%m-%d-%H%M%S')}-{anlass}.json"),
                      json.dumps(obj, ensure_ascii=False, indent=1), 0o600)
    alte = sorted(f for f in os.listdir(verz) if f.endswith(".json"))
    for f in alte[:-10]:
        os.unlink(os.path.join(verz, f))


def sicherung_einspielen(ami, d, astdb):
    """Spielt geprüfte Daten ein. Rückgabe: Ansagen, die neu erzeugt werden müssen."""
    alt = laden()
    speichern(d)
    erzeugen(d)
    from . import kontakte  # hier, um einen Import-Kreis zu vermeiden
    for fam, werte in astdb.items():
        vorher = ami.db_familie(fam)
        for k in list(vorher):
            if k not in werte:
                if fam == "telefonbuch":
                    kontakte.telefonbuch_setzen(ami, k, None, "Wiederherstellung", alt=vorher[k])
                else:
                    ami.db_loeschen(fam, k)
        for k, v in werte.items():
            if fam == "telefonbuch":
                if vorher.get(k) != v:
                    kontakte.telefonbuch_setzen(ami, k, v, "Wiederherstellung", alt=vorher.get(k))
            else:
                ami.db_setzen(fam, k, v)
    neu_laden(ami)
    return [k for k in STANDARD_ANSAGEN
            if alt["ansagen"].get(k) != d["ansagen"][k]
            or alt["ansage_stimmen"].get(k, alt["stimme"]) != d["ansage_stimmen"].get(k, d["stimme"])]
