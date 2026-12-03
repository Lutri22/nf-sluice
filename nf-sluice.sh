#!/usr/bin/env bash
# nf-sluice helper.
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
  demo)
    D="${SLUICE_DEMO_DIR:-/tmp/nf-sluice-demo}"
    mkdir -p "$D/bucket/run_001"
    if [ ! -d "$D/repo/.git" ]; then
      rm -rf "$D/repo" && cp -r devtools/demo-pipeline "$D/repo"
      (cd "$D/repo" && git init -q -b main && git add . && git -c user.email=demo@x -c user.name=demo commit -qm demo && git tag 1.2.0)
      for s in LIVER_1 LIVER_2 BRAIN_1 BRAIN_2; do for r in 1 2; do echo demo > "$D/bucket/run_001/${s}_S1_L001_R${r}_001.fastq.gz"; done; done
    fi
    echo "Demo pipeline repo: $D/repo  (add it on the Pipelines page)"
    echo "Demo FASTQ folder:  $D/bucket/run_001"
    export SLUICE_ENV_FILE=/dev/null SLUICE_DATA_DIR="$D/data" SLUICE_STORAGE_ROOTS="$D/bucket" \
      SLUICE_NEXTFLOW_BIN="$PWD/devtools/fake_nextflow.py" SLUICE_GCP_PROJECT=demo-project \
      SLUICE_WORK_DIR="$D/work" FAKE_NF_SPEED="${FAKE_NF_SPEED:-0.6}" SLUICE_TRIGGER_POLL_SECONDS=10
    exec "$PY" -m uvicorn nf_sluice.main:app --host 127.0.0.1 --port "${SLUICE_PORT:-8080}"
    ;;
  local)
    exec "$PY" -m uvicorn nf_sluice.main:app --host "${SLUICE_HOST:-127.0.0.1}" --port "${SLUICE_PORT:-8080}"
    ;;
  test)
    exec "$PY" -m pytest -q tests
    ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
