"""Turn a folder of FASTQ files into an nf-core style samplesheet."""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict

READ_RE = re.compile(
    r"^(?P<stem>.+?)(?:[._-](?:R|read)?(?P<read>[12]))(?P<suffix>(?:_\d{3})?)\.(?:fastq|fq)(?:\.gz)?$",
    re.I,
)
SINGLE_RE = re.compile(r"^(?P<stem>.+?)\.(?:fastq|fq)(?:\.gz)?$", re.I)
ILLUMINA_TAIL = re.compile(r"_S\d+(?:_L\d{3})?$")
LANE = re.compile(r"_L(\d{3})$")


def sample_name(stem: str) -> str:
    name = ILLUMINA_TAIL.sub("", stem)
    name = LANE.sub("", name)
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def pair_fastqs(uris: list[str]) -> dict:
    """Group FASTQ URIs into rows: one per (sample, lane/unit), R1/R2 paired."""
    units: dict[tuple[str, str], dict] = {}
    unpaired: list[str] = []
    for uri in sorted(uris):
        base = uri.rstrip("/").rsplit("/", 1)[-1]
        m = READ_RE.match(base)
        if m:
            key = (m["stem"], m["suffix"])
            units.setdefault(key, {})[m["read"]] = uri
            continue
        m = SINGLE_RE.match(base)
        if m:
            units.setdefault((m["stem"], ""), {})["1"] = uri
        else:
            unpaired.append(uri)
    rows, warnings = [], []
    for (stem, _suffix), reads in sorted(units.items()):
        if "2" in reads and "1" not in reads:
            warnings.append(f"{reads['2']} has no matching R1")
            continue
        rows.append({"sample": sample_name(stem), "fastq_1": reads["1"], "fastq_2": reads.get("2", "")})
    per_sample = defaultdict(int)
    for r in rows:
        per_sample[r["sample"]] += 1
    multi = [s for s, n in per_sample.items() if n > 1]
    if multi:
        warnings.append(f"{len(multi)} sample(s) have several lanes/units; nf-core pipelines merge rows "
                        f"with the same sample name")
    if unpaired:
        warnings.append(f"{len(unpaired)} file(s) did not look like FASTQ and were skipped")
    return {"rows": rows, "warnings": warnings,
            "paired": sum(1 for r in rows if r["fastq_2"]), "single": sum(1 for r in rows if not r["fastq_2"])}


def to_csv(rows: list[dict], extra: dict | None = None, columns: list[str] | None = None) -> str:
    extra = extra or {}
    columns = columns or ["sample", "fastq_1", "fastq_2", *[k for k in extra if k not in ("sample", "fastq_1", "fastq_2")]]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({**extra, **r})
    return buf.getvalue()


def schema_columns(sheet_schema: dict | None) -> tuple[list[str], dict]:
    """Column order and default values from a pipeline's samplesheet schema."""
    props = ((sheet_schema or {}).get("items") or {}).get("properties") or {}
    defaults = {k: str(v["default"]) for k, v in props.items()
                if isinstance(v, dict) and "default" in v and k not in ("sample", "fastq_1", "fastq_2")}
    return list(props), defaults
