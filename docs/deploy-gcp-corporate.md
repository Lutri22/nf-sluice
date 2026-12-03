# Setting up nf-sluice in an existing Google Cloud project

This guide is for platform and cloud engineers who already run a Google Cloud project, with its own VPC, buckets, Secret Manager and Cloud Run services, and want to add nf-sluice by hand instead of running [`deploy/gcp/deploy.sh`](../deploy/gcp/deploy.sh). Every step is a `gcloud` command you can review, adapt to your naming rules, or turn into your own infrastructure code.

Pipelines can live in **GitLab** (gitlab.com or self-hosted), GitHub, Bitbucket, Gitea or Azure Repos. Public nf-core pipelines keep working alongside them.

> [!NOTE]
> These steps mirror `deploy.sh`, which is still **beta**. If a step doesn't match what you see in your project, please [open an issue](https://github.com/Lutri22/nf-sluice/issues).

## What you'll create

| Piece | What it's for | Notes |
|---|---|---|
| Firestore database `nf-sluice` | Runs, pipelines, schedules, users, audit log | A **separate named database**, so nf-sluice never touches your `(default)` database |
| A folder in an existing bucket | Nextflow work dir, cache, logs, reports, samplesheets | Your bucket's other settings are left alone |
| Secret `nf-sluice-git-token` | Token for your private Git server | Read by the app and the head jobs |
| 3 service accounts | `nf-sluice-app`, `nf-sluice-head`, `nf-sluice-invoker` | You can reuse an existing Nextflow account as the head account |
| Artifact Registry images | `app` (Cloud Run) and `head` (Nextflow on Batch) | Built from this repository |
| Cloud Run `nf-sluice` | The web UI and API, behind Identity-Aware Proxy | Scales to zero |
| Cloud Run `nf-sluice-ingest` | Receives head-job callbacks, the scheduler tick and bucket events | Private; never exposed to users |
| Cloud Scheduler `nf-sluice-tick` | Runs schedules and the queue every minute | |
| Eventarc triggers (optional) | Start runs when data lands in a bucket | One per watched bucket |

Each run then starts one small **head job** on Google Batch, a standard VM that runs `nextflow run`, and Nextflow starts the task VMs.

## 0. Decide and set variables

Pick the names that fit your conventions. The commands below use these variables:

```bash
export PROJECT=acme-genomics-prod
export REGION=europe-west2
export NUM=$(gcloud projects describe $PROJECT --format='value(projectNumber)')
export NAME=nf-sluice                                  # prefix for everything below
export BUCKET=acme-genomics-nextflow                   # existing bucket for nf-sluice's files
export W=gs://$BUCKET/$NAME                            # nf-sluice's folder in it
export DATA_BUCKETS="acme-sequencer-output acme-reference"
export RESULTS_BUCKETS="acme-pipeline-results"
export GIT_SERVER=https://gitlab.acme.com              # your Git server
export NETWORK=projects/$PROJECT/global/networks/hpc-vpc
export SUBNET=projects/$PROJECT/regions/$REGION/subnetworks/hpc-batch
export AR=$REGION-docker.pkg.dev/$PROJECT/$NAME        # Artifact Registry repository
export UI_URL=https://$NAME-$NUM.$REGION.run.app
export INGEST_URL=https://$NAME-ingest-$NUM.$REGION.run.app
gcloud config set project $PROJECT
```

Cloud Run gives new services a predictable URL of the form `https://SERVICE-PROJECT_NUMBER.REGION.run.app`. nf-sluice needs the ingest URL before that service exists. After step 9, check it with `gcloud run services describe $NAME-ingest --region=$REGION --format='value(status.url)'`.

## 1. Enable the APIs

```bash
gcloud services enable run.googleapis.com batch.googleapis.com compute.googleapis.com \
  firestore.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  cloudscheduler.googleapis.com eventarc.googleapis.com iap.googleapis.com \
  logging.googleapis.com secretmanager.googleapis.com pubsub.googleapis.com storage.googleapis.com
```

APIs that are already on are left as they are.

## 2. Firestore: a database of its own

```bash
gcloud firestore databases create --database=$NAME --location=$REGION --type=firestore-native
```

nf-sluice's collections have generic names (`runs`, `pipelines`, `users`, …). A named database keeps them apart from anything else in the project, and it works even if your `(default)` database is in Datastore mode.

## 3. Storage

nf-sluice only writes under `$W`:

| Path | Contents |
|---|---|
| `$W/work` | Nextflow work directory (large; safe to expire) |
| `$W/cache` | Nextflow's resume cache |
| `$W/runs` | Logs, reports and parameters for each run |
| `$W/samplesheets` | Samplesheets built in the UI |

**Expire old work files** (recommended). Add a rule for `$NAME/work/` to the bucket's lifecycle policy, in the console under *Bucket → Lifecycle → Add a rule* (delete objects with prefix `nf-sluice/work/` that are older than 30 days). Don't run `gcloud storage buckets update --lifecycle-file` with just this rule, because that **replaces** the bucket's whole lifecycle policy.

**Data and results buckets** stay as they are. nf-sluice reads data buckets and writes only to results buckets, through the IAM grants in step 5.

## 4. Git access token in Secret Manager

nf-sluice needs one read-only token for your Git server:
- **The app** uses it to list a pipeline's tags and branches and to read its `nextflow_schema.json`.
- **The head jobs** use it for `nextflow pull` and `nextflow run`.

**GitLab:** create a **group access token**, or a **project access token** for a single pipeline, with:
- role **Reporter**
- scopes **`read_repository`** and **`read_api`** (Nextflow uses GitLab's API as well as Git)
- an expiry date that matches your rotation policy

If group tokens aren't available on your GitLab plan, use a personal access token of a dedicated service user with the same scopes. Deploy tokens are not enough, because they don't give API access.

**Other platforms:**
- *GitHub*: a fine-grained token with **Contents: Read-only**.
- *Bitbucket Cloud*: a repository or workspace access token with read access.
- *Gitea and Azure Repos*: a read-only token, plus `SLUICE_GIT_USER` (step 8).

Store it, keeping it in your region if you have data-residency rules:

```bash
printf '%s' "$GITLAB_TOKEN" | gcloud secrets create $NAME-git-token \
  --replication-policy=user-managed --locations=$REGION --data-file=-
```

## 5. Service accounts and permissions

```bash
for sa in app head invoker; do
  gcloud iam service-accounts create $NAME-$sa --display-name="nf-sluice $sa"
done
APP=$NAME-app@$PROJECT.iam.gserviceaccount.com
HEAD=$NAME-head@$PROJECT.iam.gserviceaccount.com     # or your existing Nextflow service account
INV=$NAME-invoker@$PROJECT.iam.gserviceaccount.com
role() { gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$1 --role=$2 --condition=None >/dev/null; }
```

**The app** (both Cloud Run services) stores state, submits head jobs and reads buckets:
```bash
role $APP roles/datastore.user
role $APP roles/batch.jobsEditor
gcloud iam service-accounts add-iam-policy-binding $HEAD --member=serviceAccount:$APP --role=roles/iam.serviceAccountUser
gcloud secrets add-iam-policy-binding $NAME-git-token --member=serviceAccount:$APP --role=roles/secretmanager.secretAccessor
```

**The head jobs** run Nextflow, start task jobs and log:
```bash
role $HEAD roles/batch.jobsEditor
role $HEAD roles/batch.agentReporter
role $HEAD roles/logging.logWriter
role $HEAD roles/artifactregistry.reader
gcloud iam service-accounts add-iam-policy-binding $HEAD --member=serviceAccount:$HEAD --role=roles/iam.serviceAccountUser
gcloud secrets add-iam-policy-binding $NAME-git-token --member=serviceAccount:$HEAD --role=roles/secretmanager.secretAccessor
```

**Buckets.** On the nf-sluice bucket, both accounts need object admin. If the bucket holds other teams' data, limit the grant to the folder with an IAM condition:
```bash
for sa in $APP $HEAD; do
  gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$sa \
    --role=roles/storage.objectAdmin \
    --condition="title=nf-sluice-folder,expression=resource.name.startsWith('projects/_/buckets/$BUCKET/objects/$NAME/')"
done
```
Prefix conditions don't cover listing the bucket, so also give both accounts `roles/storage.legacyBucketReader` on it (it allows listing, not reading objects). Then grant the data and results buckets:
```bash
for b in $DATA_BUCKETS; do for sa in $APP $HEAD; do
  gcloud storage buckets add-iam-policy-binding gs://$b --member=serviceAccount:$sa --role=roles/storage.objectViewer
done; done
for b in $RESULTS_BUCKETS; do
  gcloud storage buckets add-iam-policy-binding gs://$b --member=serviceAccount:$HEAD --role=roles/storage.objectAdmin
  gcloud storage buckets add-iam-policy-binding gs://$b --member=serviceAccount:$APP --role=roles/storage.objectViewer
done
```

**The invoker** is the identity Cloud Scheduler and Eventarc use. It gets `run.invoker` on the ingest service in step 9, and:
```bash
role $INV roles/eventarc.eventReceiver
```

No service-account keys are needed anywhere.

## 6. Network

Batch VMs (the head job and the tasks) and the Cloud Run services need to reach these:

| From | To | Why |
|---|---|---|
| Batch VMs | Google APIs (Batch, Storage, Logging, Secret Manager, Artifact Registry) | Running the pipeline |
| Batch VMs | `$INGEST_URL` (`*.run.app`) | Reporting progress |
| Batch VMs | Your Git server | `nextflow pull` |
| Batch VMs | Container registries (quay.io, Docker Hub, …) | Task containers |
| Cloud Run services | Your Git server | Reading pipeline schemas |

**Batch VMs without public IPs** (common under organization policy):
1. Turn on **Private Google Access** on the Batch subnet.
2. Add **Cloud NAT** to the subnet's region for anything outside Google: public registries and gitlab.com. If your proxy or DNS setup routes Google traffic privately, make sure `*.run.app` is included, or let it go through Cloud NAT.
3. Set `SLUICE_BATCH_PRIVATE_IP=true` with `SLUICE_BATCH_NETWORK` and `SLUICE_BATCH_SUBNETWORK` (step 8). nf-sluice then asks Batch for VMs without external IPs, for both the head job and the tasks.

**A Git server inside your network** (e.g. GitLab on a private IP): give both Cloud Run services **Direct VPC egress** to a subnet that can reach it (`--network`, `--subnet` and `--vpc-egress=private-ranges-only` in step 9). The Batch VMs already reach it through the VPC.

**No access to public registries:** mirror them with Artifact Registry **remote repositories**, and point Nextflow at the mirror with `SLUICE_EXTRA_CONFIG`, for example `docker.registry = '$REGION-docker.pkg.dev/$PROJECT/quay-mirror'`.

## 7. Build and publish the images

With Cloud Build:
```bash
gcloud artifacts repositories create $NAME --repository-format=docker --location=$REGION
gcloud builds submit --config deploy/gcp/cloudbuild.yaml \
  --substitutions=_REGION=$REGION,_REPO=$NAME,_NXF_VER=25.10.0 .
```

Or build them in your own CI and push them to your registry:
```bash
docker build -t $AR/app:0.1.0 -f Dockerfile .
docker build -t $AR/head:0.1.0 -f Dockerfile.head --build-arg NXF_VER=25.10.0 .
docker push $AR/app:0.1.0 && docker push $AR/head:0.1.0
```

Pin a version tag rather than `latest` in production, so a rebuild never changes running services unexpectedly.

## 8. Configuration

Put the shared settings in a file, `nf-sluice.env.yaml`. YAML avoids gcloud's comma rules for values like `SLUICE_STORAGE_ROOTS`.

```yaml
SLUICE_MODE: "cloud"
SLUICE_GCP_PROJECT: "acme-genomics-prod"
SLUICE_GCP_REGION: "europe-west2"
SLUICE_FIRESTORE_DB: "nf-sluice"
SLUICE_WORK_DIR: "gs://acme-genomics-nextflow/nf-sluice/work"
SLUICE_CACHE_URI: "gs://acme-genomics-nextflow/nf-sluice/cache"
SLUICE_RUNS_URI: "gs://acme-genomics-nextflow/nf-sluice/runs"
SLUICE_STAGING_URI: "gs://acme-genomics-nextflow/nf-sluice"
SLUICE_STORAGE_ROOTS: "gs://acme-genomics-nextflow/nf-sluice/,gs://acme-sequencer-output/,gs://acme-reference/,gs://acme-pipeline-results/"
SLUICE_INGEST_URL: "https://nf-sluice-ingest-123456789012.europe-west2.run.app"
SLUICE_PUBLIC_URL: "https://nf-sluice-123456789012.europe-west2.run.app"
SLUICE_HEAD_IMAGE: "europe-west2-docker.pkg.dev/acme-genomics-prod/nf-sluice/head:0.1.0"
SLUICE_HEAD_SERVICE_ACCOUNT: "nf-sluice-head@acme-genomics-prod.iam.gserviceaccount.com"
SLUICE_BATCH_SERVICE_ACCOUNT: "nf-sluice-head@acme-genomics-prod.iam.gserviceaccount.com"
SLUICE_NXF_VER: "25.10.0"
# private Git server
SLUICE_GIT_SERVER: "https://gitlab.acme.com"
SLUICE_GIT_PLATFORM: "gitlab"                # guessed from the name if it contains gitlab/github/bitbucket
SLUICE_SCM_SECRET: "nf-sluice-git-token"     # the head jobs read the token from here
# network
SLUICE_BATCH_NETWORK: "projects/acme-genomics-prod/global/networks/hpc-vpc"
SLUICE_BATCH_SUBNETWORK: "projects/acme-genomics-prod/regions/europe-west2/subnetworks/hpc-batch"
SLUICE_BATCH_PRIVATE_IP: "true"
# people
SLUICE_ADMINS: "alice@acme.com,bob@acme.com"
SLUICE_ALLOWED_DOMAINS: "acme.com"           # optional: refuse sign-ins from other domains
SLUICE_DEFAULT_ROLE: "viewer"
```

Copy it to `ingest.env.yaml` and add:
```yaml
SLUICE_SERVICE_ROLE: "ingest"
```

Copy it to `ui.env.yaml` and add:
```yaml
SLUICE_SERVICE_ROLE: "ui"
SLUICE_AUTH: "iap"
SLUICE_IAP_AUDIENCE: "/projects/123456789012/locations/europe-west2/services/nf-sluice"
```

The IAP audience must be exactly `/projects/PROJECT_NUMBER/locations/REGION/services/SERVICE_NAME`; the UI refuses to start without it. Everything else is optional; see the [configuration table](../README.md#configuration) and [`.env.example`](../.env.example).

## 9. Deploy the two Cloud Run services

**Ingest** (private; called only by head jobs, Cloud Scheduler and Eventarc):
```bash
gcloud run deploy $NAME-ingest --image=$AR/app:0.1.0 --region=$REGION \
  --service-account=$APP --no-allow-unauthenticated \
  --env-vars-file=ingest.env.yaml --set-secrets=SLUICE_SCM_TOKEN=$NAME-git-token:latest \
  --memory=1Gi --cpu=1 --max-instances=5 --timeout=300
  # internal Git server: add --network=$NETWORK --subnet=$SUBNET --vpc-egress=private-ranges-only
for sa in $HEAD $INV; do
  gcloud run services add-iam-policy-binding $NAME-ingest --region=$REGION \
    --member=serviceAccount:$sa --role=roles/run.invoker
done
```

**UI** (behind IAP):
```bash
gcloud beta run deploy $NAME --image=$AR/app:0.1.0 --region=$REGION \
  --service-account=$APP --no-allow-unauthenticated --iap \
  --env-vars-file=ui.env.yaml --set-secrets=SLUICE_SCM_TOKEN=$NAME-git-token:latest \
  --memory=1Gi --cpu=1 --max-instances=4 --timeout=3600
  # internal Git server: add --network=$NETWORK --subnet=$SUBNET --vpc-egress=private-ranges-only
gcloud services identity create --service=iap.googleapis.com
gcloud run services add-iam-policy-binding $NAME --region=$REGION \
  --member=serviceAccount:service-$NUM@gcp-sa-iap.iam.gserviceaccount.com --role=roles/run.invoker
```

`--timeout=3600` keeps the live run view's event stream open. Cloud Run reads secrets when an instance starts, so after you rotate the Git token, deploy a new revision (or redeploy) for it to take effect.

## 10. Who can sign in

IAP decides who reaches the app at all; nf-sluice's roles decide what they can do:

```bash
gcloud beta iap web add-iam-policy-binding --member=group:genomics@acme.com \
  --role=roles/iap.httpsResourceAccessor --region=$REGION --resource-type=cloud-run --service=$NAME
```

| nf-sluice role | Can |
|---|---|
| viewer | See runs, logs, reports and costs |
| operator | Also launch, resume and cancel runs; add and edit pipelines, presets, schedules and bucket triggers |
| admin | Also delete pipelines, change people's roles, and set up notifications |

New users get `SLUICE_DEFAULT_ROLE`. Addresses in `SLUICE_ADMINS` are always admins. Everyone else's role is set under **Settings → People**.

## 11. Scheduler tick

```bash
gcloud scheduler jobs create http $NAME-tick --location=$REGION --schedule="* * * * *" \
  --uri=$INGEST_URL/internal/tick --http-method=POST \
  --oidc-service-account-email=$INV --oidc-token-audience=$INGEST_URL
```

## 12. Bucket triggers (optional)

Do this for each bucket where new data should start runs automatically:
```bash
role $(gcloud storage service-agent --project=$PROJECT) roles/pubsub.publisher
b=acme-sequencer-output
gcloud eventarc triggers create $NAME-gcs-$b \
  --location=$(gcloud storage buckets describe gs://$b --format='value(location)' | tr A-Z a-z) \
  --destination-run-service=$NAME-ingest --destination-run-region=$REGION \
  --destination-run-path=/internal/gcs-event \
  --event-filters=type=google.cloud.storage.object.v1.finalized --event-filters=bucket=$b \
  --service-account=$INV
```

The triggers only deliver events. What happens with them (which folder, which pipeline, which marker file) is set in the app under **Automations**.

## 13. Check that it works

1. Open `$UI_URL` and sign in. You should see the runs page as an admin.
2. **Pipelines → Add pipeline** with a private repository URL, e.g. `https://gitlab.acme.com/genomics/rnaseq-internal`. Its releases should appear in the version picker, and its launch form should build from its schema.
3. Launch a small test run. Within a few minutes the head job should appear in **Batch** and the graph should start filling in.
4. Try `nf-core/demo` too, to confirm public GitHub pipelines still work.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The UI service doesn't start; the log says `SLUICE_IAP_AUDIENCE` | Missing from `ui.env.yaml` |
| *401 Invalid IAP token* | The audience doesn't match. Compare it with *IAP → service menu → Signed Header JWT Audience* in the console |
| *Set SLUICE_GIT_PLATFORM* in the log | Your Git server's name doesn't say which platform it is; set it explicitly |
| A private repository shows *Authentication failed* or *not found* when added | The app can't read it: check the token's scopes, the secret binding for `$APP`, `SLUICE_GIT_SERVER` (same scheme and host as the repo URL), and Direct VPC egress for an internal server |
| The run fails at *nextflow pull failed* | Same checks for `$HEAD`, plus whether the Batch subnet can reach the Git server |
| Runs stay in *starting* | The head VM can't reach `$INGEST_URL`: check Private Google Access or Cloud NAT, and `run.invoker` for `$HEAD` |
| Tasks fail pulling containers | No route to the registry: use Cloud NAT or an Artifact Registry remote repository |
| *Quota exceeded* in Batch | Raise the regional CPU quota, or lower `SLUICE_MAX_CONCURRENT_RUNS` |

## Upgrading

Build and push the new images with a new tag, update `SLUICE_HEAD_IMAGE` in both env files, and redeploy both services with the same commands. Runs that are already going keep their head image; new runs use the new one.
