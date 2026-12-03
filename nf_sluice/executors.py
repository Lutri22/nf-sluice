"""Where the Nextflow head process runs.

LocalExecutor – a detached subprocess (laptop / VM). Survives app restarts.
BatchExecutor – one Google Batch job per run (Cloud Run mode, no VM needed).
Both run nf_sluice/headjob.py, so behaviour is identical apart from placement.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

from .settings import Settings

TERMINAL = {"succeeded", "failed", "cancelled"}


class ExecutorError(RuntimeError):
    pass


class LocalExecutor:
    name = "local"

    def __init__(self, s: Settings):
        self.s = s

    def submit(self, run: dict) -> dict:
        log_dir = self.s.local_runs_dir / run["id"]
        log_dir.mkdir(parents=True, exist_ok=True)
        env = {
            **os.environ,
            "SLUICE_RUN_ID": run["id"],
            "SLUICE_RUN_TOKEN": run["token"],
            "SLUICE_INGEST_URL": self.s.ingest_url,
            "SLUICE_NEXTFLOW_BIN": self.s.nextflow_bin,
            "SLUICE_HEAD_DIR": str(self.s.data_dir / "launch"),
            "SLUICE_LAUNCH_KEY": run["lineage"],
            "SLUICE_ID_TOKEN": "0",
            "PYTHONUNBUFFERED": "1",
        }
        head = Path(__file__).with_name("headjob.py")
        with open(log_dir / "head.log", "ab") as out:
            proc = subprocess.Popen([sys.executable, str(head)], env=env, stdout=out,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        return {"pid": proc.pid, "executor": "local"}

    def poll(self, run: dict) -> dict | None:
        pid = run.get("pid")
        if not pid:
            return None
        try:
            os.waitpid(pid, os.WNOHANG)  # reap if it is our child
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
            return {"alive": True}
        except ProcessLookupError:
            return {"alive": False, "state": "EXITED"}
        except PermissionError:
            return {"alive": True}

    def force_stop(self, run: dict) -> None:
        pid = run.get("pid")
        if pid:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass

    def console_url(self, run: dict) -> str | None:
        return None


class BatchExecutor:  # pragma: no cover - needs GCP
    name = "batch"
    API = "https://batch.googleapis.com/v1"

    def __init__(self, s: Settings):
        self.s = s
        self._session = None

    @property
    def session(self):
        if self._session is None:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession
            creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            self._session = AuthorizedSession(creds)
        return self._session

    def job_id(self, run: dict) -> str:
        return re.sub(r"[^a-z0-9-]", "-", f"sluice-{run['id']}".lower())[:63]

    def _parent(self) -> str:
        return f"projects/{self.s.gcp_project}/locations/{self.s.gcp_region}"

    def submit(self, run: dict) -> dict:
        s = self.s
        env = {
            "SLUICE_RUN_ID": run["id"],
            "SLUICE_RUN_TOKEN": run["token"],
            "SLUICE_INGEST_URL": s.ingest_url,
            "SLUICE_ID_TOKEN": "1",
            "NXF_OPTS": os.environ.get("SLUICE_HEAD_NXF_OPTS", "-Xms1g -Xmx3g"),
        }
        if s.nxf_ver:
            env["NXF_VER"] = s.nxf_ver
        environment: dict = {"variables": env}
        if s.scm_secret:
            secret = s.scm_secret if s.scm_secret.startswith("projects/") else \
                f"projects/{s.gcp_project}/secrets/{s.scm_secret}/versions/latest"
            environment["secretVariables"] = {"SLUICE_SCM_TOKEN": secret}
        instance = {"policy": {"machineType": s.head_machine_type, "provisioningModel": "STANDARD"}}
        alloc: dict = {"instances": [instance]}
        if s.head_service_account:
            alloc["serviceAccount"] = {"email": s.head_service_account}
        if s.batch_network or s.batch_subnet or s.batch_private_ip:
            nic = {"noExternalIpAddress": s.batch_private_ip}
            if s.batch_network:
                nic["network"] = s.batch_network
            if s.batch_subnet:
                nic["subnetwork"] = s.batch_subnet
            alloc["network"] = {"networkInterfaces": [nic]}
        body = {
            "taskGroups": [{
                "taskCount": 1,
                "taskSpec": {
                    "runnables": [{"container": {"imageUri": s.head_image}, "environment": environment}],
                    "computeResource": {"cpuMilli": 2000, "memoryMib": 4096},
                    "maxRetryCount": 0,
                    "maxRunDuration": os.environ.get("SLUICE_HEAD_MAX_RUN", "604800s"),
                },
            }],
            "allocationPolicy": alloc,
            "labels": {"sluice-run": run["id"], "sluice-role": "head"},
            "logsPolicy": {"destination": "CLOUD_LOGGING"},
        }
        r = self.session.post(f"{self.API}/{self._parent()}/jobs", params={"job_id": self.job_id(run)}, json=body)
        if r.status_code >= 300:
            raise ExecutorError(f"Batch submit failed: {r.status_code} {r.text[:500]}")
        return {"executor": "batch", "head_job": r.json().get("name")}

    def poll(self, run: dict) -> dict | None:
        r = self.session.get(f"{self.API}/{self._parent()}/jobs/{self.job_id(run)}")
        if r.status_code == 404:
            return {"alive": False, "state": "NOT_FOUND"}
        if r.status_code >= 300:
            return None
        state = r.json().get("status", {}).get("state", "STATE_UNSPECIFIED")
        return {"alive": state in ("QUEUED", "SCHEDULED", "RUNNING", "STATE_UNSPECIFIED"), "state": state}

    def force_stop(self, run: dict) -> None:
        self.session.delete(f"{self.API}/{self._parent()}/jobs/{self.job_id(run)}")

    def console_url(self, run: dict) -> str | None:
        return (f"https://console.cloud.google.com/batch/jobsDetail/regions/{self.s.gcp_region}/jobs/"
                f"{self.job_id(run)}/details?project={self.s.gcp_project}")


def make_executor(s: Settings):
    return BatchExecutor(s) if s.is_cloud else LocalExecutor(s)
