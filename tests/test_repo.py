"""Repository hygiene: the scripts the README tells people to run must stay executable."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", ["nf-sluice.sh", "deploy/gcp/deploy.sh", "deploy/vm/install.sh",
                                    "nf_sluice/demo/fake_nextflow.py"])
def test_script_is_executable(script):
    assert os.access(ROOT / script, os.X_OK), f"{script} lost its execute bit: run `git update-index --chmod=+x {script}`"


def test_ui_loads_nothing_from_other_sites():
    """Bundled fonts and scripts only: no third-party requests from users' browsers (privacy, offline clusters)."""
    import re
    static = ROOT / "nf_sluice" / "static"
    html = (static / "index.html").read_text()
    assert not re.search(r'<(?:link|script)[^>]+(?:href|src)="(?:https?:)?//', html)
    for css in static.rglob("*.css"):
        assert not re.search(r"(?:url\(|@import)\s*['\"]?(?:https?:)?//", css.read_text()), css
