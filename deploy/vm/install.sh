#!/usr/bin/env bash
# Install nf-sluice as a systemd service on an existing Nextflow VM (local mode).
# The VM's own nextflow, gcloud credentials and service account are used.
#   sudo ./deploy/vm/install.sh            then edit /etc/nf-sluice.env and restart
set -euo pipefail
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
DEST=/opt/nf-sluice
RUN_AS="${RUN_AS:-${SUDO_USER:-$USER}}"
mkdir -p "$DEST"
cp -r "$SRC/nf_sluice" "$SRC/requirements.txt" "$DEST/"
python3 -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install -q -r "$DEST/requirements.txt"
[ -f /etc/nf-sluice.env ] || sed "s#SLUICE_DATA_DIR=./data#SLUICE_DATA_DIR=/var/lib/nf-sluice#" "$SRC/.env.example" > /etc/nf-sluice.env
mkdir -p /var/lib/nf-sluice && chown "$RUN_AS" /var/lib/nf-sluice
cat > /etc/systemd/system/nf-sluice.service <<UNIT
[Unit]
Description=nf-sluice (Nextflow launcher and monitor)
After=network-online.target

[Service]
User=$RUN_AS
WorkingDirectory=$DEST
Environment=SLUICE_ENV_FILE=/etc/nf-sluice.env
Environment=PATH=/usr/local/bin:/usr/bin:/bin:$(dirname "$(command -v nextflow || echo /usr/local/bin/nextflow)")
ExecStart=$DEST/venv/bin/uvicorn nf_sluice.main:app --host 127.0.0.1 --port 8080
Restart=on-failure
# Head processes run in their own session, so restarting the service does not kill running pipelines.
KillMode=process

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now nf-sluice
echo "nf-sluice is running on 127.0.0.1:8080 on this VM."
echo "From your laptop: gcloud compute ssh $(hostname) -- -L 8080:localhost:8080   then open http://localhost:8080"
