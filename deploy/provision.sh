#!/usr/bin/env bash
# Provisión del VPS — ARQUITECTURA.md §4 Sprint 0.
#
# TODAVÍA NO SE EJECUTA. El Sprint 1 corre en Docker sobre la máquina de desarrollo (ADR-0011);
# esto está escrito para cuando toque migrar, y sobre todo para que la decisión de *dónde*
# alojar (§2.3) se tome con los datos del sprint y no con prisa el día del despliegue.
#
# Recordatorio de §2.3: durante el observatorio va en **Hetzner Ashburn** (minimizar el retraso
# de detección respecto a PumpPortal, que está en Nueva York). Sólo si se pasa el gate de §8 se
# migra a **Falkenstein** (los 68 ms hacia el leader pasan a dominar) y se vuelve a medir.
#
# Uso (como root, en un VPS recién creado):
#   bash provision.sh <usuario> <tu-clave-publica-ssh>

set -euo pipefail

USUARIO="${1:?uso: provision.sh <usuario> <clave-ssh-publica>}"
CLAVE_SSH="${2:?falta la clave publica SSH}"
APP_DIR="/opt/memecoin"

echo "==> 1. Sistema al día"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q && apt-get upgrade -y -q
apt-get install -y -q --no-install-recommends \
  python3.12 python3.12-venv python3-pip git ufw chrony curl ca-certificates unattended-upgrades

echo "==> 2. Usuario sin privilegios (§4 Sprint 0)"
id -u "$USUARIO" &>/dev/null || adduser --disabled-password --gecos "" "$USUARIO"
install -d -m 700 -o "$USUARIO" -g "$USUARIO" "/home/$USUARIO/.ssh"
echo "$CLAVE_SSH" > "/home/$USUARIO/.ssh/authorized_keys"
chmod 600 "/home/$USUARIO/.ssh/authorized_keys"
chown "$USUARIO:$USUARIO" "/home/$USUARIO/.ssh/authorized_keys"

echo "==> 3. SSH: sólo por clave"
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin no/'              /etc/ssh/sshd_config
sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sed -i 's/^#\?KbdInteractiveAuthentication.*/KbdInteractiveAuthentication no/' /etc/ssh/sshd_config
sshd -t && systemctl restart ssh

echo "==> 4. Cortafuegos: cerrado salvo SSH (§4 Sprint 0)"
# El listener sólo hace conexiones SALIENTES. No hay ningún puerto que abrir.
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw --force enable

echo "==> 5. Reloj disciplinado (ADR-0006)"
# Sin esto, `clock_offset_ms` no significa nada y el retraso de detección del Sprint 4 —el dato
# que decide si el copy-trading sigue vivo— se queda sin barra de error.
systemctl enable --now chrony
chronyc makestep || true
sleep 2
chronyc tracking | sed 's/^/    /'

echo "==> 6. Actualizaciones de seguridad automáticas"
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "==> 7. Directorios de la aplicación"
install -d -m 755 -o "$USUARIO" -g "$USUARIO" "$APP_DIR"
install -d -m 750 -o "$USUARIO" -g "$USUARIO" "$APP_DIR/data" "$APP_DIR/data/raw" "$APP_DIR/data/parquet"
# Los secretos van fuera del árbol del proyecto, con permisos 600 (§7.1).
install -d -m 700 -o "$USUARIO" -g "$USUARIO" /etc/memecoin

echo
echo "=============================================================="
echo " Provisión terminada. Siguiente:"
echo "   1. Clonar el repo en $APP_DIR (como $USUARIO)"
echo "   2. python3.12 -m venv .venv && .venv/bin/pip install ."
echo "   3. Poner los secretos en /etc/memecoin/ con permisos 600"
echo "   4. cp deploy/*.service deploy/*.timer /etc/systemd/system/"
echo "   5. systemctl daemon-reload && systemctl enable --now memecoin-listener"
echo "   6. systemctl enable --now memecoin-compact.timer memecoin-replay-verify.timer"
echo
echo " NO se crea ninguna wallet. Regla de §4: hasta la semana 8 no se firma nada."
echo "=============================================================="
