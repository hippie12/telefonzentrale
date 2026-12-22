# Änderungsprotokoll

Alle nennenswerten Änderungen an der Telefonzentrale. Das Format folgt
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), die Versionsnummern
[Semantic Versioning](https://semver.org/lang/de/):

- **PATCH** (1.1.x) – Fehler behoben, sonst keine Änderung
- **MINOR** (1.x.0) – neue Funktionen, alles Bisherige funktioniert weiter
- **MAJOR** (x.0.0) – Änderungen, nach denen man beim Update etwas anpassen muss

## [Unveröffentlicht]

## [1.13.0] – 2026-12-22

### Neu
- **Betrieb hinter einem Reverse Proxy** auf demselben Rechner (z. B. nginx mit eigenem Namen wie `telefon.home.example`): Kommt eine Anfrage von `127.0.0.1`, gilt die Adresse aus `X-Forwarded-For` als Aufrufer. Damit sperren Fehlversuche beim Anmelden, bei der Fernkonfiguration und bei CardDAV weiterhin nur das jeweilige Gerät statt aller Geräte hinter dem Proxy. Bei direktem Zugriff auf Port 8443 wird der Kopf ignoriert und lässt sich nicht fälschen. Der Proxy muss `X-Forwarded-For` auf `$remote_addr` setzen (nicht anhängen)

## [1.12.1] – 2026-12-22

### Behoben
- **An einem FRITZ!Box-Telefon (DECT/analog) angenommene Anrufe landeten weiter in „Verpasste Anrufe“**, und das Lichtsignal bekam gleichzeitig `ende` und `angenommen`. Die FRITZ!Box schickt Asterisk dabei Auflege-Ursache 16 (wie beim Auflegen des Anrufers), nicht 26 – die Prüfung aus 1.12.0 griff also nie. Asterisk fragt jetzt nach dem Auflegen den Anrufmonitor (`http://127.0.0.1:8095/woanders`, nur lokal, wartet bis zu 3 s auf die FRITZ!Box) und meldet nur dann `ende` und „verpasst“, wenn dort niemand angenommen hat. Läuft der Anrufmonitor nicht, gilt „nein“. `ereignis=woanders` entfällt wieder

## [1.12.0] – 2026-12-22

### Neu
- **Anrufmonitor der FRITZ!Box** (Dienst `telefonzentrale-anrufmonitor`): Wird ein Anruf von außen an einem DECT- oder analogen Telefon der FRITZ!Box angenommen, meldet er `ereignis=angenommen` und nach dem Auflegen `ereignis=ende` an den Klingel-Webhook (`HA_WEBHOOK_ANRUF`). Gespräche über Asterisk meldet weiterhin Asterisk selbst. Keine Zugangsdaten nötig, nur den Anrufmonitor einmal am Telefon mit `#96*5*` einschalten. Läuft nur, wenn `HA_WEBHOOK_ANRUF` gesetzt ist; Nebenstellen über `TZ_ANRUFMONITOR_NEBENSTELLEN` (Standard `0-2,10-19`)

### Behoben
- Wird ein Anruf an einem anderen Telefon angenommen, schickt Asterisk statt `ende` jetzt `ereignis=woanders` – das Ende des Gesprächs meldet dann der Anrufmonitor
- Seit 1.10.1 wurden Anrufe, die an einem anderen Telefon (z. B. DECT an der FRITZ!Box) angenommen wurden, als **verpasst** gemeldet. Asterisk wertet jetzt die Auflege-Ursache aus (26 = woanders angenommen)

## [1.11.0] – 2026-12-22

### Neu
- Klingel-Signal: beim Annehmen durch eine Nebenstelle kommt jetzt `ereignis=angenommen` (bisher `ende`); `ende` folgt nach dem Auflegen. Anrufbeantworter und Sprachmenü melden weiterhin `ende`

## [1.10.1] – 2026-12-22

### Behoben
- **Verpasste Anrufe wurden nicht gemeldet, wenn der Anrufer während des Klingelns auflegte.** Die Auswertung lag in einer `h`-Extension von `[eingang]`; legt der Anrufer auf, während Asterisk im Unterprogramm `[klingeln]` steht, wird diese nicht ausgeführt. Sie läuft jetzt als Hangup-Handler `[eingang-ende]` und damit nach jedem Anruf von außen – auch nach dem Sprachmenü
- Dadurch kommt auch „ende“ für das Klingel-Signal (1.10.0) zuverlässig an

## [1.10.0] – 2026-12-22

### Neu
- **Klingeln an Home Assistant melden**: Bei Anrufen von außen schickt Asterisk `ereignis=klingelt`, beim Annehmen, beim Anrufbeantworter oder wenn der Anrufer auflegt `ereignis=ende` an einen zweiten Webhook (`HA_WEBHOOK_ANRUF` in `extensions_geheim.conf`). Gedacht für Lichtsignale u. Ä.; übertragen wird nur das Ereignis, keine Rufnummer. Ohne `HA_WEBHOOK_ANRUF` passiert nichts. Kurze Zeitlimits (1 s Verbindung, 2 s Antwort), damit kein Anruf auf Home Assistant wartet. Bei Nachtschaltung und gesperrten Nummern wird nichts gemeldet
- `[klingeln]` nimmt als drittes Argument zusätzliche Dial-Optionen an

## [1.9.4] – 2026-12-20

### Geändert
- Sprachmenü: der unsichtbare Standardknopf (Enter = Speichern) wird per Stylesheet ausgeblendet (`button.standard`) statt mit `hidden`/`tabindex`/`aria-hidden` im HTML

## [1.9.3] – 2026-12-20

### Behoben
- **Sprachmenü: Stimme wechseln** – neben der Stimmenauswahl gibt es jetzt den Knopf „Mit dieser Stimme vorlesen“ (speichert und erzeugt die Ansage neu). „Speichern“ liest die Ansage auch dann neu vor, wenn nur die Stimme geändert wurde; bisher wurde die Stimme gemerkt, die Ansage aber nicht neu erzeugt. Das Häkchen „auch ohne Textänderung neu vorlesen“ entfällt
- Enter in einem Eingabefeld speichert nur und startet kein (bei XTTS minutenlanges) Vorlesen

## [1.9.2] – 2026-12-20

### Behoben
- **Angemeldete Geräte wurden als „nicht angemeldet“ angezeigt** (Übersicht und Nebenstellen): Asterisk 22 meldet Kontakte als `11;@<hash>` ohne `Aor`-Feld, die Weboberfläche erwartete `11/sip:…`. Die Nebenstelle wird jetzt aus `Endpoint` bzw. beiden Schreibweisen gelesen

## [1.9.1] – 2026-12-20

### Behoben
- **Linphone meldete sich nach dem Einrichten von CardDAV nicht mehr an** (401): CardDAV nutzte den Realm „Telefonanlage“, SIP den Realm „asterisk“. Linphone speichert die Zugangsdaten je Realm und schrieb beim CardDAV-Login den Realm des SIP-Kontos um. CardDAV verwendet jetzt denselben Realm wie Asterisk. Bereits betroffene Linphone-Installationen: im Konto den Realm leeren oder auf `asterisk` setzen

## [1.9.0] – 2026-12-20

### Neu
- **Auslastung des MX** unter *System*: Prozessor, Arbeitsspeicher und Prozessortemperatur als Diagramme (1, 6, 24 oder 48 Stunden) mit aktuellen Werten und Tabellenansicht
- Linie = Durchschnitt, helles Band = Höchstwert je Abschnitt, damit kurze Lastspitzen sichtbar bleiben; Lücken (MX aus) unterbrechen die Linie; Werte beim Drüberfahren mit der Maus
- Diagramme werden auf dem Server als SVG gezeichnet – weiterhin kein JavaScript, Farben folgen dem gewählten Farbschema
- Messung jede Minute durch `telefonzentrale-systemlast.timer` (abgeschottet, ohne Netzwerk), Werte der letzten 48 Stunden in `/var/lib/telefonzentrale/systemlast.json`
- Temperatur aus `coretemp`/`k10temp` („Package id“), sonst `x86_pkg_temp` bzw. dem höchsten Fühler; ohne Fühler entfällt das Diagramm

## [1.8.1] – 2026-12-20

### Behoben
- **Umlaute auf der FRITZ!Box**: Kontakte wurden ohne XML-Kopf an `SetPhonebookEntryUID` geschickt. Die FRITZ!Box las sie dann als Windows-1252 („ü“ → „Ã¼“) und übersah zusätzlich `<uniqueid>` – jede Umbenennung legte einen neuen, verstümmelten Kontakt an. Jetzt immer mit `<?xml … encoding="utf-8"?>`, Nicht-ASCII zusätzlich als Zeichenreferenz (an FRITZ!OS 7.62 nachgeprüft)
- Verstümmelte Namen aus der FRITZ!Box werden beim Einlesen repariert (auch doppelt verstümmelte), und der Abgleich schreibt sie richtig auf die FRITZ!Box zurück
- Neu: `python3 -m telefonzentrale.fritz_telefonbuch --umlaute-reparieren` stellt verstümmelte Namen im Telefonbuch der Anlage aus Google/Outlook bzw. dem Verlauf wieder her

## [1.8.0] – 2026-12-20

### Neu
- Der Linphone-Einrichtungslink liefert jetzt auch die **Kontaktliste**: `[misc] contacts-vcard-list` zeigt auf `/bereitstellung/<link>/kontakte.vcf` (Telefonbuch und Nebenstellen als vCards). Linphone lädt sie beim Start und zeigt sie unter *Kontakte* – ohne CardDAV-Eintrag von Hand
- Die Kontaktliste kommt über denselben Weg wie die Einrichtung (HTTPS oder, wenn erlaubt, HTTP im Heimnetz) und gilt nur mit gültigem Link

## [1.7.0] – 2026-12-20

### Neu
- **CardDAV-Adressbuch** (nur lesen) mit Telefonbuch und Nebenstellen unter `/carddav/telefonbuch/` – damit stehen die Einträge in Linphone unter *Kontakte* (statt nur in der LDAP-Suche), mit DAVx⁵ im Android-Telefonbuch, auch in Thunderbird
- Anmeldung mit Nebenstelle und SIP-Passwort per HTTP-Digest (über HTTPS zusätzlich Basic); Sperre nach Fehlversuchen wie bei der Fernkonfiguration
- vCard 4.0 mit `TEL` und `IMPP:sip:…`, ETags, `getctag`, `sync-collection`, `addressbook-multiget`/`-query`, `.well-known/carddav`; Schreiben (PUT/DELETE/…) wird abgelehnt
- Erreichbar über HTTPS (8443) und – wenn „unverschlüsselt im Heimnetz“ erlaubt ist – über Port 8080 für Linphone
- Angaben auf der Seite *Zugangsdaten*; Test `python3 tests/test_carddav.py`

## [1.6.0] – 2026-12-20

### Neu
- **Linphone-Fernkonfiguration** (Remote Provisioning): je Nebenstelle ein geheimer Einrichtungslink mit QR-Code unter *Zugangsdaten*. Linphone holt darüber SIP-Konto, Passwort und das LDAP-Telefonbuch (mit `ldap_use_sal=0`) – beim Einrichten und bei jedem Start, Änderungen kommen so automatisch auf alle Geräte
- Link erneuern oder löschen, Anzeige der letzten Abrufe (Zeit, Adresse); falsche Links werden nach 20 Versuchen in 10 Minuten je Adresse gesperrt
- Abruf über HTTPS (Port 8443) und – nur wenn eingeschaltet – unverschlüsselt im Heimnetz über Port 8080 (eigener kleiner Dienst `telefonzentrale-bereitstellung`, Firewall nur LAN), falls Linphone das selbst ausgestellte Zertifikat ablehnt
- Anleitungen für Linphone (PC und Handy) um die automatische Einrichtung ergänzt

## [1.5.2] – 2026-12-20

### Behoben
- Anrufe von außen wurden sofort angenommen (Ansage „nicht erreichbar“ bzw. Anrufbeantworter), wenn keine Nebenstelle erreichbar war – nicht angemeldet, besetzt oder „Nicht stören“. Dadurch hörten auch die DECT-Telefone an der FRITZ!Box nach einem Klingeln auf. Jetzt klingelt es immer die eingestellte Klingelzeit, mindestens 20 Sekunden (≈ 4 Rufzeichen), bevor die Anlage annimmt

## [1.5.1] – 2026-12-20

### Geändert
- Anleitung „Telefonbuch am Telefon (LDAP)“: Linphone für Windows und Android getrennt beschrieben, Tabelle mit allen Feldern, Hinweis auf vertauschtes „DN binden“/„Suchbasis“
- LDAP-Server protokolliert Verbindungen, Anmeldungen und Suchen (`journalctl -u slapd`) – zur Fehlersuche bei Telefonen

### Behoben
- Anleitung: Linphone unter Windows erreicht den LDAP-Server nicht (`WSAEADDRNOTAVAIL`, weil Linphone die Adresse als `::ffff:…` auflöst) – Abhilfe `ldap_use_sal=0` beschrieben

## [1.5.0] – 2026-12-20

### Neu
- **LDAP-Verzeichnis für Telefone** (OpenLDAP): Telefonbuch und Nebenstellen als `inetOrgPerson` unter `ou=telefonbuch,dc=telefonanlage,dc=local` – zum Suchen und für Namen bei Anrufen in Linphone (ab 5.2), OpenScape Desk Phones, Yealink, Snom. Port 389 und 636 (LDAPS mit dem Zertifikat der Telefonzentrale), Firewall nur fürs Heimnetz
- Zwei Zugänge: Lesen für Telefone, Schreiben nur für die Telefonzentrale; kein anonymer Zugriff, Passwort-Hashes für niemanden lesbar
- Das Verzeichnis spiegelt das Telefonbuch automatisch (nach jeder Änderung und alle 2 Minuten), es schreibt nur Unterschiede
- Seite „Telefonbuch → Für Telefone (LDAP)“ mit allen Zugangsdaten und Suchfiltern, Anleitung „Telefonbuch am Telefon (LDAP)“
- Einrichtung: `sudo ldap-einrichten` (mehrfach ausführbar); Test `python3 tests/test_ldap_verzeichnis.py`

### Geändert
- Der Zeitgeber `telefonzentrale-telefonbuch` läuft jetzt auch ohne FRITZ!Box-Einrichtung (für das LDAP-Verzeichnis)

## [1.4.1] – 2026-12-20

### Behoben
- `kontakte-einrichten google`: Wurde versehentlich die Adresse der Google-Zustimmungsseite statt der Weiterleitungsadresse (`http://127.0.0.1:8765/…`) eingefügt, kam nur „passt nicht“ und das Programm brach ab. Jetzt erklärt es, was gebraucht wird, und lässt es direkt noch einmal versuchen

## [1.4.0] – 2026-12-20

### Neu
- **Google Kontakte und Outlook.com-Kontakte als Quelle** (nur lesend, optional): Kontakte einer Gruppe (Google-Label / Outlook-Kategorie, Standard „Telefonanlage“) werden alle 15 Minuten abgerufen; in Google und Outlook.com wird nie etwas geändert
- **Vorschläge mit Freigabe**: neue Nummern, geänderte Namen und in der Quelle entfernte Nummern erscheinen unter Telefonbuch → Vorschläge; einzeln oder gesammelt annehmen oder ablehnen, Namen vor dem Annehmen anpassen. Abgelehnte Vorschläge kommen erst wieder, wenn sich der Kontakt in der Quelle erneut ändert. Angenommenes geht automatisch weiter zur FRITZ!Box
- **Verlauf des Telefonbuchs**: jede Änderung – aus Weboberfläche, FRITZ!Box, Vorschlag oder Wiederherstellung – mit Zeit, altem/neuem Wert und Herkunft; jede frühere Version einer Nummer lässt sich wiederherstellen
- Einrichtung am MX: `sudo kontakte-einrichten google|microsoft` (Google: OAuth mit PKCE, Microsoft: Gerätecode); Anleitung „Google & Outlook.com-Kontakte“ mit den Schritten zur App-Registrierung
- Schutz: meldet eine Quelle ihre Gruppe plötzlich leer, bleibt der alte Stand erhalten
- Tests: `python3 tests/test_kontakte.py`

### Geändert
- Alle Änderungen am Telefonbuch laufen über eine gemeinsame Stelle, die den Verlauf schreibt (auch FRITZ!Box-Abgleich und Wiederherstellung einer Sicherung)

## [1.3.0] – 2026-12-20

### Neu
- **Telefonbuch-Abgleich mit der FRITZ!Box in beide Richtungen** (TR-064): neue, umbenannte und gelöschte Einträge werden jeweils auf die andere Seite übertragen – sofort nach einer Änderung in der Weboberfläche und alle 2 Minuten automatisch
- Drei-Wege-Abgleich mit dem Stand des letzten Laufs; der erste Abgleich führt nur zusammen und löscht nichts; bei Namenskonflikten gewinnt die FRITZ!Box (wird angezeigt)
- Löschschutz: Bei auffällig vielen Löschungen oder leerem FRITZ!Box-Telefonbuch hält der Abgleich an und fragt nach
- Kopie des FRITZ!Box-Telefonbuchs vor jedem Lauf und vor dem ersten Abgleich
- Einrichtung auf dem MX mit `sudo fritzbox-telefonbuch-einrichten` (Kennwort wird nur dort eingegeben)
- Telefonbuch-Seite: Status des Abgleichs, „Jetzt abgleichen“
- Test für den Abgleich: `python3 tests/test_fritz_telefonbuch.py`

### Geändert
- Telefonbuch und Sperrliste: Nummern mit weniger als 3 Ziffern werden abgewiesen

## [1.2.0] – 2026-12-20

### Neu
- System → Darstellung: **Farbschemen** wählbar – Automatisch (folgt dem Gerät), Tag, Nacht, Ozean, Lavendel, Wald, Abendrot, Terminal (Retro, Schreibmaschinenschrift) und Hoher Kontrast
- Die Auswahl gilt pro Browser (Cookie), jedes Gerät kann ein eigenes Schema haben; Vorschau jedes Schemas in seinen echten Farben
- Alle Schemen erfüllen die Kontrastvorgaben der WCAG (Text mindestens 7:1, Links, Knöpfe und Hinweise mindestens 4,5:1)

## [1.1.0] – 2026-12-20

### Neu
- System: **Sicherung herunterladen** – alle Einstellungen der Weboberfläche und die Schalter vom Telefon (Anrufschutz, Umleitung, Telefonsperre, Nachtschaltung, Telefonbuch, Sperrliste) als JSON-Datei
- System: **Wiederherstellen** in zwei Schritten – Datei wird streng geprüft und zusammengefasst, erst nach Bestätigung eingespielt; der vorherige Stand wird automatisch auf dem Server gesichert (die letzten 10 bleiben)
- System: **Neustart** der Telefonanlage (wenn gerade niemand telefoniert / sofort) und der Weboberfläche, jeweils mit Bestätigung
- System: Anzeige der Version und Link zu diesem Änderungsprotokoll
- Lizenz MIT-0

## [1.0.0] – 2026-12-20

Erste veröffentlichte Version.

### Neu
- Nebenstellen anlegen, ändern, löschen; zufällige Passwörter und Anrufbeantworter-PINs; Zugangsdaten zum Einrichten
- Anrufverteilung für Anrufe von außen mit Zeitplan und Nachtschaltung; Sammelruf 70
- Sprachmenü (Tasten 0–9) und Ansagen mit wählbarer Sprachausgabe: Pico, Piper, Coqui XTTS (im Hintergrund); Ansagen zusätzlich in HD (16 kHz)
- Anrufbeantworter: Nachrichten anhören, herunterladen, löschen; Begrüßung vorlesen lassen
- Telefonbuch, Sperrliste, Anrufliste mit Filter
- Kennzahlen wie bei der OpenScape Business: `*97/#97` Anrufschutz, `*11/*12/*13` + Ziel / `#1` Umleitung (alle/extern/intern), `*44/#44` Nachtschaltung, `*57` und `*59` + Nr. Übernahme, `*66/#66` Telefonsperre, `#0` Dienste zurücksetzen
- Wählsperren nach draußen (0900, 0137, Ausland …), Notrufe immer erlaubt
- Meldung verpasster Anrufe an Home Assistant
- Online-Anleitungen für Linphone, MicroSIP, GNOME Anrufe, OpenScape Desk Phone und andere SIP-Telefone; Funktionen, unterwegs per VPN, Fehlersuche, „Dateien auf dem MX“

### Behoben (vor der Veröffentlichung)
- Anrufe kamen nicht durch, wenn ein Telefon angemeldet war: die Geräteadresse (`sip:…`) wurde am Doppelpunkt abgeschnitten
- Umleitung erkannte das Ziel, rief es aber nicht an
- Ohne Anrufbeantworter wurde der Anruf von außen wortlos beendet – jetzt kommt die Ansage „nicht erreichbar“
- Anrufliste: Einträge wurden nicht geschrieben (Trennzeichen `;` ist in Asterisk ein Kommentar)
- Anrufe vom Handy mit `+49…` wurden nicht nach draußen vermittelt

[Unveröffentlicht]: https://github.com/hippie12/telefonzentrale/compare/v1.9.4...HEAD
[1.9.4]: https://github.com/hippie12/telefonzentrale/compare/v1.9.3...v1.9.4
[1.9.3]: https://github.com/hippie12/telefonzentrale/compare/v1.9.2...v1.9.3
[1.9.2]: https://github.com/hippie12/telefonzentrale/compare/v1.9.1...v1.9.2
[1.9.1]: https://github.com/hippie12/telefonzentrale/compare/v1.9.0...v1.9.1
[1.9.0]: https://github.com/hippie12/telefonzentrale/compare/v1.8.1...v1.9.0
[1.8.1]: https://github.com/hippie12/telefonzentrale/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/hippie12/telefonzentrale/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/hippie12/telefonzentrale/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/hippie12/telefonzentrale/compare/v1.5.2...v1.6.0
[1.5.2]: https://github.com/hippie12/telefonzentrale/compare/v1.5.1...v1.5.2
[1.5.1]: https://github.com/hippie12/telefonzentrale/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/hippie12/telefonzentrale/compare/v1.4.1...v1.5.0
[1.4.1]: https://github.com/hippie12/telefonzentrale/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/hippie12/telefonzentrale/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/hippie12/telefonzentrale/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/hippie12/telefonzentrale/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/hippie12/telefonzentrale/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/hippie12/telefonzentrale/releases/tag/v1.0.0
