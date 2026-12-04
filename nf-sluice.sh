#!/usr/bin/env bash
# nf-sluice helper for a clone of the repository (with the package installed: just use `nf-sluice`).
#   ./nf-sluice.sh demo    try the UI with a simulated Nextflow (no Java or GCP needed)
#   ./nf-sluice.sh local   run against your real nextflow (reads .env)
#   ./nf-sluice.sh test    run the test-suite
set -euo pipefail
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
if ! "$PY" -c "import fastapi" 2>/dev/null; then
  if [ "${1:-}" != "test" ]; then echo "Install dependencies first: pip install -r requirements.txt" >&2; exit 1; fi
fi
case "${1:-local}" in
  demo)  exec "$PY" -m nf_sluice.cli demo --port "${SLUICE_PORT:-8080}" ${SLUICE_DEMO_DIR:+--dir "$SLUICE_DEMO_DIR"} ;;
  local) exec "$PY" -m nf_sluice.cli serve ;;
  test)  exec "$PY" -m pytest -q tests ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
