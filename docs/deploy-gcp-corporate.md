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
| One secret per Git token | Read-only tokens for your private pipeline repositories | One per repository or per group; read by the app and only the runs that need it |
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
export PROJECT=example-genomics-prod
export REGION=europe-west2
export NUM=$(gcloud projects describe $PROJECT --format='value(projectNumber)')
export NAME=nf-sluice                                  # prefix for everything below
export BUCKET=example-genomics-nextflow                   # existing bucket for nf-sluice's files
export W=gs://$BUCKET/$NAME                            # nf-sluice's folder in it
export DATA_BUCKETS="example-sequencer-output example-reference"
export RESULTS_BUCKETS="example-pipeline-results"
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

## 4. Git access tokens in Secret Manager

Every private pipeline repository needs a read-only token:
- **The app** uses it to list the pipeline's tags and branches and to read its `nextflow_schema.json`.
- **The head job of each run** uses it for `nextflow pull` and `nextflow run`.

You can give **each repository its own token** (a GitLab *project access token*), share one per group (a *group access token*), or mix the two. Each token is stored as its own secret. Each pipeline automatically uses the credential whose URL prefix matches its repository most specifically (step 8).

**GitLab tokens** (project or group access tokens) need:
- role **Reporter**
- scopes **`read_repository`** and **`read_api`** (Nextflow uses GitLab's API as well as Git)
- an expiry date that matches your rotation policy

Deploy tokens are not enough, because they don't give API access. Without project or group tokens on your plan, use a personal access token of a dedicated service user.

**Other platforms:**
- *GitHub*: a fine-grained token with **Contents: Read-only**, limited to the repository.
- *Bitbucket Cloud*: a repository access token with read access.
- *Gitea and Azure Repos*: a read-only token, plus `user` in the credential (step 8).

Store each token as its own secret, keeping it in your region if you have data-residency rules:

```bash
printf '%s' "$RNASEQ_TOKEN" | gcloud secrets create $NAME-git-rnaseq \
  --replication-policy=user-managed --locations=$REGION --data-file=-
printf '%s' "$GENOMICS_GROUP_TOKEN" | gcloud secrets create $NAME-git-genomics \
  --replication-policy=user-managed --locations=$REGION --data-file=-
```

**How the tokens are protected:**
- They are read from Secret Manager when needed and kept in memory for at most 5 minutes. They are never written to Firestore, never shown in the UI or API, and never put into a Batch job definition.
- The app sends a token only to its own repository's URL, never to other repositories or hosts.
- Each run's head job receives only its own repository's token. The token is removed from the environment before Nextflow starts, and its Nextflow credentials file is deleted when the run ends.
- Logs, error messages and reports are scrubbed of the token before they are uploaded or shown.
- Repository URLs with a user name or token in them (`https://user:token@…`) are refused.

Rotating a token only needs a new secret version: the app picks it up within 5 minutes, and the next run uses it.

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
```

**The head jobs** run Nextflow, start task jobs and log:
```bash
role $HEAD roles/batch.jobsEditor
role $HEAD roles/batch.agentReporter
role $HEAD roles/logging.logWriter
role $HEAD roles/artifactregistry.reader
gcloud iam service-accounts add-iam-policy-binding $HEAD --member=serviceAccount:$HEAD --role=roles/iam.serviceAccountUser
```

**Git token secrets.** Grant each one to both accounts, and to nothing else:
```bash
for secret in $NAME-git-rnaseq $NAME-git-genomics; do for sa in $APP $HEAD; do
  gcloud secrets add-iam-policy-binding $secret --member=serviceAccount:$sa --role=roles/secretmanager.secretAccessor
done; done
```
Grant access on each secret, not at project level. Then the nf-sluice accounts can read their Git tokens and no other secrets in the project.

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
SLUICE_GCP_PROJECT: "example-genomics-prod"
SLUICE_GCP_REGION: "europe-west2"
SLUICE_FIRESTORE_DB: "nf-sluice"
SLUICE_WORK_DIR: "gs://example-genomics-nextflow/nf-sluice/work"
SLUICE_CACHE_URI: "gs://example-genomics-nextflow/nf-sluice/cache"
SLUICE_RUNS_URI: "gs://example-genomics-nextflow/nf-sluice/runs"
SLUICE_STAGING_URI: "gs://example-genomics-nextflow/nf-sluice"
SLUICE_STORAGE_ROOTS: "gs://example-genomics-nextflow/nf-sluice/,gs://example-sequencer-output/,gs://example-reference/,gs://example-pipeline-results/"
SLUICE_INGEST_URL: "https://nf-sluice-ingest-123456789012.europe-west2.run.app"
SLUICE_PUBLIC_URL: "https://nf-sluice-123456789012.europe-west2.run.app"
SLUICE_HEAD_IMAGE: "europe-west2-docker.pkg.dev/example-genomics-prod/nf-sluice/head:0.1.0"
SLUICE_HEAD_SERVICE_ACCOUNT: "nf-sluice-head@example-genomics-prod.iam.gserviceaccount.com"
SLUICE_BATCH_SERVICE_ACCOUNT: "nf-sluice-head@example-genomics-prod.iam.gserviceaccount.com"
SLUICE_NXF_VER: "25.10.0"
# private pipeline repositories: one entry per token (see below)
SLUICE_GIT_CREDENTIALS: >-
  [{"name": "rnaseq",   "prefix": "https://gitlab.example.com/genomics/rnaseq", "secret": "nf-sluice-git-rnaseq"},
   {"name": "genomics", "prefix": "https://gitlab.example.com/genomics/",       "secret": "nf-sluice-git-genomics"}]
# network
SLUICE_BATCH_NETWORK: "projects/example-genomics-prod/global/networks/hpc-vpc"
SLUICE_BATCH_SUBNETWORK: "projects/example-genomics-prod/regions/europe-west2/subnetworks/hpc-batch"
SLUICE_BATCH_PRIVATE_IP: "true"
# people
SLUICE_ADMINS: "alice@example.com,bob@example.com"
SLUICE_ALLOWED_DOMAINS: "example.com"           # optional: refuse sign-ins from other domains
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

The IAP audience must be exactly `/projects/PROJECT_NUMBER/locations/REGION/services/SERVICE_NAME`; the UI refuses to start without it.

**Git credentials.** `SLUICE_GIT_CREDENTIALS` is a JSON list with one entry per token:

| Field | Meaning |
|---|---|
| `prefix` | Repository, group or server URL the token is for, e.g. `https://gitlab.example.com/genomics/rnaseq` (required) |
| `secret` | Secret Manager secret holding the token (required in cloud mode) |
| `name` | Label shown in the Pipelines list and in errors (defaults to the prefix) |
| `platform` | `gitlab`, `github`, `bitbucket`, `bitbucketserver`, `gitea` or `azurerepos`; guessed when the host name contains gitlab, github or bitbucket |
| `user` | User name sent with the token; defaults suit GitLab, GitHub and Bitbucket |

A pipeline uses the entry whose `prefix` matches its repository URL most specifically, comparing whole path segments only. In the example, `genomics/rnaseq` uses its own project token, and every other repository under `genomics/` uses the group token. Repositories matching no prefix, such as public nf-core pipelines, are fetched without a token. The Pipelines page shows which credential each pipeline uses.

If the list gets long, keep it in a file and point to it with `SLUICE_GIT_CREDENTIALS_FILE` instead. Everything else is optional; see the [configuration table](../README.md#configuration) and [`.env.example`](../.env.example).

## 9. Deploy the two Cloud Run services

**Ingest** (private; called only by head jobs, Cloud Scheduler and Eventarc):
```bash
gcloud run deploy $NAME-ingest --image=$AR/app:0.1.0 --region=$REGION \
  --service-account=$APP --no-allow-unauthenticated \
  --env-vars-file=ingest.env.yaml \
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
  --env-vars-file=ui.env.yaml \
  --memory=1Gi --cpu=1 --max-instances=4 --timeout=3600
  # internal Git server: add --network=$NETWORK --subnet=$SUBNET --vpc-egress=private-ranges-only
gcloud services identity create --service=iap.googleapis.com
gcloud run services add-iam-policy-binding $NAME --region=$REGION \
  --member=serviceAccount:service-$NUM@gcp-sa-iap.iam.gserviceaccount.com --role=roles/run.invoker
```

`--timeout=3600` keeps the live run view's event stream open. No secrets are passed to the services as environment variables: they read Git tokens from Secret Manager when needed, so adding a new secret version is enough to rotate one.

## 10. Who can sign in

IAP decides who reaches the app at all; nf-sluice's roles decide what they can do:

```bash
gcloud beta iap web add-iam-policy-binding --member=group:genomics@example.com \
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
b=example-sequencer-output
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
2. **Pipelines → Add pipeline** with a private repository URL, e.g. `https://gitlab.example.com/genomics/rnaseq-internal`. Its releases should appear in the version picker, and its launch form should build from its schema.
3. Launch a small test run. Within a few minutes the head job should appear in **Batch** and the graph should start filling in.
4. Try `nf-core/demo` too, to confirm public GitHub pipelines still work.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| The UI service doesn't start; the log says `SLUICE_IAP_AUDIENCE` | Missing from `ui.env.yaml` |
| *401 Invalid IAP token* | The audience doesn't match. Compare it with *IAP → service menu → Signed Header JWT Audience* in the console |
| *Set SLUICE_GIT_PLATFORM* in the log | Your Git server's name doesn't say which platform it is; set `platform` on that credential |
| The Pipelines page shows no credential for a private pipeline | No `prefix` matches its URL. Check the scheme, host and path, and that the pipeline was added with its plain URL |
| A private repository shows *Authentication failed* or *not found* when added | The app can't read it: check the token's scopes, the secret binding for `$APP`, and Direct VPC egress for an internal server |
| *Could not read projects/…/secrets/…: HTTP 403* | The service account lacks *Secret Manager Secret Accessor* on that secret |
| The run fails at *nextflow pull failed* | Same checks for `$HEAD`, plus whether the Batch subnet can reach the Git server |
| Runs stay in *starting* | The head VM can't reach `$INGEST_URL`: check Private Google Access or Cloud NAT, and `run.invoker` for `$HEAD` |
| Tasks fail pulling containers | No route to the registry: use Cloud NAT or an Artifact Registry remote repository |
| *Quota exceeded* in Batch | Raise the regional CPU quota, or lower `SLUICE_MAX_CONCURRENT_RUNS` |

## Upgrading

Build and push the new images with a new tag, update `SLUICE_HEAD_IMAGE` in both env files, and redeploy both services with the same commands. Runs that are already going keep their head image; new runs use the new one.
