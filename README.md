<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.png">
    <img src="docs/brand/logo-light.png" alt="nf-sluice" width="360">
  </picture>
</h1>

<p align="center">
  <b>Launch, schedule and watch Nextflow pipelines from your browser.</b><br>
  Runs on a laptop, on a VM, or serverless on Google Cloud, so nothing has to stay up between runs.
</p>

<p align="center">
  <a href="https://github.com/Lutri22/nf-sluice/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/Lutri22/nf-sluice/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB.svg">
  <img alt="For Nextflow" src="https://img.shields.io/badge/for-Nextflow-555555.svg">
  <img alt="Google Batch" src="https://img.shields.io/badge/runs%20on-Google%20Batch-4285F4.svg">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#features">Features</a> ·
  <a href="#deployment">Deployment</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#development">Development</a>
</p>

<p align="center">
  <img src="docs/images/demo.gif" alt="A run fills in live, fails with an out-of-memory error, is resumed from the cache and finishes" width="100%">
</p>

nf-sluice is a self-hosted web console for Nextflow. Add any pipeline from Git (nf-core or your own). nf-sluice reads its `nextflow_schema.json` and builds the launch form. Before anything is billed, it checks your parameters and samplesheet against the pipeline's own schemas. You can then watch the run live, see why a task failed, and resume it in one click.

It is built for small bioinformatics teams who run Nextflow on Google Batch or an HPC cluster and want a shared, friendly front end without operating a platform.

## Quick start

Try the whole app in two minutes. The demo uses a simulated Nextflow, so you don't need Java, Docker or a cloud account. You need Python 3.11 or newer, Git, and Linux or macOS (on Windows, use WSL). Real runs need Nextflow 25.10 or newer.

```bash
pipx install nf-sluice        # or: pip install nf-sluice
nf-sluice demo
```

From a clone of this repository, use `pip install -e .` instead of the first line.

Open <http://127.0.0.1:8080>, then:

1. **Pipelines → Add pipeline** and enter the demo pipeline path that `nf-sluice demo` printed (`/tmp/nf-sluice-demo/repo`).
2. **New run**: next to *Input*, choose **Build from FASTQs** and pick the FASTQ folder it printed (`/tmp/nf-sluice-demo/bucket/run_001`).
3. **Launch run** and watch the graph fill in.
4. To see failure handling, launch again with the hidden parameter `--fail_at STAR_ALIGN`, then press **Resume**.

## Features

### Launch with confidence

<img src="docs/images/launch.png" alt="Launch form generated from the pipeline schema, with sections, release picker and presets" width="100%">

- **Forms from `nextflow_schema.json`**, including release and branch pickers, profiles, advanced-parameter sections and a schema reload button.
- **A pre-run check** against the pipeline's own JSON schemas. It validates parameters (with schema defaults filled in), input paths marked `exists`, and every samplesheet row against `schema_input.json`: patterns, allowed values, required and unique columns, and whether the FASTQs exist. Each problem links to the field to fix.
- **A bucket browser and samplesheet builder.** Pick a folder of FASTQs and get a samplesheet in the pipeline's own column layout, with schema defaults such as `strandedness=auto`.
- **Parameter presets** per pipeline (e.g. *"Human, stranded"*), and placeholders such as `{date}`, `{run_name}` and `{run_id}` in text parameters.

### See what went wrong, and fix it

<img src="docs/images/run-failed.png" alt="A failed run showing the failing task, the end of its error output, an exit-code hint and a Resume button" width="100%">

- **Failure details on the run page**: the failing task, the end of its `.command.err`, and hints for common exit codes such as 137 (out of memory).
- **One-click resume**, reusing Nextflow's cache. You can also *run again* or *edit and launch* from any run.
- **Compare two runs** side by side: which settings and parameters differed, and how each process's time and memory changed.
- **Notifications** to Slack, Google Chat or email when runs fail (or finish), including the failing task's error.

<table>
  <tr>
    <td width="50%"><img src="docs/images/run-timeline.png" alt="Timeline of every task in a run"></td>
    <td width="50%"><img src="docs/images/task-drawer.png" alt="Task panel with run time, CPU and memory use, machine type, script and logs"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Timeline</b> of every task in the run</sub></td>
    <td align="center"><sub><b>Task panel</b>: script, output, logs, resource use and the Batch job</sub></td>
  </tr>
</table>

### Spend less on compute

<img src="docs/images/run-resources.png" alt="Compute cost per process, and right-sizing suggestions comparing requested and used CPU and memory" width="100%">

- **Cost per run and per process**, estimated live from requested resources, VM time and your prices. Every Batch resource is labelled `sluice-run=<id>`, so the Cloud Billing export can report the actual amount.
- **Right-sizing.** nf-sluice compares requested and used CPU and memory per process, across one run or a pipeline's recent runs. It flags tasks close to their memory limit, estimates the savings, and saves the suggested `withName` config to the pipeline in one click.
- **Budget limits** per run and per month (*Settings → Budget*): warn, or stop a run that passes its limit and hold new launches once the month's limit is reached. Limits are checked against the estimates about once a minute, so they are a safety net, not a hard cap: keep a [Google Cloud budget alert](https://cloud.google.com/billing/docs/how-to/budgets) as well.
- **Spot VMs with a fallback.** Tasks whose spot VM is reclaimed are retried (`SLUICE_SPOT_ATTEMPTS`). If spot VMs keep being reclaimed, nf-sluice resumes the run once on standard VMs, reusing everything already finished.

### Look at the results

- **A results browser** for each run's output folder, local or in a bucket: preview tables and logs, download files, and open MultiQC and other HTML reports in a sandbox.

### Automate the routine

<img src="docs/images/automations.png" alt="Automations page with a nightly schedule and a bucket trigger" width="100%">

- **Cron schedules** with time zones. Scheduled runs go through the same pre-run check; a failing one is reported instead of launched.
- **Bucket triggers** that start one run per new folder (or per batch) once a marker file such as `CopyComplete.txt` appears. They build the samplesheet for you.

### Built for teams

<img src="docs/images/mobile-run.png" alt="Phone layout of a failed run" width="260" align="right">

- **Sign-in** with Google through Identity-Aware Proxy, or your organisation's single sign-on through OpenID Connect, with *viewer*, *operator* and *admin* roles and an audit log.
- **A fast app, not a dashboard**: a ⌘K / Ctrl K command palette, keyboard shortcuts (`N`, `J`/`K`, `G` then `R`/`P`/`A`/`S`) and a phone layout with a bottom tab bar.
- **A REST API** for everything the UI does, documented at `/docs`.

<br clear="right">

## Deployment

> [!NOTE]
> The VM, HPC and serverless setups are **beta**. If something doesn't work for you, please [open an issue](https://github.com/Lutri22/nf-sluice/issues).

| | **Local** | **Existing VM** | **HPC cluster** | **Serverless (Google Cloud)** |
|---|---|---|---|---|
| Best for | Trying it out, personal use | Teams already running Nextflow on a VM | SLURM, LSF, SGE or PBS sites | Teams who want nothing running between pipelines |
| Tasks run on | Google Batch (or any executor) | Google Batch | Cluster jobs | Google Batch |
| Head job | Detached local process | Detached local process | Detached process on a submit node | One small Google Batch VM per run |
| State | SQLite | SQLite | SQLite | Firestore |
| Sign-in | None (bind to `127.0.0.1`) | None (SSH tunnel) | Single sign-on (OpenID Connect), or an SSH tunnel | Google, through IAP |
| Guide | below | below | [docs/deploy-hpc.md](docs/deploy-hpc.md) | below, and [docs/deploy-gcp-corporate.md](docs/deploy-gcp-corporate.md) |

### Local

```bash
cp .env.example .env     # set project, region, work dir and buckets (copy it from the repository)
nf-sluice serve
```

This uses your `nextflow` and the Google credentials on your machine.

### On your existing Nextflow VM

```bash
sudo ./deploy/vm/install.sh
sudoedit /etc/nf-sluice.env                              # project, region, work dir, buckets
sudo systemctl restart nf-sluice
gcloud compute ssh YOUR_VM -- -L 8080:localhost:8080     # then open http://localhost:8080
```

This uses the VM's `nextflow`, its service account and your current Google Batch setup. VM auto-shutdown also stops running head processes; if you want the VM gone entirely, use serverless mode.

### Serverless on Google Cloud

```bash
PROJECT=my-proj REGION=europe-west1 BUCKET=my-proj-nextflow \
DATA_BUCKETS=sequencer-output,reference-data RESULTS_BUCKETS=my-results \
ACCESS=group:bioinfo@example.org ADMINS=me@example.org \
./deploy/gcp/deploy.sh
```

The script is safe to re-run. It:

- enables the APIs and creates nf-sluice's own Firestore database, the bucket if it doesn't exist (work files expire after 30 days), the image registry and three least-privilege service accounts;
- builds the images with Cloud Build, or with `IMAGE_TAG=0.1.0` uses the published release images through an Artifact Registry mirror of `ghcr.io`, and deploys both Cloud Run services, with the UI behind IAP;
- creates the Cloud Scheduler tick and an Eventarc trigger for each data bucket.

In a project that already runs other things, everything it creates is named after `NAME` (default `sluice`). It keeps its files in a `PREFIX` folder inside `BUCKET`, and it leaves an existing bucket's settings alone.

**Setting it up by hand in an existing or corporate project?** Follow [docs/deploy-gcp-corporate.md](docs/deploy-gcp-corporate.md). It covers each step with `gcloud`, including private GitLab repositories, VPCs without public IPs, and existing service accounts.

| Option | How |
|---|---|
| Private pipeline repositories | Put each read-only token in Secret Manager, then pass `GIT_CREDENTIALS='[{"prefix": "https://gitlab.example.com/genomics/rnaseq", "secret": "git-rnaseq"}, …]'`, with one token per repository or group. For a single token: `SCM_SECRET=name`, plus `GIT_SERVER=https://gitlab.example.com` if the server isn't GitHub |
| Existing network | `BATCH_NETWORK`, `BATCH_SUBNETWORK`, and `BATCH_PRIVATE_IP=true` for VMs without public IPs (needs Cloud NAT) |
| Existing head-job service account | `HEAD_SA=nextflow@my-proj.iam.gserviceaccount.com` |
| Actual billed cost | Turn on the detailed billing export to BigQuery and pass `BILLING_TABLE=project.dataset.table` |
| Email notifications | Pass `SMTP_HOST`, `SMTP_USER`, `SMTP_FROM` and `SMTP_PASSWORD_SECRET` (a Secret Manager secret) |
| Slack / Google Chat | Set the webhooks in the app under **Settings → Notifications** |

## Configuration

All settings are `SLUICE_*` environment variables; [`.env.example`](.env.example) lists them with comments. The main ones:

| Variable | Meaning |
|---|---|
| `SLUICE_MODE` | `local` (default) or `cloud` |
| `SLUICE_EXECUTOR` | Executor for tasks; default `google-batch` |
| `SLUICE_GCP_PROJECT`, `SLUICE_GCP_REGION` | Where Batch jobs run |
| `SLUICE_WORK_DIR` | Nextflow work directory, e.g. `gs://bucket/work` |
| `SLUICE_STORAGE_ROOTS` | Buckets and folders people may browse and watch |
| `SLUICE_STAGING_URI` | Where built samplesheets are written |
| `SLUICE_SPOT` | Run tasks on spot VMs (head jobs always use standard VMs) |
| `SLUICE_SPOT_ATTEMPTS`, `SLUICE_SPOT_FALLBACK` | Retries of a task whose spot VM was reclaimed (default 3), and whether to resume the run once on standard VMs if that wasn't enough (default on) |
| `SLUICE_EXTRA_CONFIG` | Nextflow config appended to every run |
| `SLUICE_AUTH` | `none` (local; bind to `127.0.0.1`), `iap` (Google IAP) or `oidc` (single sign-on: Keycloak, Entra ID, Okta, Google…; see the [HPC guide](docs/deploy-hpc.md#a-team-single-sign-on-behind-https)) |
| `SLUICE_OIDC_ISSUER`, `SLUICE_OIDC_CLIENT_ID`, `SLUICE_OIDC_CLIENT_SECRET`, `SLUICE_SESSION_SECRET` | Required with `oidc`. Secrets can also come from a file: `…_FILE` |
| `SLUICE_OIDC_ADMIN_GROUPS`, `SLUICE_OIDC_OPERATOR_GROUPS` | Optional: roles from groups in the ID token |
| `SLUICE_HPC_QUEUE`, `SLUICE_HPC_CLUSTER_OPTIONS`, `SLUICE_HPC_QUEUE_SIZE` | With `SLUICE_EXECUTOR=slurm`, `lsf`, `sge`, `pbs`, …: queue, extra scheduler options (e.g. `--account=lab`), and most jobs queued at once |
| `SLUICE_COSTS` | Show dollar estimates; on for Google Batch, off for clusters and local runs |
| `SLUICE_IAP_AUDIENCE` | Required with `iap`: the audience IAP signs tokens for. `deploy.sh` sets it. |
| `SLUICE_ALLOWED_HOSTS` | With `none`: extra host names to answer besides `localhost` (see [Security](#security)) |
| `SLUICE_GIT_CREDENTIALS` (or `…_FILE`) | Tokens for private pipeline repositories: a JSON list of `{prefix, secret or token_env}`, one per repository, group or server. See the [corporate guide](docs/deploy-gcp-corporate.md#8-configuration) |
| `SLUICE_GIT_SERVER` + `SLUICE_SCM_SECRET` / `SLUICE_SCM_TOKEN` | Shorthand for a single token covering a whole server (default GitHub) |
| `SLUICE_FIRESTORE_DB` | Firestore database to use; default `(default)` |
| `SLUICE_BATCH_NETWORK`, `SLUICE_BATCH_SUBNETWORK`, `SLUICE_BATCH_PRIVATE_IP` | VPC for Batch VMs, and whether they get public IPs |
| `SLUICE_ADMINS`, `SLUICE_DEFAULT_ROLE` | Bootstrap admins, and the role given to new users |
| `SLUICE_PRICE_*`, `SLUICE_SPOT_FACTOR` | Inputs for the cost estimate; set them to your region's prices |
| `SLUICE_HEAD_MACHINE_TYPE`, `SLUICE_HEAD_NXF_OPTS` | Head job size; default `e2-standard-2` with a 3 GB JVM heap |

Each pipeline can also have a default revision, profile and extra config, and each run can add its own config and labels.

## Architecture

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

- **The head job** ([`nf_sluice/headjob.py`](nf_sluice/headjob.py)) is the same in every mode. It fetches its launch bundle and runs `nextflow run` with the `nf-weblog` plugin pointed at a local forwarder, which batches events and adds a Google ID token. It also syncs logs, watches for cancel requests and uploads reports.
- **Local and VM mode:** the head job is a detached subprocess that survives app restarts, state lives in SQLite, and a background loop runs schedules and triggers.
- **Cloud mode:** the head job is a Google Batch job, state lives in Firestore, Cloud Scheduler calls `/internal/tick` every minute, and Eventarc posts bucket events.

## Development

```bash
pip install -r requirements-dev.txt && pip install -e .
./nf-sluice.sh test     # unit tests, plus end-to-end runs through a real server and head job
SLUICE_TEST_NEXTFLOW=$(which nextflow) ./nf-sluice.sh test   # also run the real-Nextflow tests
```

CI runs the suite on Python 3.11, 3.12 and 3.13 for every push and pull request, plus integration tests with real Nextflow ([`tests/test_real_nextflow.py`](tests/test_real_nextflow.py), using the small pipeline in [`devtools/real-pipeline`](devtools/real-pipeline)). The tests never contact Google Cloud. [`nf_sluice/demo/fake_nextflow.py`](nf_sluice/demo/fake_nextflow.py) simulates Nextflow's CLI and weblog events, and cloud-mode tests use a fake Batch session. [`devtools/fastapi_shim`](devtools/fastapi_shim) only exists so the tests can run where FastAPI can't be installed; production always uses real FastAPI.

To publish a version, see [RELEASING.md](RELEASING.md).

The README screenshots come from the demo. To refresh them after a UI change, use [`devtools/screenshots`](devtools/screenshots): `seed.py` fills a demo server with runs and automations, `capture.py` takes the pictures with Playwright, and `gif.py` records the animation at the top.

## Limitations and roadmap

- **Cost is an estimate:** requested CPUs and memory × VM time × your prices, plus start-up overhead. The billing export gives the real number, usually a few hours later.
- **Right-sizing assumes** Google Batch picks a machine close to the requested CPUs and memory, so its savings are estimates too.
- **In local mode, bucket triggers poll** every minute; cloud mode uses Eventarc.
- **The results browser** shows folders inside `SLUICE_STORAGE_ROOTS` only, so add your results buckets or folders there. Files over 50 MB are listed but can't be opened in the app.
- **Ideas for what's next:** a per-user or per-project view of spend, and more schedulers tested on real clusters.

## Security

With `SLUICE_AUTH=none` (the local default), anyone who can reach the port can launch runs, and runs start paid cloud resources. Keep it bound to `127.0.0.1` and reach it through an SSH tunnel. Use `SLUICE_AUTH=iap` or `SLUICE_AUTH=oidc` for anything shared.

Without sign-in, nf-sluice only answers requests addressed to `localhost`, so a web page can't reach it through DNS rebinding. In every mode it refuses cross-origin writes, and it serves pipeline-generated HTML reports in a sandbox. To report a vulnerability, see [SECURITY.md](SECURITY.md).

## License and trademarks

nf-sluice is released under the [MIT License](LICENSE) and provided **as is, without warranty of any kind**. You run it at your own risk and are responsible for the cloud and cluster resources it starts, and for what they cost. Cost figures, budget limits and right-sizing suggestions are estimates: they can be wrong or late, and they don't replace your cloud provider's billing, budgets and quotas. Try new pipelines and settings on small runs first.

Third-party software: the web interface bundles the Onest and JetBrains Mono fonts (SIL Open Font License 1.1, in `nf_sluice/static/fonts`), so it loads nothing from other sites. The head-job image includes Nextflow (Apache License 2.0) on Eclipse Temurin; Nextflow's licence is in the image at `/usr/share/doc/nextflow/COPYING`.

nf-sluice is an independent project. It is not affiliated with or endorsed by Seqera, the Nextflow project, nf-core or Google. Nextflow, nf-core and Google Cloud are trademarks or names of their respective owners, used here only to describe compatibility. nf-sluice runs pipelines you choose, such as nf-core pipelines, which keep their own licences.
