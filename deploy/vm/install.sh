#!/usr/bin/env bash
# Install nf-cockpit as a systemd service on an existing Nextflow VM (local mode).
# The VM's own nextflow, gcloud credentials and service account are used.
#   sudo ./deploy/vm/install.sh            then edit /etc/nf-cockpit.env and restart
set -euo pipefail
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
DEST=/opt/nf-cockpit
RUN_AS="${RUN_AS:-${SUDO_USER:-$USER}}"
mkdir -p "$DEST"
cp -r "$SRC/cockpit" "$SRC/requirements.txt" "$DEST/"
python3 -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install -q -r "$DEST/requirements.txt"
[ -f /etc/nf-cockpit.env ] || sed "s#COCKPIT_DATA_DIR=./data#COCKPIT_DATA_DIR=/var/lib/nf-cockpit#" "$SRC/.env.example" > /etc/nf-cockpit.env
mkdir -p /var/lib/nf-cockpit && chown "$RUN_AS" /var/lib/nf-cockpit
cat > /etc/systemd/system/nf-cockpit.service <<UNIT
[Unit]
Description=nf-cockpit (Nextflow launcher and monitor)
After=network-online.target

[Service]
User=$RUN_AS
WorkingDirectory=$DEST
Environment=COCKPIT_ENV_FILE=/etc/nf-cockpit.env
Environment=PATH=/usr/local/bin:/usr/bin:/bin:$(dirname "$(command -v nextflow || echo /usr/local/bin/nextflow)")
ExecStart=$DEST/venv/bin/uvicorn cockpit.main:app --host 127.0.0.1 --port 8080
Restart=on-failure
# Head processes run in their own session, so restarting the service does not kill running pipelines.
KillMode=process

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now nf-cockpit
echo "nf-cockpit is running on 127.0.0.1:8080 on this VM."
echo "From your laptop: gcloud compute ssh $(hostname) -- -L 8080:localhost:8080   then open http://localhost:8080"
