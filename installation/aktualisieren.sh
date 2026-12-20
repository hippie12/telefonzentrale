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
install -m 644 "$Q/installation/telefonzentrale-telefonbuch.service" "$Q/installation/telefonzentrale-telefonbuch.timer" /etc/systemd/system/
systemctl daemon-reload; systemctl enable --now telefonzentrale-telefonbuch.timer >/dev/null 2>&1 || true
install -d -o telefonzentrale -g telefonzentrale -m 700 /var/lib/telefonzentrale/cache
asterisk -rx "dialplan reload" >/dev/null
systemctl restart telefonzentrale; sleep 2; systemctl is-active telefonzentrale
