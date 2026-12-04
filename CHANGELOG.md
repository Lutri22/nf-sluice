# Changelog

All notable changes to nf-sluice are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-04

The first public release.

### Added

**Launching pipelines**
- Launch forms built from each pipeline's `nextflow_schema.json`, with release pickers, profiles and parameter presets.
- A pre-run check of parameters and samplesheets against the pipeline's own JSON schemas, and a samplesheet builder for folders of FASTQs.
- Private pipeline repositories on GitHub, GitLab (including self-hosted), Bitbucket, Gitea and Azure Repos, with **separate tokens per repository, group or server** (`SLUICE_GIT_CREDENTIALS`). Each pipeline uses the most specific matching credential, and the Pipelines page shows which one.

**Watching and fixing runs**
- A live run view with the pipeline graph, timeline, task table, logs and Nextflow's reports, plus resume, run again, and edit and launch.
- Failure details that name the failing task and show the end of its error output, with exit-code hints.
- A **results browser** for each run's output folder: preview tables and logs, download files, and open MultiQC reports.
- **Run comparison**: two runs side by side, with differing settings and parameters, and per-process time and memory changes.
- Notifications to Slack, Google Chat and email.

**Cost**
- Cost estimates per run and process, and right-sizing suggestions that can be saved to the pipeline.
- **Budget limits** per run and per calendar month, set by admins: warn, or stop runs and hold launches. Scheduled and triggered runs that are held show why.
- **Spot VMs**: tasks whose spot VM is reclaimed are retried (`google.batch.maxSpotAttempts`, default 3; Nextflow's own default is 0). A run that still fails that way is resumed once on standard VMs, and any run can be resumed on standard VMs by hand.

**Automation**
- Cron schedules with time zones, and bucket triggers that start runs when new data arrives.
- A REST API for everything the UI does.

**Where it runs**
- Locally, on an existing VM, on an **HPC cluster** (SLURM, LSF, SGE, PBS and the other schedulers Nextflow supports; see [docs/deploy-hpc.md](docs/deploy-hpc.md)), or serverless on Cloud Run and Google Batch.
- Nextflow 25.10 and newer; CI tests 25.10 and 26.10.
- A Python package with an `nf-sluice` command (`pipx install nf-sluice`, then `nf-sluice demo` or `nf-sluice serve`), and container images on GitHub Container Registry. `deploy/gcp/deploy.sh IMAGE_TAG=0.1.0` deploys the published images.
- `deploy/gcp/deploy.sh` is designed for projects with other workloads: everything it creates is named after `NAME`, it uses its own Firestore database and a folder in `BUCKET`, and it can reuse an existing service account.
- A step-by-step guide for setting nf-sluice up by hand in an existing or corporate Google Cloud project: [docs/deploy-gcp-corporate.md](docs/deploy-gcp-corporate.md).
- Batch VMs without public IPs (`SLUICE_BATCH_PRIVATE_IP`).

**People**
- Google sign-in through IAP, or **single sign-on with OpenID Connect** (`SLUICE_AUTH=oidc`: Keycloak, Microsoft Entra ID, Okta, Google and others), with viewer, operator and admin roles, optional roles from groups, and an audit log.
- Dark mode, following the system setting by default.
- A command palette, keyboard shortcuts and a phone layout.

### Security

- Git tokens stay private. They are read from Secret Manager when needed and never stored, shown or written into a Batch job. Each is sent only to its own repository, and each run's head job receives only its own repository's token and keeps it out of the pipeline's environment. Logs and reports are scrubbed of it, and repository URLs with credentials in them are refused.
- Without sign-in, the app only answers requests addressed to localhost (protection against DNS rebinding). `SLUICE_ALLOWED_HOSTS` adds other names.
- Cross-origin writes are refused in every mode (protection against CSRF).
- IAP mode needs `SLUICE_IAP_AUDIENCE` and checks every token against it.
- Pipeline-written HTML reports and results are served in a sandbox, so they can't act as the signed-in user.
- The web interface loads nothing from other sites: its fonts are bundled.

[Unreleased]: https://github.com/Lutri22/nf-sluice/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Lutri22/nf-sluice/releases/tag/v0.1.0
