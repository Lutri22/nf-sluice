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
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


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
    auth: str                    # none | iap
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
    _load_dotenv(Path(os.environ.get("COCKPIT_ENV_FILE", ".env")))
    mode = _env("COCKPIT_MODE", "local").lower()
    cloud = mode == "cloud"
    port = int(os.environ.get("PORT") or _env("COCKPIT_PORT", "8080"))
    data_dir = Path(_env("COCKPIT_DATA_DIR", "/tmp/cockpit" if cloud else "./data")).expanduser().resolve()
    executor = _env("COCKPIT_EXECUTOR", "google-batch")
    roots = _list("COCKPIT_STORAGE_ROOTS")
    if not roots and not cloud:
        roots = [str(Path.cwd())]
    runs_uri = _env("COCKPIT_RUNS_URI", "" if cloud else str(data_dir / "runs"))
    s = Settings(
        mode=mode,
        role=_env("COCKPIT_SERVICE_ROLE", "all").lower(),
        store=_env("COCKPIT_STORE", "firestore" if cloud else "sqlite").lower(),
        firestore_db=_env("COCKPIT_FIRESTORE_DB", "(default)"),
        data_dir=data_dir,
        host=_env("COCKPIT_HOST", "0.0.0.0" if cloud else "127.0.0.1"),
        port=port,
        ingest_url=_env("COCKPIT_INGEST_URL", f"http://127.0.0.1:{port}").rstrip("/"),
        auth=_env("COCKPIT_AUTH", "iap" if cloud else "none").lower(),
        iap_audience=_env("COCKPIT_IAP_AUDIENCE"),
        admins=[a.lower() for a in _list("COCKPIT_ADMINS")],
        default_role=_env("COCKPIT_DEFAULT_ROLE", "viewer"),
        allowed_domains=[d.lower() for d in _list("COCKPIT_ALLOWED_DOMAINS")],
        nextflow_bin=_env("COCKPIT_NEXTFLOW_BIN", "nextflow"),
        nxf_ver=_env("COCKPIT_NXF_VER"),
        executor=executor,
        gcp_project=_env("COCKPIT_GCP_PROJECT", os.environ.get("GOOGLE_CLOUD_PROJECT", "")),
        gcp_region=_env("COCKPIT_GCP_REGION", "europe-west1"),
        work_dir=_env("COCKPIT_WORK_DIR"),
        cache_uri=_env("COCKPIT_CACHE_URI"),
        runs_uri=runs_uri.rstrip("/"),
        spot=_bool("COCKPIT_SPOT", True),
        batch_network=_env("COCKPIT_BATCH_NETWORK"),
        batch_subnet=_env("COCKPIT_BATCH_SUBNETWORK"),
        batch_service_account=_env("COCKPIT_BATCH_SERVICE_ACCOUNT"),
        head_image=_env("COCKPIT_HEAD_IMAGE"),
        head_machine_type=_env("COCKPIT_HEAD_MACHINE_TYPE", "e2-standard-2"),
        head_service_account=_env("COCKPIT_HEAD_SERVICE_ACCOUNT"),
        scm_secret=_env("COCKPIT_SCM_SECRET"),
        extra_nextflow_config=_env("COCKPIT_EXTRA_CONFIG"),
        storage_roots=roots,
        staging_uri=_env("COCKPIT_STAGING_URI", "" if cloud else str(data_dir / "staging")).rstrip("/"),
        max_concurrent_runs=int(_env("COCKPIT_MAX_CONCURRENT_RUNS", "6")),
        # Defaults approximate N2 on-demand list prices; set your region's prices.
        price_vcpu_hour=float(_env("COCKPIT_PRICE_VCPU_HOUR", "0.0316")),
        price_gb_hour=float(_env("COCKPIT_PRICE_GB_HOUR", "0.0042")),
        spot_factor=float(_env("COCKPIT_SPOT_FACTOR", "0.35")),
        billing_table=_env("COCKPIT_BILLING_TABLE"),
        trigger_poll_seconds=int(_env("COCKPIT_TRIGGER_POLL_SECONDS", "60")),
        tick_seconds=int(_env("COCKPIT_TICK_SECONDS", "15")),
        public_url=_env("COCKPIT_PUBLIC_URL", "" if cloud else f"http://127.0.0.1:{port}").rstrip("/"),
        smtp_host=_env("COCKPIT_SMTP_HOST"),
        smtp_port=int(_env("COCKPIT_SMTP_PORT", "587")),
        smtp_user=_env("COCKPIT_SMTP_USER"),
        smtp_password=_env("COCKPIT_SMTP_PASSWORD"),
        smtp_from=_env("COCKPIT_SMTP_FROM"),
        smtp_tls=_bool("COCKPIT_SMTP_TLS", True),
    )
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.repos_dir.mkdir(parents=True, exist_ok=True)
    if not s.runs_uri.startswith("gs://") and s.runs_uri:
        Path(s.runs_uri).mkdir(parents=True, exist_ok=True)
    if s.staging_uri and not s.staging_uri.startswith("gs://"):
        Path(s.staging_uri).mkdir(parents=True, exist_ok=True)
    if cloud:
        missing = [n for n, v in [("COCKPIT_GCP_PROJECT", s.gcp_project), ("COCKPIT_WORK_DIR", s.work_dir),
                                  ("COCKPIT_RUNS_URI", s.runs_uri), ("COCKPIT_HEAD_IMAGE", s.head_image),
                                  ("COCKPIT_INGEST_URL", os.environ.get("COCKPIT_INGEST_URL"))] if not v]
        if missing:
            raise RuntimeError(f"Cloud mode needs: {', '.join(missing)}")
    return s
