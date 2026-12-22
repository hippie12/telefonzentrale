# Telefonzentrale

Einfache Weboberfläche für eine **Asterisk-22-Telefonanlage** (PJSIP) im Heimnetz – mit Online-Anleitung für Softphones und SIP-Tischtelefone.

## Was sie kann

- **Nebenstellen** anlegen, ändern, löschen – Passwort und Anrufbeantworter-PIN werden zufällig erzeugt, Zugangsdaten zum Einrichten werden angezeigt
- **Anrufverteilung** für Anrufe von außen: wer klingelt, wie lange, danach Anrufbeantworter oder Sprachmenü; **Zeitplan** und **Nachtschaltung**
- **Sprachmenü** (Tasten 0–9) und **Ansagen** mit wählbarer Sprachausgabe: Pico, [Piper](https://github.com/OHF-Voice/piper1-gpl) oder Coqui XTTS (läuft im Hintergrund)
- **Farbschemen** (Tag, Nacht, Ozean, Lavendel, Wald, Abendrot, Terminal, Hoher Kontrast) – pro Browser wählbar
- **System**: Sicherung herunterladen und wiederherstellen (mit Prüfung und Zusammenfassung vor dem Einspielen), Telefonanlage und Weboberfläche neu starten, Auslastung des MX (Prozessor, Arbeitsspeicher, Temperatur) als Diagramme
- **Anrufbeantworter**: Nachrichten anhören/herunterladen/löschen, Begrüßung vorlesen lassen
- **Telefonbuch** (Namen für Anrufer von außen) mit **Abgleich zur FRITZ!Box in beide Richtungen** (`sudo fritzbox-telefonbuch-einrichten`), optional **Google Kontakte und Outlook.com** als nur lesende Quelle mit Vorschlägen zur Freigabe (`sudo kontakte-einrichten google|microsoft`) und **Verlauf** jeder Änderung mit Wiederherstellen; **LDAP-Verzeichnis** für Telefone (Linphone, OpenScape, Yealink, Snom), nur lesend und nur im Heimnetz (`sudo ldap-einrichten`); **Linphone-Fernkonfiguration** per geheimem Link/QR-Code je Nebenstelle; **CardDAV-Adressbuch** (nur lesen) für Linphone-Kontakte, DAVx⁵ und Thunderbird, **Sperrliste**, **Anrufliste** mit Filter
- **Kennzahlen wie bei der OpenScape Business**: `*97/#97` Anrufschutz, `*11/*12/*13`+Ziel / `#1` Umleitung (alle/extern/intern), `*44/#44` Nachtschaltung, `*57` / `*59`+Nr Übernahme, `*66/#66` Telefonsperre, `#0` Dienste zurücksetzen
- Wählsperren nach draußen (0900, 0137, Ausland …), Notrufe immer erlaubt
- Meldung verpasster Anrufe an Home Assistant (Webhook), optional auch „klingelt“/„angenommen“/„Ende“ in Echtzeit – auch für DECT-Telefone der FRITZ!Box über deren Anrufmonitor, z. B. für ein Lichtsignal (`HA_WEBHOOK_ANRUF`)
- Anleitungen: Linphone (Handy/PC), MicroSIP, GNOME Anrufe, OpenScape Desk Phone, andere SIP-Telefone, Funktionen, unterwegs per VPN, Fehlersuche, Dateien auf dem Server

## Aufbau

| Ordner | Inhalt |
|---|---|
| `telefonzentrale/` | Flask-App: `app.py` (Seiten), `speicher.py` (Daten, erzeugt Asterisk-Konfiguration, Sprachausgabe), `ami.py` (Asterisk Manager Interface), `auftrag.py` (Hintergrund-Sprachausgabe), `vorlagen/` (Jinja-Seiten) |
| `asterisk/extensions.conf` | statischer Wählplan; die veränderlichen Teile erzeugt die App nach `/etc/asterisk/web/` |
| `installation/` | `installieren.sh` (Erstinstallation), `aktualisieren.sh` (Update), systemd-Dienst, Passwort-Werkzeug, einmalige Übernahme alter Konfiguration |

Einstellungen liegen in `/var/lib/telefonzentrale/daten.json`; daraus entstehen bei jedem Speichern `nebenstellen.conf`, `postfaecher.conf`, `globals_web.conf` und `extensions_web.conf`. Schalter, die sich am Telefon ändern lassen (Anrufschutz, Umleitung …), stehen in der Asterisk-Datenbank (astdb).

## Installation (Debian/MX Linux, Asterisk 22 bereits installiert)

```sh
sudo apt install python3-flask gunicorn libttspico-utils sox asterisk-prompt-de   # bzw. Prompts passend zur Installation
sudo bash installation/installieren.sh
sudo telefonzentrale-passwort
```

Danach `https://<server>:8443` öffnen. Updates: `sudo bash installation/aktualisieren.sh`.

Optional Sprachausgabe: Piper in `/opt/tts/piper` (venv, `pip install piper-tts`) mit Stimmen in `/opt/tts/stimmen/piper/`; Coqui XTTS in `/opt/tts/xtts` (venv, `pip install "coqui-tts[codec]"`) mit Modell in `/opt/tts/stimmen/xtts/xtts_v2/`. **Das XTTS-Modell steht unter der CPML (nur nicht-kommerziell)** und ist nicht Teil dieses Projekts.

## Sicherheit

- Weboberfläche nur per HTTPS, Firewall nur fürs LAN, Anmeldung mit Sperre nach Fehlversuchen, CSRF-Schutz, strenge CSP
- Der Dienst läuft als eigener Benutzer mit gehärteter systemd-Unit; die AMI ist nur auf 127.0.0.1 erreichbar
- Passwörter, Schlüssel und Daten der Anlage gehören nicht ins Repository (siehe `.gitignore`)

Die Netzadressen (192.168.178.x) sind die meiner Installation und müssen ggf. angepasst werden (`TZ_SERVER`, `installieren.sh`, `extensions.conf`).

## Tests

```sh
python3 tests/test_fritz_telefonbuch.py   # Telefonbuch-Abgleich mit simulierter FRITZ!Box
python3 tests/test_kontakte.py            # Google/Outlook.com, Vorschläge, Verlauf (ohne Netz)
python3 tests/test_ldap_verzeichnis.py    # Spiegeln ins LDAP-Verzeichnis (simuliert)
python3 tests/test_carddav.py             # CardDAV-Adressbuch mit Digest-Anmeldung
python3 tests/test_proxy.py               # Aufrufer-Adresse hinter lokalem Reverse Proxy
```

## Versionen

Versionsnummern nach [Semantic Versioning](https://semver.org/lang/de/), jede Version als Git-Tag (`v1.1.0`). Was sich geändert hat, steht im [Änderungsprotokoll](CHANGELOG.md).

## Lizenz

[MIT-0](LICENSE) (MIT No Attribution): Jeder darf den Code ohne Bedingungen nutzen, ändern und weitergeben – auch ohne Namensnennung. Ohne Gewähr.

Asterisk, Piper und Coqui XTTS sind nicht Teil dieses Projekts und stehen unter eigenen Lizenzen (GPL-2.0, GPL-3.0, MPL-2.0; das XTTS-Modell unter CPML).
