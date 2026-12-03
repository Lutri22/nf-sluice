import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:  # real FastAPI if installed, otherwise the test shim
    import fastapi  # noqa: F401
except ImportError:
    sys.path.insert(0, str(ROOT / "devtools" / "fastapi_shim"))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def demo_repo(tmp_path_factory) -> Path:
    repo = tmp_path_factory.mktemp("repo") / "rnaseq-lite"
    shutil.copytree(ROOT / "nf_sluice" / "demo" / "pipeline", repo)
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(git + ["add", "."], cwd=repo, check=True)
    subprocess.run(git + ["commit", "-qm", "init"], cwd=repo, check=True)
    subprocess.run(["git", "tag", "1.2.0"], cwd=repo, check=True)
    return repo


@pytest.fixture(scope="session")
def server(tmp_path_factory, demo_repo):
    """A real uvicorn server, so head jobs (subprocesses) can call back over HTTP."""
    import uvicorn

    base = tmp_path_factory.mktemp("sluice")
    bucket = base / "bucket"
    bucket.mkdir()
    port = _free_port()
    os.environ.update({
        "SLUICE_ENV_FILE": str(base / "none.env"),
        "SLUICE_DATA_DIR": str(base / "data"),
        "SLUICE_NEXTFLOW_BIN": str(ROOT / "nf_sluice" / "demo" / "fake_nextflow.py"),
        "SLUICE_STORAGE_ROOTS": str(bucket),
        "SLUICE_PORT": str(port),
        "SLUICE_INGEST_URL": f"http://127.0.0.1:{port}",
        "SLUICE_GCP_PROJECT": "test-project",
        "SLUICE_WORK_DIR": str(base / "work"),
        "SLUICE_TRIGGER_POLL_SECONDS": "0",
        "FAKE_NF_SPEED": "8",
    })
    from nf_sluice.main import create_app
    app = create_app(heartbeat=False)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}", "app": app, "bucket": bucket, "repo": demo_repo}
    srv.should_exit = True
    t.join(timeout=5)
