import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from nf_sluice.cron import Cron, CronError
from nf_sluice.dag import match_process, parse_mermaid
from nf_sluice.pipelines import parse_profiles, repo_url, validate_params
from nf_sluice.samplesheet import pair_fastqs, to_csv
from nf_sluice.store import SqliteStore


def test_cron_next_and_timezone():
    tz = ZoneInfo("Europe/Budapest")
    start = datetime(2026, 12, 2, 22, 30, tzinfo=tz).timestamp()
    nxt = datetime.fromtimestamp(Cron("0 2 * * *", "Europe/Budapest").next_after(start), tz)
    assert (nxt.day, nxt.hour, nxt.minute) == (3, 2, 0)
    wk = datetime.fromtimestamp(Cron("30 6 * * 1-5", "UTC").next_after(
        datetime(2026, 12, 4, 7, 0, tzinfo=ZoneInfo("UTC")).timestamp()), ZoneInfo("UTC"))
    assert wk.weekday() == 0 and wk.hour == 6 and wk.minute == 30  # Friday 07:00 -> Monday
    assert len(Cron("*/15 * * * *").upcoming(time.time(), 4)) == 4
    assert Cron("@daily").next_after(start) > start


@pytest.mark.parametrize("bad", ["", "* * *", "61 * * * *", "* * * * mon-xyz", "*/0 * * * *"])
def test_cron_rejects(bad):
    with pytest.raises(CronError):
        Cron(bad)


def test_samplesheet_pairs_lanes_and_single_end():
    uris = [f"gs://b/run/{n}" for n in [
        "S1_S1_L001_R1_001.fastq.gz", "S1_S1_L001_R2_001.fastq.gz",
        "S1_S1_L002_R1_001.fastq.gz", "S1_S1_L002_R2_001.fastq.gz",
        "ctrl_1.fq.gz", "ctrl_2.fq.gz", "single.fastq.gz", "orphan_R2.fastq.gz", "notes.txt"]]
    r = pair_fastqs(uris)
    samples = [row["sample"] for row in r["rows"]]
    assert samples.count("S1") == 2 and "ctrl" in samples and "single" in samples
    assert r["paired"] == 3 and r["single"] == 1
    assert any("no matching R1" in w for w in r["warnings"])
    csv = to_csv(r["rows"], {"strandedness": "auto"})
    assert csv.splitlines()[0] == "sample,fastq_1,fastq_2,strandedness"


MERMAID = """flowchart TB
    subgraph " "
    v0["Channel.fromPath"]
    end
    subgraph NFCORE_X:X
    v1([FASTQC])
    v2(( ))
    v3([MULTIQC])
    end
    subgraph NFCORE_X:X:ALIGN
    v4([FASTQC])
    end
    v0 --> v1
    v0 -->|reads| v4
    v1 --> v2
    v4 --> v2
    v2 --> v3
"""


def test_mermaid_collapses_operators_and_scopes():
    dag = parse_mermaid(MERMAID)
    labels = {n["id"]: n["fqn"] for n in dag["nodes"]}
    assert labels["v1"] == "NFCORE_X:X:FASTQC" and labels["v4"] == "NFCORE_X:X:ALIGN:FASTQC"
    edges = {(e["from"], e["to"]) for e in dag["edges"]}
    assert ("v1", "v3") in edges and ("v4", "v3") in edges and ("v0", "v1") in edges
    assert "v2" not in labels
    assert match_process(dag, "NFCORE_X:X:ALIGN:FASTQC") == "v4"
    assert match_process(dag, "NFCORE_X:X:FASTQC") == "v1"


def test_parse_profiles():
    cfg = """
    params { x = 1 }
    profiles {
        // comment { not a profile }
        docker { docker.enabled = true }
        test      { includeConfig 'conf/test.config' }
        gcb {
            process { executor = 'google-batch' }
        }
    }
    """
    assert parse_profiles(cfg) == ["docker", "test", "gcb"]


def test_repo_url():
    assert repo_url("nf-core/rnaseq") == "https://github.com/nf-core/rnaseq"
    assert repo_url("https://gitlab.com/a/b") == "https://gitlab.com/a/b"


def test_validate_params():
    schema = {"$defs": {"io": {"required": ["input"], "properties": {
        "input": {"type": "string", "pattern": r"\.csv$"}, "n": {"type": "integer"},
        "mode": {"type": "string", "enum": ["a", "b"]}}}}}
    assert validate_params(schema, {"input": "x.csv", "n": 3, "mode": "a"}) == []
    errs = validate_params(schema, {"n": "3", "mode": "c"})
    assert any("required" in e for e in errs) and any("integer" in e for e in errs) and any("one of" in e for e in errs)


def test_sqlite_store_roundtrip(tmp_path):
    s = SqliteStore(tmp_path / "x.db")
    s.set("runs", "a", {"status": "queued", "created_at": 2, "params": {"x": [1, 2]}})
    s.set("runs", "b", {"status": "running", "created_at": 1})
    s.patch("runs", "a", {"status": "running"})
    assert [r["id"] for r in s.query("runs", {"status": "running"}, order_by="created_at")] == ["b", "a"]
    s.task_patch("a", 1, {"status": "RUNNING"})
    t0 = time.time()
    s.task_patch("a", 1, {"status": "COMPLETED", "realtime": 10})
    assert s.task_get("a", 1)["status"] == "COMPLETED"
    assert len(s.tasks("a", updated_since=t0 - 1)) == 1
    s.audit("me", "x.y", "a")
    assert s.query("audit")[0]["action"] == "x.y"
