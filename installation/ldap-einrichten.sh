#!/bin/bash
# LDAP-Verzeichnis für Telefone (OpenLDAP) einrichten – mehrfach ausführbar.
#  - Basis dc=telefonanlage,dc=local, Einträge unter ou=telefonbuch
#  - cn=telefonbuch: nur lesen (für Telefone), cn=schreiber: nur die Telefonzentrale
#  - kein anonymer Zugriff; ldap:// (389) und ldaps:// (636), Firewall nur fürs LAN
# Die Passwörter stehen in /etc/telefonzentrale/ldap.conf (root:telefonzentrale 0640).
set -euo pipefail
[ "$(id -u)" = 0 ] || exec sudo "$0" "$@"
BASIS="dc=telefonanlage,dc=local"
KONF=/etc/telefonzentrale/ldap.conf
LAN=${LAN:-192.168.178.0/24}
neues_pw() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-24; }

if ! dpkg -s slapd >/dev/null 2>&1; then
  ADMIN=$(neues_pw)   # wird nicht gespeichert – verwaltet wird als root über ldapi
  debconf-set-selections <<DEB
slapd slapd/no_configuration boolean false
slapd slapd/domain string telefonanlage.local
slapd shared/organization string Telefonanlage
slapd slapd/password1 password $ADMIN
slapd slapd/password2 password $ADMIN
slapd slapd/purge_database boolean false
slapd slapd/move_old_database boolean true
DEB
  unset ADMIN
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y -q slapd ldap-utils python3-ldap3 >/dev/null
debconf-communicate slapd <<<"PURGE" >/dev/null 2>&1 || true   # Admin-Passwort aus debconf entfernen

DB=$(ldapsearch -Q -LLL -Y EXTERNAL -H ldapi:/// -b cn=config "(olcSuffix=$BASIS)" dn | sed -n 's/^dn: //p')
[ -n "$DB" ] || { echo "Datenbank für $BASIS nicht gefunden – slapd anders konfiguriert?"; exit 1; }

# Passwörter (einmalig erzeugen)
if [ ! -f "$KONF" ]; then
  umask 027
  printf '; LDAP-Verzeichnis für Telefone – erzeugt von ldap-einrichten.sh\nlese_dn=cn=telefonbuch,%s\nlese_passwort=%s\nschreib_dn=cn=schreiber,%s\nschreib_passwort=%s\n' \
    "$BASIS" "$(neues_pw)" "$BASIS" "$(neues_pw)" > "$KONF"
  chown root:telefonzentrale "$KONF"; chmod 640 "$KONF"
fi
wert() { sed -n "s/^$1=//p" "$KONF"; }
hash_von() { local t; t=$(mktemp); chmod 600 "$t"; printf '%s' "$1" > "$t"; slappasswd -h '{SSHA}' -T "$t"; rm -f "$t"; }
LESE_HASH=$(hash_von "$(wert lese_passwort)")
SCHREIB_HASH=$(hash_von "$(wert schreib_passwort)")

# Zugriffsrechte und Grundeinstellungen
ldapmodify -Q -Y EXTERNAL -H ldapi:/// >/dev/null <<LDIF
dn: $DB
changetype: modify
replace: olcAccess
olcAccess: {0}to * by dn.exact=gidNumber=0+uidNumber=0,cn=peercred,cn=external,cn=auth manage by * break
olcAccess: {1}to attrs=userPassword by self =xw by anonymous auth by * none
olcAccess: {2}to dn.subtree="ou=telefonbuch,$BASIS" by dn.exact="cn=schreiber,$BASIS" write by dn.exact="cn=telefonbuch,$BASIS" read by * none
olcAccess: {3}to * by dn.exact="cn=schreiber,$BASIS" read by dn.exact="cn=telefonbuch,$BASIS" read by * none
-
replace: olcLimits
olcLimits: dn.exact="cn=telefonbuch,$BASIS" size.soft=500 size.hard=2000
LDIF
ldapmodify -Q -Y EXTERNAL -H ldapi:/// >/dev/null <<LDIF
dn: cn=config
changetype: modify
replace: olcDisallows
olcDisallows: bind_anon
-
replace: olcLogLevel
olcLogLevel: stats
LDIF

# Einträge: Organisationseinheit und die beiden Zugänge
eintrag() { # dn, ldif-Rest
  if ldapsearch -Q -LLL -Y EXTERNAL -H ldapi:/// -b "$1" -s base dn >/dev/null 2>&1; then return 1; fi
  printf 'dn: %s\n%s\n' "$1" "$2" | ldapadd -Q -Y EXTERNAL -H ldapi:/// >/dev/null; }
eintrag "ou=telefonbuch,$BASIS" $'objectClass: organizationalUnit\nou: telefonbuch\ndescription: Telefonbuch der Telefonanlage (wird von der Telefonzentrale gespiegelt)' || true
for z in "telefonbuch:$LESE_HASH:Lesezugang für Telefone" "schreiber:$SCHREIB_HASH:Schreibzugang der Telefonzentrale"; do
  cn=${z%%:*}; rest=${z#*:}; h=${rest%%:*}; beschr=${rest#*:}
  if ! eintrag "cn=$cn,$BASIS" "objectClass: organizationalRole
objectClass: simpleSecurityObject
cn: $cn
description: $beschr
userPassword: $h"; then
    printf 'dn: cn=%s,%s\nchangetype: modify\nreplace: userPassword\nuserPassword: %s\n' "$cn" "$BASIS" "$h" \
      | ldapmodify -Q -Y EXTERNAL -H ldapi:/// >/dev/null
  fi
done

# TLS mit dem Zertifikat der Telefonzentrale (ldaps:// auf 636)
install -d -o root -g openldap -m 750 /etc/ldap/tls
install -o root -g openldap -m 644 /etc/telefonzentrale/tls/zertifikat.pem /etc/ldap/tls/zertifikat.pem
install -o root -g openldap -m 640 /etc/telefonzentrale/tls/schluessel.pem /etc/ldap/tls/schluessel.pem
ldapmodify -Q -Y EXTERNAL -H ldapi:/// >/dev/null <<LDIF
dn: cn=config
changetype: modify
replace: olcTLSCertificateFile
olcTLSCertificateFile: /etc/ldap/tls/zertifikat.pem
-
replace: olcTLSCertificateKeyFile
olcTLSCertificateKeyFile: /etc/ldap/tls/schluessel.pem
LDIF
sed -i 's#^SLAPD_SERVICES=.*#SLAPD_SERVICES="ldap:/// ldaps:/// ldapi:///"#' /etc/default/slapd
systemctl restart slapd
systemctl enable slapd >/dev/null 2>&1

# Firewall: nur aus dem Heimnetz
ufw allow from "$LAN" to any port 389 proto tcp comment 'LDAP Telefonbuch (nur LAN)' >/dev/null
ufw allow from "$LAN" to any port 636 proto tcp comment 'LDAPS Telefonbuch (nur LAN)' >/dev/null
echo "LDAP-Verzeichnis bereit: $BASIS (Einträge unter ou=telefonbuch)."
