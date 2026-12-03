# nf-sluice

A web console to **pick, configure, launch, schedule and watch Nextflow pipelines**. It runs on a laptop, on a VM, or serverless on Google Cloud (Cloud Run + Google Batch), so nothing has to stay up between runs.

* **Launch forms built from each pipeline's `nextflow_schema.json`.** They include release/branch pickers, profiles, advanced-parameter sections and a schema reload button.
* **Pre-run check** against the pipeline's own JSON schemas, before anything is billed:
  * parameters, using full JSON Schema validation with schema defaults filled in;
  * input paths marked `exists`;
  * every samplesheet row against `schema_input.json` (patterns, allowed values, required and unique columns, and whether the FASTQs exist).

  Each problem links to the field to fix. Scheduled and triggered runs get the same check; a failing one is stopped and reported instead of launched.
* **Bucket browser and samplesheet builder.** Pick a GCS folder of FASTQs and get a samplesheet in the pipeline's own column layout, with schema defaults (e.g. `strandedness=auto`), checked as you edit.
* **Parameter presets** per pipeline (e.g. "Human, stranded") that you apply from the launch form.
* **Live run view:** a pipeline graph coloured by task state, a timeline, a task table, logs and Nextflow's reports. Resume, run again, or edit and launch from any run.
* **Failure details:** the failing task and the end of its `.command.err` appear on the run page, with hints for common exit codes like 137 (out of memory). A task panel shows its script, output, log, resource use and Batch job.
* **Notifications** to Slack, Google Chat or email when runs fail (or finish), including the failing task's error. Set up in Settings.
* **Resource right-sizing:** compares requested vs used CPU and memory per process, across a run or a pipeline's last runs. It flags tasks close to running out of memory, estimates savings, and saves the suggested `withName` config to the pipeline in one click.
* **Cost** per run and per process, estimated live. Every Batch resource is labelled `sluice-run=<id>`, so the billing export gives the actual cost.
* **Automations:** cron schedules, and bucket triggers that start a run per new folder once a marker file appears.
* **An app, not a dashboard:** runs list with detail view, a focused launch flow, a ⌘K command palette, keyboard shortcuts (N, J/K, G then R/P/A/S) and a phone layout with a bottom tab bar.
* **Teams:** Google sign-in through Identity-Aware Proxy, viewer/operator/admin roles and an audit log.
* **REST API** for everything the UI does (`/docs`).

## How it fits together

```
                    ┌──────────── Cloud Run ─────────────┐
 browser ──IAP──▶   │  sluice (UI + /api)                │──┐
                    └────────────────────────────────────┘  │ Firestore (runs, tasks,
                    ┌────────────────────────────────────┐  │  schedules, triggers)
 Cloud Scheduler ─▶ │  sluice-ingest (/internal/*)       │──┘
 Eventarc (GCS)  ─▶ │  tick · bucket events · head calls │
                    └───────────────▲────────────────────┘
                                    │ weblog events, logs, exit code (ID token)
            ┌───────── Google Batch ┴───────────────────────────────────┐
            │ head job: headjob.py → nextflow run …  ──▶  task jobs     │
            │ (one small STANDARD VM per run; exits when the run ends)  │
            └───────────────────────────────────────────────────────────┘
```

* `nf_sluice/headjob.py` runs in both modes. It fetches its launch bundle, runs `nextflow run` with `-with-weblog` pointed at a local forwarder that batches events and adds a Google ID token, syncs logs, watches for cancel requests and uploads reports.
* **Local / VM mode:** the head job is a detached subprocess (it survives app restarts), state lives in SQLite, and a background loop runs schedules and triggers.
* **Cloud mode:** the head job is a Google Batch job, state lives in Firestore, Cloud Scheduler calls `/internal/tick` every minute, and Eventarc posts bucket events.

## Try it in two minutes (no Java, no GCP)

```bash
pip install -r requirements.txt
./nf-sluice.sh demo          # simulated Nextflow, demo pipeline, demo FASTQs
```

Open http://127.0.0.1:8080. Under **Pipelines**, choose **Add pipeline** with the repo path the script prints, then **Build samplesheet** from the demo folder and launch. Set the hidden `--fail_at STAR_ALIGN` parameter to see a failure, then **Resume**.

## Run it on your existing Nextflow VM

This uses the VM's `nextflow`, its service account and your current Google Batch config:

```bash
sudo ./deploy/vm/install.sh
sudoedit /etc/nf-sluice.env          # project, region, work dir, buckets
sudo systemctl restart nf-sluice
gcloud compute ssh YOUR_VM -- -L 8080:localhost:8080   # then open http://localhost:8080
```

Keep in mind that auto-shutdown stops running head processes. Use cloud mode if you want the VM gone entirely.

## Deploy serverless on Google Cloud

```bash
PROJECT=my-proj REGION=europe-west1 BUCKET=my-proj-nextflow \
DATA_BUCKETS=sequencer-output,reference-data RESULTS_BUCKETS=my-results \
ACCESS=group:bioinfo@lab.org ADMINS=me@lab.org \
./deploy/gcp/deploy.sh
```

The script enables the APIs, creates Firestore, the bucket (work files expire after 30 days), the image registry and three service accounts with least-privilege roles. It then builds the images, deploys both Cloud Run services (the UI with `--iap`), creates the Cloud Scheduler tick and creates an Eventarc trigger for each data bucket. It is safe to re-run.

**Private pipeline repositories:** put a GitHub token in Secret Manager and pass `SCM_SECRET=name`.
**Actual cost:** turn on the detailed billing export to BigQuery and pass `BILLING_TABLE=project.dataset.table`.
**Email notifications:** pass `SMTP_HOST`, `SMTP_USER`, `SMTP_FROM` and `SMTP_PASSWORD_SECRET` (a Secret Manager secret). Slack and Google Chat webhooks are set in the app under Settings → Notifications.

## Configuration

All settings are `SLUICE_*` environment variables (see `.env.example`). The main ones:

| Variable | Meaning |
|---|---|
| `SLUICE_MODE` | `local` (default) or `cloud` |
| `SLUICE_EXECUTOR` | Executor for tasks; default `google-batch` |
| `SLUICE_GCP_PROJECT`, `SLUICE_GCP_REGION` | Where Batch jobs run |
| `SLUICE_WORK_DIR` | Nextflow work dir, e.g. `gs://bucket/work` |
| `SLUICE_STORAGE_ROOTS` | Buckets/folders users may browse and watch |
| `SLUICE_STAGING_URI` | Where built samplesheets are written |
| `SLUICE_SPOT` | Run tasks on spot VMs (head jobs are always standard VMs) |
| `SLUICE_EXTRA_CONFIG` | Nextflow config appended to every run |
| `SLUICE_AUTH` | `none` (local, bind to 127.0.0.1) or `iap` |
| `SLUICE_ADMINS`, `SLUICE_DEFAULT_ROLE` | Bootstrap admins; role for new users |
| `SLUICE_PRICE_*`, `SLUICE_SPOT_FACTOR` | Inputs for the cost estimate. Set them to your region's prices. |

Each pipeline can also have a default revision, a default profile and extra config. Each run can add its own config and labels. Text parameters can contain `{date}`, `{datetime}`, `{run_name}`, `{run_id}` and `{pipeline}`, which is handy for scheduled `--outdir gs://results/{date}/`.

## Development

```bash
pip install -r requirements-dev.txt
./nf-sluice.sh test          # unit tests + end-to-end runs through a real server and head job
```

`devtools/fake_nextflow.py` simulates Nextflow's CLI and weblog events. `devtools/fastapi_shim` exists only so the tests run where FastAPI can't be installed. Production always uses real FastAPI.

## Known limits and next steps

* The cost is an estimate: requested CPUs and memory × VM time × your prices, plus start-up overhead. The billing export gives the real number, usually some hours later.
* Bucket triggers in local mode poll every minute. Cloud mode uses Eventarc.
* Head jobs use `e2-standard-2` with a 3 GB JVM heap. Raise them with `SLUICE_HEAD_MACHINE_TYPE` and `SLUICE_HEAD_NXF_OPTS` for very large pipelines.
* Right-sizing assumes Google Batch picks a machine close to the requested CPUs and memory, so the savings are estimates too.
* Ideas for next steps: comparing two runs side by side, a results browser for the output folder, budget limits, and automatic retry on standard VMs after spot preemption.

## Security

With `SLUICE_AUTH=none` (the local default) anyone who can reach the port can launch runs, which start paid cloud resources. Keep it bound to `127.0.0.1` and reach it through an SSH tunnel; use `SLUICE_AUTH=iap` for anything shared.

## License and trademarks

nf-sluice is released under the [MIT License](LICENSE). It is provided as is: cost figures are estimates, and you are responsible for the cloud resources it starts.

nf-sluice is an independent project. It is not affiliated with or endorsed by Seqera, the Nextflow project, nf-core or Google. Nextflow, nf-core and Google Cloud are trademarks or names of their respective owners, used here only to describe compatibility. nf-sluice runs pipelines you choose, such as nf-core pipelines, which keep their own licences.
