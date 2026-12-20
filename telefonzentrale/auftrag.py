"""Hintergrundauftrag: Ansage mit einer langsamen Stimme (Coqui XTTS) erzeugen.
Aufträge laufen nacheinander (Sperrdatei), damit der Arbeitsspeicher reicht."""
import fcntl
import json
import os
import sys

from . import speicher as sp

a = json.loads(sys.argv[1])
try:
    with open("/var/lib/telefonzentrale/xtts.sperre", "w") as sperre:
        fcntl.flock(sperre, fcntl.LOCK_EX)
        sp.sprechen(a["stimme"], a["text"], a["ziel"])
finally:
    try:
        os.unlink(a["ziel"] + ".laeuft")
    except FileNotFoundError:
        pass
