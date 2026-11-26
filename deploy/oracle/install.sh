#!/usr/bin/env bash
# Run on the new Ubuntu 24.04 instance after extracting the code into /opt/memecoin.
# This prepares the service; it does not enable capture before data migration.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'Use sudo bash deploy/oracle/install.sh'; exit 1; }
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || {
    echo 'This installer targets Ubuntu 24.04.'; exit 1;
}
cd /opt/memecoin
[[ -f pyproject.toml && -f deploy/oracle/memecoin-research.service ]] || exit 1
if systemctl is-active --quiet memecoin-research.service; then
    echo 'Stop the existing service before updating.'; exit 1
fi
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y --no-install-recommends python3.12 python3.12-venv ca-certificates
id memecoin >/dev/null 2>&1 || useradd --system --home-dir /opt/memecoin --shell /usr/sbin/nologin memecoin
install -d -o memecoin -g memecoin -m 700 data data/operations
# Never replace an existing environment or data archive.
if [[ ! -d .venv ]]; then
    install -d -o memecoin -g memecoin -m 700 .venv
    runuser -u memecoin -- python3.12 -m venv .venv
fi
runuser -u memecoin -- .venv/bin/python -m pip install --only-binary=:all: .
runuser -u memecoin -- .venv/bin/python -c 'import memecoin, pyarrow, httpx, websockets; print("Runtime imports OK")'
install -o root -g root -m 644 deploy/oracle/memecoin-research.service /etc/systemd/system/
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/memecoin-research.service
echo 'Prepared, NOT started. Transfer the stopped data snapshot and .env before activation.'
