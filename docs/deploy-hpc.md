# Running nf-sluice on an HPC cluster

nf-sluice works with the cluster schedulers Nextflow supports: **SLURM, LSF, SGE, PBS/PBS Pro** and others. It runs on one machine that can submit jobs. Nextflow's head process runs there, and every task is a cluster job. People sign in with your organisation's single sign-on through **OpenID Connect** (Keycloak, Microsoft Entra ID, Okta, Google or a university IdP), or one person uses it over an SSH tunnel.

```
 browser ──HTTPS──▶ nginx ──▶ nf-sluice ──▶ nextflow (head) ──sbatch/bsub/qsub──▶ cluster nodes
                     │          (one service user)                                   │
                     └── sign-in: your OpenID provider          shared filesystem ◀──┘
```

> [!NOTE]
> HPC support is new. The Nextflow settings nf-sluice writes are tested, but it hasn't been run on every scheduler yet. Please [open an issue](https://github.com/Lutri22/nf-sluice/issues) with what you find.

## 1. What you need

- **A machine that can submit jobs** and run long-lived processes: ideally a dedicated *service* or *submit* node or VM. Many clusters kill long-running processes on login nodes, so check your site's rules before using one.
- **A shared filesystem** that compute nodes can reach, for Nextflow's work directory (e.g. `/scratch` or `/project`).
- **On that machine:** Python 3.11+, Git, Java 17+ and [Nextflow](https://www.nextflow.io/docs/latest/install.html), plus Singularity/Apptainer if your pipelines use containers.
- **A service account** (one Unix user) that runs nf-sluice. All jobs are submitted as that user.

## 2. Install

As the service user:

```bash
pipx install nf-sluice
nf-sluice --version
nextflow -version
```

## 3. Configure

Create `~/nf-sluice/.env`:

```bash
SLUICE_MODE=local
SLUICE_DATA_DIR=/home/nfsluice/nf-sluice/data          # nf-sluice's own database and run logs

# The scheduler
SLUICE_EXECUTOR=slurm                                    # or lsf, sge, pbs, pbspro
SLUICE_HPC_QUEUE=genomics                                # partition / queue
SLUICE_HPC_CLUSTER_OPTIONS=--account=lab-123             # passed to every job
SLUICE_HPC_QUEUE_SIZE=200                                # most jobs in the queue at once
SLUICE_WORK_DIR=/scratch/nf-sluice/work                  # must be visible from compute nodes

# What people may browse, and where built samplesheets go
SLUICE_STORAGE_ROOTS=/data/sequencing,/data/references,/project/results
SLUICE_STAGING_URI=/project/nf-sluice/samplesheets

# Containers and other settings for every run
SLUICE_EXTRA_CONFIG=singularity.enabled = true; singularity.cacheDir = '/project/containers'
SLUICE_NEXTFLOW_BIN=/opt/nextflow/nextflow
SLUICE_MAX_CONCURRENT_RUNS=6
```

A pipeline's default profile (e.g. `singularity`) can also be set on its settings page in the app.

**Costs** are off on clusters, because there are no cloud prices to estimate from. The run view shows CPU hours instead, and right-sizing still suggests better CPU and memory requests. If your centre charges per CPU-hour, turn dollar estimates on with `SLUICE_COSTS=true` and set `SLUICE_PRICE_VCPU_HOUR` and `SLUICE_PRICE_GB_HOUR`.

## 4. Choose how people reach it

### Just you: an SSH tunnel

Leave `SLUICE_AUTH` unset, so there is no sign-in and the app answers on localhost only. Then:

```bash
nf-sluice serve --env-file ~/nf-sluice/.env
# from your laptop:
ssh -L 8080:localhost:8080 submit-node.example.org     # then open http://localhost:8080
```

### A team: single sign-on behind HTTPS

1. **Register nf-sluice with your identity provider** as a web application (a confidential OIDC client). Use the redirect URI **`https://nf-sluice.example.org/auth/callback`**, and note the client ID and secret.

   | Provider | `SLUICE_OIDC_ISSUER` | Notes |
   |---|---|---|
   | Keycloak | `https://sso.example.org/realms/REALM` | Add a *groups* mapper if you want group-based roles |
   | Microsoft Entra ID | `https://login.microsoftonline.com/TENANT_ID/v2.0` | Add the optional `email` claim, or set `SLUICE_OIDC_EMAIL_CLAIM=preferred_username`. Groups are sent as IDs |
   | Okta | `https://YOUR_ORG.okta.com` (or a custom authorization server) | |
   | Google | `https://accounts.google.com` | Restrict to your domain with `SLUICE_ALLOWED_DOMAINS` |

2. **Add to `.env`:**

   ```bash
   SLUICE_AUTH=oidc
   SLUICE_PUBLIC_URL=https://nf-sluice.example.org
   SLUICE_OIDC_ISSUER=https://sso.example.org/realms/research
   SLUICE_OIDC_CLIENT_ID=nf-sluice
   SLUICE_OIDC_CLIENT_SECRET_FILE=/home/nfsluice/nf-sluice/oidc-secret      # chmod 600
   SLUICE_SESSION_SECRET_FILE=/home/nfsluice/nf-sluice/session-secret       # openssl rand -hex 32 > …; chmod 600
   SLUICE_ADMINS=alice@example.org
   SLUICE_DEFAULT_ROLE=viewer
   # optional: roles from groups in the ID token
   SLUICE_OIDC_GROUPS_CLAIM=groups
   SLUICE_OIDC_ADMIN_GROUPS=genomics-admins
   SLUICE_OIDC_OPERATOR_GROUPS=genomics-analysts
   ```

   Sessions last 12 hours (`SLUICE_SESSION_HOURS`). Anyone the provider lets sign in gets at least `SLUICE_DEFAULT_ROLE`, so use the provider's own access rules, or `SLUICE_ALLOWED_DOMAINS`, to decide who can sign in at all.

3. **Put nginx (or another reverse proxy) in front, with TLS:**

   ```nginx
   server {
     listen 443 ssl;
     server_name nf-sluice.example.org;
     # ssl_certificate …; ssl_certificate_key …;
     location / {
       proxy_pass http://127.0.0.1:8080;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_buffering off;            # live run updates are a stream
       proxy_read_timeout 3600s;
     }
   }
   ```

   nf-sluice keeps listening on `127.0.0.1`. It trusts forwarded headers only from the local proxy, so leave it bound there.

## 5. Keep it running

As the service user, with a systemd user service (`loginctl enable-linger nfsluice` lets it start at boot):

```ini
# ~/.config/systemd/user/nf-sluice.service
[Unit]
Description=nf-sluice
After=network-online.target

[Service]
WorkingDirectory=%h/nf-sluice
ExecStart=%h/.local/bin/nf-sluice serve --env-file %h/nf-sluice/.env
Restart=on-failure
# Stop only nf-sluice itself: the Nextflow head processes it started keep running
KillMode=process

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now nf-sluice
journalctl --user -u nf-sluice -f
```

Restarting nf-sluice doesn't stop running pipelines: each Nextflow head process is detached (that's what `KillMode=process` keeps true under systemd) and reports back when the app is up again. Rebooting the machine does stop them. **Resume** picks them up from the cache.

## Things to know

- **One cluster identity.** Every job is submitted as the service user, and accounted to whatever `SLUICE_HPC_CLUSTER_OPTIONS` sets (e.g. one `--account`). The app records who launched each run, but the scheduler sees one user.
- **Work directory clean-up.** Nextflow doesn't delete its work directory. Use your scratch filesystem's purge policy, or clean old runs with `nextflow clean`.
- **Bucket triggers** become folder triggers: point them at a folder under `SLUICE_STORAGE_ROOTS`, which nf-sluice checks every minute.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Runs fail at once with *The head job failed before Nextflow could finish* | `SLUICE_NEXTFLOW_BIN` is wrong, or Java isn't on the service user's `PATH` |
| Every run fails at start with a plugin download error | Compute nodes or the login node have no internet: install the plugin once with `nextflow plugin install nf-weblog` where there is, using the same `NXF_HOME` |
| Tasks stay *submitted* | Wrong queue or account: check `SLUICE_HPC_QUEUE` and `SLUICE_HPC_CLUSTER_OPTIONS`, and the job's `.command.log` |
| Tasks fail with "file not found" for their inputs | The work directory or data isn't on a filesystem the compute nodes can see |
| Sign-in loops back to the provider | `SLUICE_PUBLIC_URL` doesn't match the address people use, or the proxy doesn't pass `X-Forwarded-Proto` |
| *Your account has no e-mail address* | Set `SLUICE_OIDC_EMAIL_CLAIM` to the claim your provider uses (Entra: `preferred_username`) |
| *Cross-origin request refused* | The proxy doesn't pass the `Host` header (`proxy_set_header Host $host`) |
