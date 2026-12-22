#!/bin/bash
# Nur das Programm der Telefonzentrale erneuern (ohne Asterisk anzufassen). Als root.
set -euo pipefail
Q=$(cd "$(dirname "$0")/.." && pwd)
rm -rf /opt/telefonzentrale.neu; mkdir -p /opt/telefonzentrale.neu
cp -r "$Q/telefonzentrale" /opt/telefonzentrale.neu/
find /opt/telefonzentrale.neu -name __pycache__ -prune -exec rm -rf {} +
chown -R root:root /opt/telefonzentrale.neu; chmod -R go-w /opt/telefonzentrale.neu
rm -rf /opt/telefonzentrale.alt; mv /opt/telefonzentrale /opt/telefonzentrale.alt; mv /opt/telefonzentrale.neu /opt/telefonzentrale
install -m 640 -o root -g asterisk "$Q/asterisk/extensions.conf" /etc/asterisk/extensions.conf
install -m 644 "$Q/installation/telefonzentrale.service" /etc/systemd/system/telefonzentrale.service; systemctl daemon-reload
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
install -d -o telefonzentrale -g telefonzentrale -m 700 /var/lib/telefonzentrale/cache
asterisk -rx "dialplan reload" >/dev/null
systemctl restart telefonzentrale; sleep 2; systemctl is-active telefonzentrale
