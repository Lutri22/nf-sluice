"""The `nf-sluice` command and the package's version."""
import os
import re
import subprocess
from pathlib import Path

import pytest

from nf_sluice import __version__, cli

ROOT = Path(__file__).resolve().parents[1]


def test_version_is_the_same_everywhere():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert f"## [{__version__}]" in changelog, "add the version to CHANGELOG.md"


def test_version_command(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_demo_prepares_a_pipeline_data_and_a_runnable_simulator(tmp_path):
    env = cli.prepare_demo(tmp_path)
    repo = tmp_path / "repo"
    tags = subprocess.run(["git", "tag"], cwd=repo, capture_output=True, text=True, check=True).stdout
    assert "1.2.0" in tags and (repo / "nextflow_schema.json").exists()
    assert len(list((tmp_path / "bucket" / "run_001").glob("*.fastq.gz"))) == 8
    sim = Path(env["SLUICE_NEXTFLOW_BIN"])
    assert os.access(sim, os.X_OK)  # runs even when the package was installed without execute bits
    out = subprocess.run([str(sim), "-version"], capture_output=True, text=True)
    assert out.returncode == 0 and "version" in (out.stdout + out.stderr).lower()
    cli.prepare_demo(tmp_path)  # running it again keeps the existing demo
    assert "1.2.0" in subprocess.run(["git", "tag"], cwd=repo, capture_output=True, text=True).stdout
