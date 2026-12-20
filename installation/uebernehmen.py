#!/usr/bin/python3
"""Einmalig: bestehende Nebenstellen in die Telefonzentrale übernehmen (als root)."""
import json, os, re, sys
sys.path.insert(0, "/opt/telefonzentrale")
from telefonzentrale import speicher as sp
if os.path.exists(sp.PFADE["daten"]):
    print("daten.json existiert schon – nichts zu tun."); sys.exit(0)
d = sp.laden()
alt = open("/etc/asterisk/pjsip_nebenstellen.conf").read()
for nr, pw in re.findall(r"\[(\d\d)\]\(zugang\)\s*\nusername=\d+\s*\npassword=(\S+)", alt):
    d["nebenstellen"][nr] = {"name": f"Nebenstelle {nr}", "passwort": pw, "mailbox": True, "max_geraete": 3}
pins = dict(re.findall(r"^(\d\d) => (\d+),", open("/etc/asterisk/voicemail_postfaecher.conf").read(), re.M))
for nr, n in d["nebenstellen"].items():
    n["pin_start"] = pins.get(nr, sp.neue_pin())
alle = sorted(d["nebenstellen"])
d["eingang"].update(ziele=alle, mailbox=alle[0] if alle else "", zeit=25, danach="mailbox")
d["menue"]["tasten"] = {str(i + 1): nr for i, nr in enumerate(alle[:3])}
d["menue"]["tasten"]["0"] = "mailbox"
sp.speichern(d)
print("Übernommen:", ", ".join(alle))
