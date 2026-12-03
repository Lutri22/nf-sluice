#!/usr/bin/env bash
# Deploy nf-sluice serverlessly: Cloud Run (UI behind IAP + ingest), Firestore,
# per-run Nextflow head jobs on Google Batch, Cloud Scheduler tick, Eventarc
# bucket triggers. Safe to re-run: existing resources are kept.
#
#   PROJECT=my-proj REGION=europe-west1 BUCKET=my-proj-nextflow \
#   DATA_BUCKETS=sequencer-output,reference-data ACCESS=group:bioinfo@lab.org \
#   ./deploy/gcp/deploy.sh
set -euo pipefail

: "${PROJECT:?set PROJECT}"
: "${BUCKET:?set BUCKET (work dir, logs, samplesheets; created if missing)}"
REGION="${REGION:-europe-west1}"
DATA_BUCKETS="${DATA_BUCKETS:-}"        # comma-separated buckets people may browse / watch
RESULTS_BUCKETS="${RESULTS_BUCKETS:-}"  # comma-separated buckets pipelines write results to
ACCESS="${ACCESS:-}"                    # e.g. group:bioinfo@lab.org or user:me@lab.org
ADMINS="${ADMINS:-}"                    # comma-separated admin emails
NXF_VER="${NXF_VER:-25.10.0}"
SCM_SECRET="${SCM_SECRET:-}"            # Secret Manager secret holding a GitHub token (private repos)
BILLING_TABLE="${BILLING_TABLE:-}"      # project.dataset.gcp_billing_export_resource_v1_XXXX
SMTP_HOST="${SMTP_HOST:-}"              # optional email notifications, e.g. smtp.sendgrid.net
SMTP_USER="${SMTP_USER:-}"; SMTP_FROM="${SMTP_FROM:-}"
SMTP_PASSWORD_SECRET="${SMTP_PASSWORD_SECRET:-}"  # Secret Manager secret holding the SMTP password
cd "$(dirname "$0")/../.."

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
gcloud config set project "$PROJECT" >/dev/null
NUM=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')
REG="$REGION-docker.pkg.dev/$PROJECT/sluice"
APP_SA="sluice-app@$PROJECT.iam.gserviceaccount.com"
HEAD_SA="sluice-head@$PROJECT.iam.gserviceaccount.com"
INV_SA="sluice-invoker@$PROJECT.iam.gserviceaccount.com"
INGEST_URL="https://sluice-ingest-$NUM.$REGION.run.app"
UI_URL="https://sluice-$NUM.$REGION.run.app"

say "Enabling APIs"
gcloud services enable run.googleapis.com batch.googleapis.com compute.googleapis.com \
  firestore.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  cloudscheduler.googleapis.com eventarc.googleapis.com iap.googleapis.com logging.googleapis.com \
  secretmanager.googleapis.com pubsub.googleapis.com storage.googleapis.com

say "Firestore, bucket, image registry"
gcloud firestore databases describe --database='(default)' >/dev/null 2>&1 || \
  gcloud firestore databases create --location="$REGION" --type=firestore-native
gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 || \
  gcloud storage buckets create "gs://$BUCKET" --location="$REGION" --uniform-bucket-level-access
cat > /tmp/sluice-lifecycle.json <<'JSON'
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 30, "matchesPrefix": ["work/"]}}]}
JSON
gcloud storage buckets update "gs://$BUCKET" --lifecycle-file=/tmp/sluice-lifecycle.json  # work files expire after 30 days
gcloud artifacts repositories describe sluice --location="$REGION" >/dev/null 2>&1 || \
  gcloud artifacts repositories create sluice --repository-format=docker --location="$REGION"

say "Building images"
gcloud builds submit --config deploy/gcp/cloudbuild.yaml --substitutions="_REGION=$REGION,_NXF_VER=$NXF_VER" .

say "Service accounts and permissions"
for sa in sluice-app sluice-head sluice-invoker; do
  gcloud iam service-accounts describe "$sa@$PROJECT.iam.gserviceaccount.com" >/dev/null 2>&1 || \
    gcloud iam service-accounts create "$sa" --display-name="nf-sluice ${sa#sluice-}"
done
bind() { gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$1" --role="$2" --condition=None >/dev/null; }
bind "$APP_SA" roles/datastore.user
bind "$APP_SA" roles/batch.jobsEditor
bind "$HEAD_SA" roles/batch.jobsEditor
bind "$HEAD_SA" roles/batch.agentReporter
bind "$HEAD_SA" roles/logging.logWriter
bind "$HEAD_SA" roles/artifactregistry.reader
bind "$INV_SA" roles/eventarc.eventReceiver
if [ -n "$BILLING_TABLE" ]; then bind "$APP_SA" roles/bigquery.jobUser; bind "$APP_SA" roles/bigquery.dataViewer; fi
# the app launches head jobs as HEAD_SA; Nextflow launches task jobs as HEAD_SA too
gcloud iam service-accounts add-iam-policy-binding "$HEAD_SA" --member="serviceAccount:$APP_SA" --role=roles/iam.serviceAccountUser >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$HEAD_SA" --member="serviceAccount:$HEAD_SA" --role=roles/iam.serviceAccountUser >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$APP_SA" --role=roles/storage.objectAdmin >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$HEAD_SA" --role=roles/storage.objectAdmin >/dev/null
ROOTS="gs://$BUCKET/"
IFS=',' read -ra DB <<< "$DATA_BUCKETS"
for b in "${DB[@]}"; do
  gcloud storage buckets add-iam-policy-binding "gs://$b" --member="serviceAccount:$APP_SA" --role=roles/storage.objectViewer >/dev/null
  gcloud storage buckets add-iam-policy-binding "gs://$b" --member="serviceAccount:$HEAD_SA" --role=roles/storage.objectViewer >/dev/null
  ROOTS="$ROOTS,gs://$b/"
done
IFS=',' read -ra RB <<< "$RESULTS_BUCKETS"
for b in "${RB[@]}"; do
  gcloud storage buckets add-iam-policy-binding "gs://$b" --member="serviceAccount:$HEAD_SA" --role=roles/storage.objectAdmin >/dev/null
  gcloud storage buckets add-iam-policy-binding "gs://$b" --member="serviceAccount:$APP_SA" --role=roles/storage.objectViewer >/dev/null
  ROOTS="$ROOTS,gs://$b/"
done
if [ -n "$SCM_SECRET" ]; then
  gcloud secrets add-iam-policy-binding "$SCM_SECRET" --member="serviceAccount:$HEAD_SA" --role=roles/secretmanager.secretAccessor >/dev/null
fi

ENV="SLUICE_MODE=cloud,SLUICE_GCP_PROJECT=$PROJECT,SLUICE_GCP_REGION=$REGION"
ENV="$ENV,SLUICE_WORK_DIR=gs://$BUCKET/work,SLUICE_CACHE_URI=gs://$BUCKET/cache,SLUICE_RUNS_URI=gs://$BUCKET/sluice/runs"
ENV="$ENV,SLUICE_STAGING_URI=gs://$BUCKET/sluice,SLUICE_INGEST_URL=$INGEST_URL,SLUICE_HEAD_IMAGE=$REG/head:latest"
ENV="$ENV,SLUICE_PUBLIC_URL=$UI_URL,SLUICE_HEAD_SERVICE_ACCOUNT=$HEAD_SA,SLUICE_BATCH_SERVICE_ACCOUNT=$HEAD_SA,SLUICE_NXF_VER=$NXF_VER"
if [ -n "$SCM_SECRET" ]; then ENV="$ENV,SLUICE_SCM_SECRET=$SCM_SECRET"; fi
if [ -n "$BILLING_TABLE" ]; then ENV="$ENV,SLUICE_BILLING_TABLE=$BILLING_TABLE"; fi
if [ -n "$SMTP_HOST" ]; then ENV="$ENV,SLUICE_SMTP_HOST=$SMTP_HOST,SLUICE_SMTP_USER=$SMTP_USER,SLUICE_SMTP_FROM=$SMTP_FROM"; fi
SECRET_ARGS=()
if [ -n "$SMTP_PASSWORD_SECRET" ]; then
  gcloud secrets add-iam-policy-binding "$SMTP_PASSWORD_SECRET" --member="serviceAccount:$APP_SA" --role=roles/secretmanager.secretAccessor >/dev/null
  SECRET_ARGS=(--set-secrets="SLUICE_SMTP_PASSWORD=$SMTP_PASSWORD_SECRET:latest")
fi
# values containing commas need gcloud's alternate delimiter syntax
ENV_ARG="^;^${ENV//,/;};SLUICE_STORAGE_ROOTS=$ROOTS;SLUICE_ADMINS=$ADMINS"

say "Deploying the ingest service (head jobs, scheduler, bucket events)"
gcloud run deploy sluice-ingest --image="$REG/app:latest" --region="$REGION" --service-account="$APP_SA" \
  --no-allow-unauthenticated --set-env-vars="$ENV_ARG;SLUICE_SERVICE_ROLE=ingest" \
  --memory=1Gi --cpu=1 --max-instances=5 --timeout=300 "${SECRET_ARGS[@]}"
for sa in "$HEAD_SA" "$INV_SA"; do
  gcloud run services add-iam-policy-binding sluice-ingest --region="$REGION" \
    --member="serviceAccount:$sa" --role=roles/run.invoker >/dev/null
done

say "Deploying the UI behind Identity-Aware Proxy"
gcloud beta run deploy sluice --image="$REG/app:latest" --region="$REGION" --service-account="$APP_SA" \
  --no-allow-unauthenticated --iap \
  --set-env-vars="$ENV_ARG;SLUICE_SERVICE_ROLE=ui;SLUICE_AUTH=iap;SLUICE_IAP_AUDIENCE=/projects/$NUM/locations/$REGION/services/sluice" \
  --memory=1Gi --cpu=1 --max-instances=4 --timeout=3600 "${SECRET_ARGS[@]}"
gcloud services identity create --service=iap.googleapis.com --project="$PROJECT" >/dev/null 2>&1 || true
gcloud run services add-iam-policy-binding sluice --region="$REGION" \
  --member="serviceAccount:service-$NUM@gcp-sa-iap.iam.gserviceaccount.com" --role=roles/run.invoker >/dev/null
if [ -n "$ACCESS" ]; then
  gcloud beta iap web add-iam-policy-binding --member="$ACCESS" --role=roles/iap.httpsResourceAccessor \
    --region="$REGION" --resource-type=cloud-run --service=sluice >/dev/null
fi

say "Scheduler tick (schedules, queue, health checks) every minute"
gcloud scheduler jobs describe sluice-tick --location="$REGION" >/dev/null 2>&1 || \
  gcloud scheduler jobs create http sluice-tick --location="$REGION" --schedule="* * * * *" \
    --uri="$INGEST_URL/internal/tick" --http-method=POST \
    --oidc-service-account-email="$INV_SA" --oidc-token-audience="$INGEST_URL"

if [ ${#DB[@]} -gt 0 ]; then
  say "Bucket event triggers"
  GCS_AGENT=$(gcloud storage service-agent --project="$PROJECT")
  bind "$GCS_AGENT" roles/pubsub.publisher
  for b in "${DB[@]}"; do
    loc=$(gcloud storage buckets describe "gs://$b" --format='value(location)' | tr 'A-Z' 'a-z')
    name="sluice-gcs-$(echo "$b" | tr -c 'a-z0-9-' '-' | cut -c1-40)"
    gcloud eventarc triggers describe "$name" --location="$loc" >/dev/null 2>&1 || \
      gcloud eventarc triggers create "$name" --location="$loc" \
        --destination-run-service=sluice-ingest --destination-run-region="$REGION" \
        --destination-run-path=/internal/gcs-event \
        --event-filters="type=google.cloud.storage.object.v1.finalized" --event-filters="bucket=$b" \
        --service-account="$INV_SA"
  done
fi

say "Done"
echo "Open nf-sluice: $UI_URL"
if [ -z "$ACCESS" ]; then
  echo "Grant people access: gcloud beta iap web add-iam-policy-binding --member=group:YOU@ORG \\"
  echo "  --role=roles/iap.httpsResourceAccessor --region=$REGION --resource-type=cloud-run --service=sluice"
fi
