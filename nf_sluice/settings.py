"""Runtime configuration from environment variables (or a .env file).

Two deployment modes share one code base:

local  – runs on a laptop or VM. SQLite, Nextflow head process as a local
         subprocess, background loop for schedules/triggers.
cloud  – Cloud Run. Firestore, each run's Nextflow head process is its own
         Google Batch job, Cloud Scheduler calls /internal/tick, Eventarc posts
         bucket events to /internal/gcs-event.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .credentials import Credential, CredentialError
from .credentials import parse as parse_credentials


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        # Remove one pair of surrounding quotes only: a value such as Nextflow config may end in a
        # quote of its own (cacheDir = '/data/containers').
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


HPC_EXECUTORS = {"slurm", "lsf", "sge", "pbs", "pbspro", "moab", "nqsii", "oar", "hq", "flux", "bridge", "condor"}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _secret(name: str) -> str:
    """A secret from NAME, or from the file named by NAME_FILE (e.g. a mounted secret)."""
    path = os.environ.get(f"{name}_FILE", "").strip()
    if path:
        try:
            return Path(path).expanduser().read_text().strip()
        except OSError as exc:
            raise RuntimeError(f"Cannot read {name}_FILE: {exc}") from exc
    return _env(name)


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


@dataclass
class Settings:
    mode: str                    # local | cloud
    role: str                    # all | ui | ingest  (cloud runs two services from one image)
    store: str                   # sqlite | firestore
    firestore_db: str
    data_dir: Path
    host: str
    port: int
    ingest_url: str              # base URL head jobs call back to
    auth: str                    # none | iap | oidc
    iap_audience: str
    admins: list[str]
    default_role: str
    allowed_domains: list[str]
    # Nextflow / Google Batch
    nextflow_bin: str
    nxf_ver: str
    executor: str
    gcp_project: str
    gcp_region: str
    work_dir: str
    cache_uri: str
    runs_uri: str                # where logs/reports/params live (gs:// in cloud mode)
    spot: bool
    batch_network: str
    batch_subnet: str
    batch_service_account: str
    head_image: str
    head_machine_type: str
    head_service_account: str
    scm_secret: str              # Secret Manager secret with a Git token for private repos
    extra_nextflow_config: str
    # Inputs
    storage_roots: list[str]
    staging_uri: str
    # Limits, cost
    max_concurrent_runs: int
    price_vcpu_hour: float
    price_gb_hour: float
    spot_factor: float
    billing_table: str
    trigger_poll_seconds: int
    tick_seconds: int
    # Notifications
    public_url: str = ""         # where people open the UI (used in links in notifications)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_tls: bool = True
    # Extra Host names accepted with SLUICE_AUTH=none (localhost is always allowed)
    allowed_hosts: list[str] = field(default_factory=list)
    # Private pipeline repositories: names, URL prefixes and where each token lives (see
    # credentials.py). The tokens themselves are never held in the settings.
    git_credentials: list[Credential] = field(default_factory=list)
    # Batch VMs without public IPs (needs Cloud NAT or Private Google Access on the subnet)
    batch_private_ip: bool = False
    # Spot VMs: retries on spot before giving up, then one resume on standard VMs
    spot_attempts: int = 3
    spot_fallback: bool = True
    # HPC schedulers (SLUICE_EXECUTOR=slurm, lsf, sge, pbs, pbspro, …)
    hpc_queue: str = ""              # Nextflow process.queue (partition / queue)
    hpc_cluster_options: str = ""    # process.clusterOptions, e.g. --account=genomics
    hpc_queue_size: int = 0          # executor.queueSize: most jobs in the queue at once (0: Nextflow's default)
    # Dollar estimates make sense for cloud executors; clusters that charge per CPU-hour can turn
    # them on and set SLUICE_PRICE_*.
    costs: bool = True
    # OpenID Connect sign-in (SLUICE_AUTH=oidc): Keycloak, Microsoft Entra ID, Okta, Google, …
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = field(default="", repr=False)
    oidc_scopes: str = "openid email profile"
    oidc_email_claim: str = "email"
    oidc_groups_claim: str = "groups"
    oidc_admin_groups: list[str] = field(default_factory=list)
    oidc_operator_groups: list[str] = field(default_factory=list)
    session_secret: str = field(default="", repr=False)
    session_hours: int = 12

    @property
    def is_hpc(self) -> bool:
        return self.executor in HPC_EXECUTORS

    @property
    def is_cloud(self) -> bool:
        return self.mode == "cloud"

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def local_runs_dir(self) -> Path:
        return self.data_dir / "runs"


def load_settings() -> Settings:
    _load_dotenv(Path(os.environ.get("SLUICE_ENV_FILE", ".env")))
    mode = _env("SLUICE_MODE", "local").lower()
    cloud = mode == "cloud"
    port = int(os.environ.get("PORT") or _env("SLUICE_PORT", "8080"))
    data_dir = Path(_env("SLUICE_DATA_DIR", "/tmp/sluice" if cloud else "./data")).expanduser().resolve()
    executor = _env("SLUICE_EXECUTOR", "google-batch")
    roots = _list("SLUICE_STORAGE_ROOTS")
    if not roots and not cloud:
        roots = [str(Path.cwd())]
    runs_uri = _env("SLUICE_RUNS_URI", "" if cloud else str(data_dir / "runs"))
    s = Settings(
        mode=mode,
        role=_env("SLUICE_SERVICE_ROLE", "all").lower(),
        store=_env("SLUICE_STORE", "firestore" if cloud else "sqlite").lower(),
        firestore_db=_env("SLUICE_FIRESTORE_DB", "(default)"),
        data_dir=data_dir,
        host=_env("SLUICE_HOST", "0.0.0.0" if cloud else "127.0.0.1"),
        port=port,
        ingest_url=_env("SLUICE_INGEST_URL", f"http://127.0.0.1:{port}").rstrip("/"),
        auth=_env("SLUICE_AUTH", "iap" if cloud else "none").lower(),
        iap_audience=_env("SLUICE_IAP_AUDIENCE"),
        admins=[a.lower() for a in _list("SLUICE_ADMINS")],
        default_role=_env("SLUICE_DEFAULT_ROLE", "viewer"),
        allowed_domains=[d.lower() for d in _list("SLUICE_ALLOWED_DOMAINS")],
        nextflow_bin=_env("SLUICE_NEXTFLOW_BIN", "nextflow"),
        nxf_ver=_env("SLUICE_NXF_VER"),
        executor=executor,
        gcp_project=_env("SLUICE_GCP_PROJECT", os.environ.get("GOOGLE_CLOUD_PROJECT", "")),
        gcp_region=_env("SLUICE_GCP_REGION", "europe-west1"),
        work_dir=_env("SLUICE_WORK_DIR"),
        cache_uri=_env("SLUICE_CACHE_URI"),
        runs_uri=runs_uri.rstrip("/"),
        spot=_bool("SLUICE_SPOT", True),
        batch_network=_env("SLUICE_BATCH_NETWORK"),
        batch_subnet=_env("SLUICE_BATCH_SUBNETWORK"),
        batch_service_account=_env("SLUICE_BATCH_SERVICE_ACCOUNT"),
        head_image=_env("SLUICE_HEAD_IMAGE"),
        head_machine_type=_env("SLUICE_HEAD_MACHINE_TYPE", "e2-standard-2"),
        head_service_account=_env("SLUICE_HEAD_SERVICE_ACCOUNT"),
        scm_secret=_env("SLUICE_SCM_SECRET"),
        extra_nextflow_config=_env("SLUICE_EXTRA_CONFIG"),
        storage_roots=roots,
        staging_uri=_env("SLUICE_STAGING_URI", "" if cloud else str(data_dir / "staging")).rstrip("/"),
        max_concurrent_runs=int(_env("SLUICE_MAX_CONCURRENT_RUNS", "6")),
        # Defaults approximate N2 on-demand list prices; set your region's prices.
        price_vcpu_hour=float(_env("SLUICE_PRICE_VCPU_HOUR", "0.0316")),
        price_gb_hour=float(_env("SLUICE_PRICE_GB_HOUR", "0.0042")),
        spot_factor=float(_env("SLUICE_SPOT_FACTOR", "0.35")),
        billing_table=_env("SLUICE_BILLING_TABLE"),
        trigger_poll_seconds=int(_env("SLUICE_TRIGGER_POLL_SECONDS", "60")),
        tick_seconds=int(_env("SLUICE_TICK_SECONDS", "15")),
        public_url=_env("SLUICE_PUBLIC_URL", "" if cloud else f"http://127.0.0.1:{port}").rstrip("/"),
        smtp_host=_env("SLUICE_SMTP_HOST"),
        smtp_port=int(_env("SLUICE_SMTP_PORT", "587")),
        smtp_user=_env("SLUICE_SMTP_USER"),
        smtp_password=_env("SLUICE_SMTP_PASSWORD"),
        smtp_from=_env("SLUICE_SMTP_FROM"),
        smtp_tls=_bool("SLUICE_SMTP_TLS", True),
        allowed_hosts=[h.lower() for h in _list("SLUICE_ALLOWED_HOSTS")],
        batch_private_ip=_bool("SLUICE_BATCH_PRIVATE_IP", False),
        spot_attempts=int(_env("SLUICE_SPOT_ATTEMPTS", "3") or 0),
        spot_fallback=_bool("SLUICE_SPOT_FALLBACK", True),
        hpc_queue=_env("SLUICE_HPC_QUEUE"),
        hpc_cluster_options=_env("SLUICE_HPC_CLUSTER_OPTIONS"),
        hpc_queue_size=int(_env("SLUICE_HPC_QUEUE_SIZE", "0") or 0),
        costs=_bool("SLUICE_COSTS", executor not in HPC_EXECUTORS and executor != "local"),
        oidc_issuer=_env("SLUICE_OIDC_ISSUER").rstrip("/"),
        oidc_client_id=_env("SLUICE_OIDC_CLIENT_ID"),
        oidc_client_secret=_secret("SLUICE_OIDC_CLIENT_SECRET"),
        oidc_scopes=_env("SLUICE_OIDC_SCOPES", "openid email profile"),
        oidc_email_claim=_env("SLUICE_OIDC_EMAIL_CLAIM", "email"),
        oidc_groups_claim=_env("SLUICE_OIDC_GROUPS_CLAIM", "groups"),
        oidc_admin_groups=_list("SLUICE_OIDC_ADMIN_GROUPS"),
        oidc_operator_groups=_list("SLUICE_OIDC_OPERATOR_GROUPS"),
        session_secret=_secret("SLUICE_SESSION_SECRET"),
        session_hours=int(_env("SLUICE_SESSION_HOURS", "12")),
    )
    raw = _env("SLUICE_GIT_CREDENTIALS")
    path = _env("SLUICE_GIT_CREDENTIALS_FILE")
    if path:
        try:
            raw = Path(path).expanduser().read_text()
        except OSError as exc:
            raise RuntimeError(f"Cannot read SLUICE_GIT_CREDENTIALS_FILE: {exc}") from exc
    # the single-server form (SLUICE_GIT_SERVER + SLUICE_SCM_SECRET / SLUICE_SCM_TOKEN) still works
    legacy = {"server": _env("SLUICE_GIT_SERVER"), "platform": _env("SLUICE_GIT_PLATFORM"),
              "user": _env("SLUICE_GIT_USER"), "secret": s.scm_secret,
              "token_env": "SLUICE_SCM_TOKEN" if os.environ.get("SLUICE_SCM_TOKEN") else ""}
    try:  # fail at start-up, not on the first launch, if the Git settings are wrong
        s.git_credentials = parse_credentials(raw, legacy=legacy, cloud=cloud)
    except CredentialError as exc:
        raise RuntimeError(str(exc)) from exc
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.repos_dir.mkdir(parents=True, exist_ok=True)
    if not s.runs_uri.startswith("gs://") and s.runs_uri:
        Path(s.runs_uri).mkdir(parents=True, exist_ok=True)
    if s.staging_uri and not s.staging_uri.startswith("gs://"):
        Path(s.staging_uri).mkdir(parents=True, exist_ok=True)
    if cloud:
        missing = [n for n, v in [("SLUICE_GCP_PROJECT", s.gcp_project), ("SLUICE_WORK_DIR", s.work_dir),
                                  ("SLUICE_RUNS_URI", s.runs_uri), ("SLUICE_HEAD_IMAGE", s.head_image),
                                  ("SLUICE_INGEST_URL", os.environ.get("SLUICE_INGEST_URL"))] if not v]
        if missing:
            raise RuntimeError(f"Cloud mode needs: {', '.join(missing)}")
    if s.auth not in ("none", "iap", "oidc"):
        raise RuntimeError(f"SLUICE_AUTH must be none, iap or oidc, not {s.auth!r}")
    if s.auth == "oidc" and s.role in ("all", "ui"):
        missing = [n for n, v in [("SLUICE_OIDC_ISSUER", s.oidc_issuer), ("SLUICE_OIDC_CLIENT_ID", s.oidc_client_id),
                                  ("SLUICE_SESSION_SECRET", s.session_secret),
                                  ("SLUICE_PUBLIC_URL", os.environ.get("SLUICE_PUBLIC_URL"))] if not v]
        if missing:
            raise RuntimeError(f"SLUICE_AUTH=oidc needs: {', '.join(missing)}")
        if len(s.session_secret) < 32:
            raise RuntimeError("SLUICE_SESSION_SECRET must be at least 32 characters (e.g. `openssl rand -hex 32`)")
        if not s.oidc_issuer.startswith("https://") and not s.oidc_issuer.startswith("http://127.0.0.1"):
            raise RuntimeError("SLUICE_OIDC_ISSUER must be an https:// URL")
    if s.auth == "iap" and s.role in ("all", "ui") and not s.iap_audience:
        raise RuntimeError("SLUICE_AUTH=iap needs SLUICE_IAP_AUDIENCE, the audience IAP signs its tokens for. "
                           "For Cloud Run it is /projects/PROJECT_NUMBER/locations/REGION/services/SERVICE_NAME")
    return s
