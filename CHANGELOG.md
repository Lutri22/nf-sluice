# Changelog

All notable changes to nf-sluice are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-04

The first public release.

### Added

- Launch forms built from each pipeline's `nextflow_schema.json`, with release pickers, profiles and parameter presets.
- A pre-run check of parameters and samplesheets against the pipeline's own JSON schemas, and a samplesheet builder for folders of FASTQs.
- A live run view with the pipeline graph, timeline, task table, logs and Nextflow's reports, plus resume, run again, and edit and launch.
- Failure details with exit-code hints, and notifications to Slack, Google Chat and email.
- Cost estimates per run and process, and right-sizing suggestions that can be saved to the pipeline.
- Cron schedules and bucket triggers.
- Google sign-in through IAP, with viewer, operator and admin roles and an audit log.
- Three ways to run it: locally, on an existing VM, or serverless on Cloud Run and Google Batch.
- A REST API for everything the UI does.
- Private pipeline repositories on GitHub, GitLab (including self-hosted), Bitbucket, Gitea and Azure Repos, with **separate tokens per repository, group or server** (`SLUICE_GIT_CREDENTIALS`). Each pipeline uses the most specific matching credential, and the Pipelines page shows which one.
- Tokens stay private:
  - they are read from Secret Manager when needed, and never stored, shown or written into a Batch job;
  - each is sent only to its own repository;
  - each run's head job receives only its own repository's token, and keeps it out of the pipeline's environment;
  - logs and reports are scrubbed of it;
  - repository URLs with credentials in them are refused.
- Batch VMs without public IPs (`SLUICE_BATCH_PRIVATE_IP`), and a separate Firestore database (`SLUICE_FIRESTORE_DB`).
- A step-by-step guide for setting nf-sluice up by hand in an existing or corporate project: [docs/deploy-gcp-corporate.md](docs/deploy-gcp-corporate.md).

- **HPC clusters:** SLURM, LSF, SGE, PBS and the other schedulers Nextflow supports (`SLUICE_EXECUTOR`), with queue, account options and queue size. Dollar estimates are off there by default; the run view shows CPU hours and right-sizing still works. See [docs/deploy-hpc.md](docs/deploy-hpc.md).
- **Results browser** in each run: browse the output folder, preview tables and logs, download files, and open MultiQC reports (sandboxed).
- **Run comparison**: two runs side by side, with differing settings and parameters, and per-process time and memory changes.
- **Budget limits** per run and per calendar month, set by admins: warn, or stop runs and hold launches. Scheduled and triggered runs that are held show why.
- **Spot VMs**: tasks whose spot VM is reclaimed are retried (`google.batch.maxSpotAttempts`, default 3 here; Nextflow's own default is 0). A run that still fails that way is resumed once on standard VMs, and any run can be resumed on standard VMs by hand.
- The demo's simulated runs now write an nf-core-style results folder.
- **Dark mode**, following the system setting by default; switch between system, light and dark in the account menu.
- **Single sign-on with OpenID Connect** (`SLUICE_AUTH=oidc`): Keycloak, Microsoft Entra ID, Okta, Google and other providers, with PKCE, signed HTTP-only sessions and optional group-based roles.

### Fixed

- Values in a `.env` file that end in a quote of their own (such as Nextflow config `cacheDir = '/data'`) lost that quote.

- **Nextflow 26.10 compatibility.** Nextflow 26.10 removed the `-with-weblog` option that nf-sluice used for live events, so every run failed at once. nf-sluice now turns on the `nf-weblog` plugin in the run's config instead, which works from Nextflow 25.10 on, and CI tests both 25.10 and 26.10. The pipeline's own plugins are kept.

These were found by the new integration tests with real Nextflow:
- Pipelines in a local folder failed straight away when a release was chosen, because Nextflow refuses `-r` for local scripts. The head job now checks out the chosen release and runs that.
- Tasks reused from the cache on `-resume` were missing from the run view: Nextflow's weblog doesn't report them, so they are now read from its trace file.
- A failed run's message now always names the failing task, e.g. *ALIGN (LIVER_2) failed with exit code 137*. Before, it was often just the task's last error line.

### Changed

- CI also runs the app against **real Nextflow** (a pinned version), not just the simulator.
- nf-sluice is a Python package with an `nf-sluice` command (`nf-sluice demo`, `nf-sluice serve`), so it installs with `pipx install nf-sluice`.
- Tagged releases publish the package to PyPI, the app and head-job images to GitHub Container Registry, and a GitHub release. `deploy.sh IMAGE_TAG=…` deploys those images without building anything.
- A head job that can't start Nextflow now says why straight away, instead of the run only failing later as "Head job ended without reporting back".

- `deploy/gcp/deploy.sh` is now safe in projects with other workloads. Everything it creates is named after `NAME`, it uses its own Firestore database and a folder in `BUCKET`, it only sets lifecycle rules on a bucket it creates itself, and it can reuse an existing service account (`HEAD_SA`).

### Security

- Without sign-in, the app only answers requests addressed to localhost (protection against DNS rebinding). `SLUICE_ALLOWED_HOSTS` adds other names.
- Cross-origin writes are refused in every mode (protection against CSRF).
- IAP mode now needs `SLUICE_IAP_AUDIENCE` and checks every token against it. `deploy/gcp/deploy.sh` sets it for you.
- Pipeline-written HTML reports are served in a sandbox.
- The web interface loads nothing from other sites: its fonts are bundled (SIL Open Font License), so browsers no longer contact Google Fonts, and the UI looks right on offline clusters.
- Examples in the docs use reserved `example.com` domains, so copying one unchanged can't send a token or grant access to a real outside domain.

[Unreleased]: https://github.com/Lutri22/nf-sluice/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Lutri22/nf-sluice/releases/tag/v0.1.0
