"""The `nf-sluice` command.

    nf-sluice demo                 try the app with a simulated Nextflow (no Java or cloud needed)
    nf-sluice serve                run it for real (settings from SLUICE_* variables or a .env file)
    nf-sluice version
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import __version__

HERE = Path(__file__).resolve().parent
DEMO = HERE / "demo"
SAMPLES = ("LIVER_1", "LIVER_2", "BRAIN_1", "BRAIN_2")


def _uvicorn(host: str, port: int) -> int:
    try:
        import uvicorn
    except ImportError:  # pragma: no cover - dependency of the package
        print("uvicorn is missing: pip install nf-sluice", file=sys.stderr)
        return 1
    uvicorn.run("nf_sluice.main:app", host=host, port=port, log_level="info",
                proxy_headers=True, forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))
    return 0


def prepare_demo(base: Path) -> dict[str, str]:
    """Create the demo pipeline repository, FASTQ folder and simulator; return the environment."""
    if not shutil.which("git"):
        raise SystemExit("The demo needs git: install it and try again.")
    repo, bucket = base / "repo", base / "bucket" / "run_001"
    bucket.mkdir(parents=True, exist_ok=True)
    (base / "results").mkdir(exist_ok=True)
    if not (repo / ".git").exists():
        if repo.exists():
            shutil.rmtree(repo)
        shutil.copytree(DEMO / "pipeline", repo)
        git = ["git", "-c", "user.email=demo@nf-sluice", "-c", "user.name=demo", "-c", "commit.gpgsign=false"]
        for cmd in (["git", "init", "-q", "-b", "main"], git + ["add", "."], git + ["commit", "-qm", "demo"],
                    ["git", "tag", "1.2.0"]):
            subprocess.run(cmd, cwd=repo, check=True)
        for s in SAMPLES:
            for r in (1, 2):
                (bucket / f"{s}_S1_L001_R{r}_001.fastq.gz").write_text("demo\n")
    # Installed packages don't keep execute bits, so run the simulator through a small wrapper.
    sim = base / "nextflow-simulator"
    sim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{DEMO / "fake_nextflow.py"}" "$@"\n')
    sim.chmod(0o755)
    return {
        "SLUICE_ENV_FILE": os.devnull, "SLUICE_MODE": "local", "SLUICE_AUTH": "none",
        "SLUICE_DATA_DIR": str(base / "data"), "SLUICE_STORAGE_ROOTS": f"{base / 'bucket'},{base / 'results'}",
        "SLUICE_NEXTFLOW_BIN": str(sim), "SLUICE_GCP_PROJECT": "demo-project",
        "SLUICE_WORK_DIR": str(base / "work"), "SLUICE_TRIGGER_POLL_SECONDS": "10",
        "FAKE_NF_SPEED": os.environ.get("FAKE_NF_SPEED", "0.6"),
    }


def cmd_demo(args) -> int:
    base = Path(args.dir or os.environ.get("SLUICE_DEMO_DIR") or Path(tempfile.gettempdir()) / "nf-sluice-demo")
    env = prepare_demo(base)
    os.environ.update(env)
    os.environ["SLUICE_PORT"] = str(args.port)
    os.environ.setdefault("SLUICE_INGEST_URL", f"http://127.0.0.1:{args.port}")
    os.environ.setdefault("SLUICE_PUBLIC_URL", f"http://127.0.0.1:{args.port}")
    print(f"""
  nf-sluice demo, with a simulated Nextflow (nothing is sent to any cloud)

    Open        http://127.0.0.1:{args.port}
    Pipeline    {base / 'repo'}            (Pipelines -> Add pipeline)
    FASTQs      {base / 'bucket' / 'run_001'}   (New run -> Build from FASTQs)
    Results     {base / 'results'}/...          (use it as --outdir to browse results in the app)

  Press Ctrl+C to stop.
""", flush=True)
    return _uvicorn("127.0.0.1", args.port)


def cmd_serve(args) -> int:
    if args.env_file:
        os.environ["SLUICE_ENV_FILE"] = args.env_file
    host = args.host or os.environ.get("SLUICE_HOST", "127.0.0.1")
    port = args.port or int(os.environ.get("PORT") or os.environ.get("SLUICE_PORT", "8080"))
    os.environ.setdefault("SLUICE_PORT", str(port))
    if host not in ("127.0.0.1", "localhost", "::1") and os.environ.get("SLUICE_AUTH", "none") == "none" \
            and os.environ.get("SLUICE_MODE", "local") != "cloud":
        print("Warning: without sign-in (SLUICE_AUTH=none) nf-sluice only answers requests to localhost. "
              "Use an SSH tunnel, or set SLUICE_AUTH=iap.", file=sys.stderr)
    return _uvicorn(host, port)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="nf-sluice", description="Launch, schedule and watch Nextflow pipelines.")
    p.add_argument("--version", action="version", version=f"nf-sluice {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="try nf-sluice with a simulated Nextflow")
    d.add_argument("--port", type=int, default=int(os.environ.get("SLUICE_PORT", "8080")))
    d.add_argument("--dir", help="where to keep the demo's files (default: a folder in your temp directory)")
    d.set_defaults(func=cmd_demo)
    s = sub.add_parser("serve", help="run nf-sluice (settings from SLUICE_* variables or .env)")
    s.add_argument("--host", help="address to listen on (default 127.0.0.1)")
    s.add_argument("--port", type=int, help="port (default 8080)")
    s.add_argument("--env-file", help="settings file (default ./.env)")
    s.set_defaults(func=cmd_serve)
    v = sub.add_parser("version", help="print the version")
    v.set_defaults(func=lambda a: print(f"nf-sluice {__version__}") or 0)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
