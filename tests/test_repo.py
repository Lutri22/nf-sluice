"""Repository hygiene: the scripts the README tells people to run must stay executable."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", ["nf-sluice.sh", "deploy/gcp/deploy.sh", "deploy/vm/install.sh",
                                    "nf_sluice/demo/fake_nextflow.py"])
def test_script_is_executable(script):
    assert os.access(ROOT / script, os.X_OK), f"{script} lost its execute bit: run `git update-index --chmod=+x {script}`"
