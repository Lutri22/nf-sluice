#!/usr/bin/env bash
# Deploy nf-sluice serverlessly: Cloud Run (UI behind IAP + ingest), Firestore,
# per-run Nextflow head jobs on Google Batch, Cloud Scheduler tick, Eventarc
# bucket triggers. Safe to re-run: existing resources are kept.
#
#   PROJECT=my-proj REGION=europe-west1 BUCKET=my-proj-nextflow \
#   DATA_BUCKETS=sequencer-output,reference-data ACCESS=group:bioinfo@example.org \
#   ./deploy/gcp/deploy.sh
#
# In a project that already has other workloads, everything it creates is named after
# NAME (default "sluice"), it uses its own Firestore database and a PREFIX folder in
# BUCKET, and it leaves existing buckets' settings alone. For a fully manual setup, see
# docs/deploy-gcp-corporate.md.
set -euo pipefail

: "${PROJECT:?set PROJECT}"
: "${BUCKET:?set BUCKET (work dir, logs, samplesheets; created if missing)}"
REGION="${REGION:-europe-west1}"
NAME="${NAME:-sluice}"                  # prefix for every service, account and job this script creates
IMAGE_TAG="${IMAGE_TAG:-}"              # e.g. 0.1.0: use the published release images instead of building
GHCR_OWNER="${GHCR_OWNER:-lutri22}"     # where the published images live (ghcr.io/OWNER/nf-sluice)
FIRESTORE_DB="${FIRESTORE_DB:-$NAME}"   # nf-sluice gets its own Firestore database, separate from yours
PREFIX="${PREFIX:-$NAME}"               # folder inside BUCKET for nf-sluice's files
HEAD_SA="${HEAD_SA:-}"                  # reuse an existing service account for head and task jobs
GIT_SERVER="${GIT_SERVER:-}"            # private Git server, e.g. https://gitlab.example.org (default GitHub)
GIT_PLATFORM="${GIT_PLATFORM:-}"; GIT_USER="${GIT_USER:-}"
GIT_CREDENTIALS="${GIT_CREDENTIALS:-}"  # several tokens: JSON list, see docs/deploy-gcp-corporate.md
BATCH_NETWORK="${BATCH_NETWORK:-}"; BATCH_SUBNETWORK="${BATCH_SUBNETWORK:-}"
BATCH_PRIVATE_IP="${BATCH_PRIVATE_IP:-false}"   # true: no public IPs on Batch VMs (needs Cloud NAT)
DATA_BUCKETS="${DATA_BUCKETS:-}"        # comma-separated buckets people may browse / watch
RESULTS_BUCKETS="${RESULTS_BUCKETS:-}"  # comma-separated buckets pipelines write results to
ACCESS="${ACCESS:-}"                    # e.g. group:bioinfo@example.org or user:me@example.org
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
REG="$REGION-docker.pkg.dev/$PROJECT/$NAME"
APP_SA="$NAME-app@$PROJECT.iam.gserviceaccount.com"
CREATE_HEAD_SA=0
if [ -z "$HEAD_SA" ]; then HEAD_SA="$NAME-head@$PROJECT.iam.gserviceaccount.com"; CREATE_HEAD_SA=1; fi
INV_SA="$NAME-invoker@$PROJECT.iam.gserviceaccount.com"
UI_SERVICE="$NAME"; INGEST_SERVICE="$NAME-ingest"
INGEST_URL="https://$INGEST_SERVICE-$NUM.$REGION.run.app"
UI_URL="https://$UI_SERVICE-$NUM.$REGION.run.app"

say "Enabling APIs"
gcloud services enable run.googleapis.com batch.googleapis.com compute.googleapis.com \
  firestore.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  cloudscheduler.googleapis.com eventarc.googleapis.com iap.googleapis.com logging.googleapis.com \
  secretmanager.googleapis.com pubsub.googleapis.com storage.googleapis.com

say "Firestore, bucket, image registry"
gcloud firestore databases describe --database="$FIRESTORE_DB" >/dev/null 2>&1 || \
  gcloud firestore databases create --database="$FIRESTORE_DB" --location="$REGION" --type=firestore-native
if gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1; then
  echo "Using existing bucket gs://$BUCKET (its settings and lifecycle rules are left unchanged)"
else
  gcloud storage buckets create "gs://$BUCKET" --location="$REGION" --uniform-bucket-level-access
  # only on a bucket created here: this replaces the bucket's whole lifecycle configuration
  cat > "/tmp/$NAME-lifecycle.json" <<JSON
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 30, "matchesPrefix": ["$PREFIX/work/"]}}]}
JSON
  gcloud storage buckets update "gs://$BUCKET" --lifecycle-file="/tmp/$NAME-lifecycle.json"  # work files expire after 30 days
fi
if [ -n "$IMAGE_TAG" ]; then
  # Published release images: Cloud Run can't pull from ghcr.io directly, so mirror it through
  # an Artifact Registry remote repository (the images are fetched on first use, then cached).
  say "Using published images $IMAGE_TAG (through an Artifact Registry mirror of ghcr.io)"
  gcloud artifacts repositories describe "$NAME-ghcr" --location="$REGION" >/dev/null 2>&1 || \
    gcloud artifacts repositories create "$NAME-ghcr" --repository-format=docker --location="$REGION" \
      --mode=remote-repository --remote-docker-repo=https://ghcr.io --description="Mirror of ghcr.io for nf-sluice"
  APP_IMAGE="$REGION-docker.pkg.dev/$PROJECT/$NAME-ghcr/$GHCR_OWNER/nf-sluice:$IMAGE_TAG"
  HEAD_IMAGE="$REGION-docker.pkg.dev/$PROJECT/$NAME-ghcr/$GHCR_OWNER/nf-sluice-head:$IMAGE_TAG"
else
  gcloud artifacts repositories describe "$NAME" --location="$REGION" >/dev/null 2>&1 || \
    gcloud artifacts repositories create "$NAME" --repository-format=docker --location="$REGION"
  say "Building images"
  gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
    --substitutions="_REGION=$REGION,_REPO=$NAME,_NXF_VER=$NXF_VER" .
  APP_IMAGE="$REG/app:latest"; HEAD_IMAGE="$REG/head:latest"
fi

say "Service accounts and permissions"
ACCOUNTS=("$NAME-app" "$NAME-invoker")
if [ "$CREATE_HEAD_SA" = 1 ]; then ACCOUNTS+=("$NAME-head"); fi
for sa in "${ACCOUNTS[@]}"; do
  gcloud iam service-accounts describe "$sa@$PROJECT.iam.gserviceaccount.com" >/dev/null 2>&1 || \
    gcloud iam service-accounts create "$sa" --display-name="nf-sluice ${sa#"$NAME"-}"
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
ROOTS="gs://$BUCKET/$PREFIX/"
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
SECRETS=""   # Cloud Run --set-secrets entries
# Git tokens: the app reads them from Secret Manager to list releases and read schemas, and each
# head job gets only its own repository's token. Both service accounts may read each secret.
GIT_SECRETS="$SCM_SECRET"
if [ -n "$GIT_CREDENTIALS" ]; then
  GIT_SECRETS="$GIT_SECRETS $(printf '%s' "$GIT_CREDENTIALS" | python3 -c \
    'import json,sys; print(" ".join(e["secret"] for e in json.load(sys.stdin) if e.get("secret")))')"
fi
for secret in $GIT_SECRETS; do
  for sa in "$HEAD_SA" "$APP_SA"; do
    gcloud secrets add-iam-policy-binding "$secret" --member="serviceAccount:$sa" --role=roles/secretmanager.secretAccessor >/dev/null
  done
done

W="gs://$BUCKET/$PREFIX"
ENV="SLUICE_MODE=cloud,SLUICE_GCP_PROJECT=$PROJECT,SLUICE_GCP_REGION=$REGION,SLUICE_FIRESTORE_DB=$FIRESTORE_DB"
ENV="$ENV,SLUICE_WORK_DIR=$W/work,SLUICE_CACHE_URI=$W/cache,SLUICE_RUNS_URI=$W/runs"
ENV="$ENV,SLUICE_STAGING_URI=$W,SLUICE_INGEST_URL=$INGEST_URL,SLUICE_HEAD_IMAGE=$HEAD_IMAGE"
ENV="$ENV,SLUICE_PUBLIC_URL=$UI_URL,SLUICE_HEAD_SERVICE_ACCOUNT=$HEAD_SA,SLUICE_BATCH_SERVICE_ACCOUNT=$HEAD_SA,SLUICE_NXF_VER=$NXF_VER"
if [ -n "$SCM_SECRET" ]; then ENV="$ENV,SLUICE_SCM_SECRET=$SCM_SECRET"; fi
if [ -n "$GIT_SERVER" ]; then ENV="$ENV,SLUICE_GIT_SERVER=$GIT_SERVER"; fi
if [ -n "$GIT_PLATFORM" ]; then ENV="$ENV,SLUICE_GIT_PLATFORM=$GIT_PLATFORM"; fi
if [ -n "$GIT_USER" ]; then ENV="$ENV,SLUICE_GIT_USER=$GIT_USER"; fi
GIT_CREDENTIALS_ARG=""
if [ -n "$GIT_CREDENTIALS" ]; then GIT_CREDENTIALS_ARG=";SLUICE_GIT_CREDENTIALS=$GIT_CREDENTIALS"; fi
if [ -n "$BATCH_NETWORK" ]; then ENV="$ENV,SLUICE_BATCH_NETWORK=$BATCH_NETWORK"; fi
if [ -n "$BATCH_SUBNETWORK" ]; then ENV="$ENV,SLUICE_BATCH_SUBNETWORK=$BATCH_SUBNETWORK"; fi
if [ "$BATCH_PRIVATE_IP" = true ]; then ENV="$ENV,SLUICE_BATCH_PRIVATE_IP=true"; fi
if [ -n "$BILLING_TABLE" ]; then ENV="$ENV,SLUICE_BILLING_TABLE=$BILLING_TABLE"; fi
if [ -n "$SMTP_HOST" ]; then ENV="$ENV,SLUICE_SMTP_HOST=$SMTP_HOST,SLUICE_SMTP_USER=$SMTP_USER,SLUICE_SMTP_FROM=$SMTP_FROM"; fi
if [ -n "$SMTP_PASSWORD_SECRET" ]; then
  gcloud secrets add-iam-policy-binding "$SMTP_PASSWORD_SECRET" --member="serviceAccount:$APP_SA" --role=roles/secretmanager.secretAccessor >/dev/null
  SECRETS="${SECRETS:+$SECRETS,}SLUICE_SMTP_PASSWORD=$SMTP_PASSWORD_SECRET:latest"
fi
SECRET_ARGS=()
if [ -n "$SECRETS" ]; then SECRET_ARGS=(--set-secrets="$SECRETS"); fi
# values containing commas need gcloud's alternate delimiter syntax
ENV_ARG="^;^${ENV//,/;};SLUICE_STORAGE_ROOTS=$ROOTS;SLUICE_ADMINS=$ADMINS$GIT_CREDENTIALS_ARG"

say "Deploying the ingest service (head jobs, scheduler, bucket events)"
gcloud run deploy "$INGEST_SERVICE" --image="$APP_IMAGE" --region="$REGION" --service-account="$APP_SA" \
  --no-allow-unauthenticated --set-env-vars="$ENV_ARG;SLUICE_SERVICE_ROLE=ingest" \
  --memory=1Gi --cpu=1 --max-instances=5 --timeout=300 "${SECRET_ARGS[@]}"
for sa in "$HEAD_SA" "$INV_SA"; do
  gcloud run services add-iam-policy-binding "$INGEST_SERVICE" --region="$REGION" \
    --member="serviceAccount:$sa" --role=roles/run.invoker >/dev/null
done

say "Deploying the UI behind Identity-Aware Proxy"
gcloud beta run deploy "$UI_SERVICE" --image="$APP_IMAGE" --region="$REGION" --service-account="$APP_SA" \
  --no-allow-unauthenticated --iap \
  --set-env-vars="$ENV_ARG;SLUICE_SERVICE_ROLE=ui;SLUICE_AUTH=iap;SLUICE_IAP_AUDIENCE=/projects/$NUM/locations/$REGION/services/$UI_SERVICE" \
  --memory=1Gi --cpu=1 --max-instances=4 --timeout=3600 "${SECRET_ARGS[@]}"
gcloud services identity create --service=iap.googleapis.com --project="$PROJECT" >/dev/null 2>&1 || true
gcloud run services add-iam-policy-binding "$UI_SERVICE" --region="$REGION" \
  --member="serviceAccount:service-$NUM@gcp-sa-iap.iam.gserviceaccount.com" --role=roles/run.invoker >/dev/null
if [ -n "$ACCESS" ]; then
  gcloud beta iap web add-iam-policy-binding --member="$ACCESS" --role=roles/iap.httpsResourceAccessor \
    --region="$REGION" --resource-type=cloud-run --service="$UI_SERVICE" >/dev/null
fi

say "Scheduler tick (schedules, queue, health checks) every minute"
gcloud scheduler jobs describe "$NAME-tick" --location="$REGION" >/dev/null 2>&1 || \
  gcloud scheduler jobs create http "$NAME-tick" --location="$REGION" --schedule="* * * * *" \
    --uri="$INGEST_URL/internal/tick" --http-method=POST \
    --oidc-service-account-email="$INV_SA" --oidc-token-audience="$INGEST_URL"

if [ ${#DB[@]} -gt 0 ]; then
  say "Bucket event triggers"
  GCS_AGENT=$(gcloud storage service-agent --project="$PROJECT")
  bind "$GCS_AGENT" roles/pubsub.publisher
  for b in "${DB[@]}"; do
    loc=$(gcloud storage buckets describe "gs://$b" --format='value(location)' | tr 'A-Z' 'a-z')
    name="$NAME-gcs-$(echo "$b" | tr -c 'a-z0-9-' '-' | cut -c1-40)"
    gcloud eventarc triggers describe "$name" --location="$loc" >/dev/null 2>&1 || \
      gcloud eventarc triggers create "$name" --location="$loc" \
        --destination-run-service="$INGEST_SERVICE" --destination-run-region="$REGION" \
        --destination-run-path=/internal/gcs-event \
        --event-filters="type=google.cloud.storage.object.v1.finalized" --event-filters="bucket=$b" \
        --service-account="$INV_SA"
  done
fi

say "Done"
echo "Open nf-sluice: $UI_URL"
if [ -z "$ACCESS" ]; then
  echo "Grant people access: gcloud beta iap web add-iam-policy-binding --member=group:YOU@ORG \\"
  echo "  --role=roles/iap.httpsResourceAccessor --region=$REGION --resource-type=cloud-run --service=$UI_SERVICE"
fi
