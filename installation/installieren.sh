#!/bin/bash
# Installiert die Telefonzentrale auf dem MX. Als root ausführen, aus dem Ordner mit den Dateien.
set -euo pipefail
Q=$(cd "$(dirname "$0")/.." && pwd)
E=/etc/asterisk

echo "== Benutzer und Ordner"
id telefonzentrale >/dev/null 2>&1 || useradd -r -U -G asterisk -d /var/lib/telefonzentrale -s /usr/sbin/nologin -c "Telefonzentrale Web" telefonzentrale
install -d -o telefonzentrale -g telefonzentrale -m 700 /var/lib/telefonzentrale
install -d -o root -g telefonzentrale -m 750 /etc/telefonzentrale /etc/telefonzentrale/tls
install -d -o telefonzentrale -g asterisk -m 2750 $E/web
install -d -o telefonzentrale -g asterisk -m 2775 /var/lib/asterisk/sounds/web
rm -rf /opt/telefonzentrale.neu; mkdir -p /opt/telefonzentrale.neu
cp -r "$Q/telefonzentrale" /opt/telefonzentrale.neu/
find /opt/telefonzentrale.neu -name __pycache__ -prune -exec rm -rf {} +
chown -R root:root /opt/telefonzentrale.neu; chmod -R go-w /opt/telefonzentrale.neu
rm -rf /opt/telefonzentrale.alt; [ -d /opt/telefonzentrale ] && mv /opt/telefonzentrale /opt/telefonzentrale.alt
mv /opt/telefonzentrale.neu /opt/telefonzentrale
install -m 755 "$Q/installation/telefonzentrale-passwort" /usr/local/sbin/telefonzentrale-passwort

echo "== Asterisk: Rechte für Anrufbeantworter und Protokolle"
mkdir -p /etc/systemd/system/asterisk.service.d
printf '[Service]\nUMask=0002\n' > /etc/systemd/system/asterisk.service.d/umask.conf
chmod -R g+rwX /var/spool/asterisk/voicemail
find /var/spool/asterisk/voicemail -type d -exec chmod g+s {} +
touch /var/log/asterisk/anrufliste.csv; chown asterisk:asterisk /var/log/asterisk/anrufliste.csv; chmod 664 /var/log/asterisk/anrufliste.csv
chmod 640 /var/log/asterisk/sicherheit.log 2>/dev/null || true; chgrp asterisk /var/log/asterisk/sicherheit.log 2>/dev/null || true
sed -i 's#^/var/log/asterisk/\*.log {#/var/log/asterisk/*.log /var/log/asterisk/anrufliste.csv {#' /etc/logrotate.d/asterisk
grep -q "create 0664" /etc/logrotate.d/asterisk || sed -i 's/^  notifempty$/  notifempty\n  create 0664 asterisk asterisk/' /etc/logrotate.d/asterisk

echo "== Asterisk Manager (nur 127.0.0.1)"
if [ ! -f /etc/telefonzentrale/ami.conf ]; then
  P=$(openssl rand -base64 48 | tr -dc A-Za-z0-9 | cut -c1-32)
  printf 'benutzer=telefonzentrale\npasswort=%s\n' "$P" > /etc/telefonzentrale/ami.conf
  printf '[telefonzentrale]\nsecret=%s\ndeny=0.0.0.0/0.0.0.0\npermit=127.0.0.1/255.255.255.255\nread=system,call,reporting,command,dialplan,originate\nwrite=system,call,reporting,command,originate\nwritetimeout=5000\n' "$P" > $E/manager_geheim.conf
fi
chown root:telefonzentrale /etc/telefonzentrale/ami.conf; chmod 640 /etc/telefonzentrale/ami.conf
chown root:asterisk $E/manager_geheim.conf; chmod 640 $E/manager_geheim.conf
cat > $E/manager.conf <<'EOT'
; Asterisk Manager – nur lokal für die Telefonzentrale
[general]
enabled = yes
port = 5038
bindaddr = 127.0.0.1
displayconnects = no
timestampevents = no
#include manager_geheim.conf
EOT
chown root:asterisk $E/manager.conf; chmod 640 $E/manager.conf

echo "== Bestehende Nebenstellen übernehmen"
python3 "$Q/installation/uebernehmen.py"
chown telefonzentrale:telefonzentrale /var/lib/telefonzentrale/daten.json

echo "== Konfiguration und Ansagen erzeugen"
runuser -u telefonzentrale -g telefonzentrale -G asterisk -- python3 - <<'EOT'
import sys; sys.path.insert(0, "/opt/telefonzentrale")
from telefonzentrale import speicher as sp
d = sp.laden(); sp.erzeugen(d)
for name, text in d["ansagen"].items(): sp.ansage_erzeugen(name, text)
print("erzeugt")
EOT

echo "== Asterisk-Dateien umstellen"
for f in extensions.conf pjsip.conf voicemail.conf; do [ -f $E/$f.vor-telefonzentrale ] || cp -p $E/$f $E/$f.vor-telefonzentrale; done
install -m 640 -o root -g asterisk "$Q/asterisk/extensions.conf" $E/extensions.conf
sed -i -e 's/^#include pjsip_nebenstellen.conf/#include web\/nebenstellen.conf/' -e '/^\[nebenstelle\](!)/,/^\[/ s/^context=intern$/context=von-telefon\ncall_group=1\npickup_group=1/' $E/pjsip.conf
sed -i 's/^#include voicemail_postfaecher.conf/#include web\/postfaecher.conf/' $E/voicemail.conf
grep -q "web/nebenstellen.conf" $E/pjsip.conf && grep -q "context=von-telefon" $E/pjsip.conf && grep -q "web/postfaecher.conf" $E/voicemail.conf

echo "== Zertifikat (selbst signiert, 10 Jahre)"
if [ ! -f /etc/telefonzentrale/tls/zertifikat.pem ]; then
  openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj "/CN=mx Telefonzentrale" \
    -addext "subjectAltName=IP:192.168.178.155,DNS:mx,DNS:mx.fritz.box,DNS:mx.local" \
    -keyout /etc/telefonzentrale/tls/schluessel.pem -out /etc/telefonzentrale/tls/zertifikat.pem 2>/dev/null
fi
chown root:telefonzentrale /etc/telefonzentrale/tls/*.pem; chmod 640 /etc/telefonzentrale/tls/*.pem

echo "== Dienste"
install -m 644 "$Q/installation/telefonzentrale.service" /etc/systemd/system/telefonzentrale.service
install -m 755 "$Q/installation/fritzbox-telefonbuch-einrichten" /usr/local/sbin/fritzbox-telefonbuch-einrichten
install -m 755 "$Q/installation/kontakte-einrichten" /usr/local/sbin/kontakte-einrichten
install -m 755 "$Q/installation/ldap-einrichten.sh" /usr/local/sbin/ldap-einrichten
install -m 644 "$Q/installation/telefonzentrale-bereitstellung.service" /etc/systemd/system/
dpkg -s python3-qrcode >/dev/null 2>&1 || DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3-qrcode >/dev/null || true
ufw allow from "${LAN:-192.168.178.0/24}" to any port 8080 proto tcp comment 'Linphone-Fernkonfiguration (nur LAN)' >/dev/null 2>&1 || true
systemctl daemon-reload; systemctl enable telefonzentrale-bereitstellung >/dev/null 2>&1; systemctl restart telefonzentrale-bereitstellung
[ -f /etc/telefonzentrale/ldap.conf ] && /usr/local/sbin/ldap-einrichten >/dev/null || true
install -m 644 "$Q/installation/telefonzentrale-kontakte.service" "$Q/installation/telefonzentrale-kontakte.timer" /etc/systemd/system/
install -m 644 "$Q/installation/telefonzentrale-telefonbuch.service" "$Q/installation/telefonzentrale-telefonbuch.timer" /etc/systemd/system/
install -m 644 "$Q/installation/telefonzentrale-systemlast.service" "$Q/installation/telefonzentrale-systemlast.timer" /etc/systemd/system/
install -m 644 "$Q/installation/telefonzentrale-anrufmonitor.service" /etc/systemd/system/
systemctl daemon-reload; systemctl enable --now telefonzentrale-telefonbuch.timer telefonzentrale-systemlast.timer >/dev/null 2>&1 || true
# Anrufmonitor nur, wenn das Klingel-Signal für Home Assistant eingerichtet ist
if grep -q "^HA_WEBHOOK_ANRUF=" /etc/asterisk/extensions_geheim.conf 2>/dev/null; then
    systemctl enable telefonzentrale-anrufmonitor >/dev/null 2>&1; systemctl restart telefonzentrale-anrufmonitor
fi
[ -n "$(ls /var/lib/telefonzentrale/quellen/*-zugang.json 2>/dev/null)" ] && systemctl enable --now telefonzentrale-kontakte.timer >/dev/null 2>&1 || true
systemctl daemon-reload
systemctl restart asterisk
sleep 6
systemctl enable telefonzentrale >/dev/null 2>&1
systemctl restart telefonzentrale
ufw allow from 192.168.178.0/24 to any port 8443 proto tcp comment 'Telefonzentrale Web (nur LAN)' >/dev/null
sleep 2
systemctl is-active asterisk telefonzentrale
[ -f /etc/telefonzentrale/admin.hash ] || echo "!! Noch kein Passwort: sudo telefonzentrale-passwort"
