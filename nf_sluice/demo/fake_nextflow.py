#!/usr/bin/env python3
"""A stand-in for the `nextflow` binary, for demos and tests without Java/GCP.

It understands just enough of the CLI that nf-sluice's head job uses
(pull, run -preview -with-dag, run with the weblog URL in its config ...) and simulates an
RNA-seq-like pipeline, posting realistic weblog events. Set FAKE_NF_SPEED to
speed it up (default 1.0 ≈ 30 s per run) and pass --fail_at PROCESS via params
to simulate a failure.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import random
import signal
import sys
import time
import urllib.request
import uuid
from pathlib import Path

PROCESSES = [
    ("DEMO:PREPARE_GENOME:GTF2BED", "per_run", 1, 2),
    ("DEMO:FASTQC", "per_sample", 2, 4),
    ("DEMO:TRIMGALORE", "per_sample", 4, 8),
    ("DEMO:ALIGN_STAR:STAR_ALIGN", "per_sample", 8, 32),
    ("DEMO:ALIGN_STAR:SAMTOOLS_SORT", "per_sample", 2, 8),
    ("DEMO:QUANTIFY_SALMON:SALMON_QUANT", "per_sample", 6, 16),
    ("DEMO:MULTIQC", "per_run", 1, 4),
]
MERMAID = """flowchart TB
    subgraph " "
    v0["Channel.fromList"]
    v1["genome.gtf"]
    end
    subgraph DEMO:PREPARE_GENOME
    v2([GTF2BED])
    end
    subgraph DEMO
    v3([FASTQC])
    v4([TRIMGALORE])
    v9(( ))
    v10([MULTIQC])
    end
    subgraph DEMO:ALIGN_STAR
    v5([STAR_ALIGN])
    v6([SAMTOOLS_SORT])
    end
    subgraph DEMO:QUANTIFY_SALMON
    v7([SALMON_QUANT])
    end
    v1 --> v2
    v0 --> v3
    v0 --> v4
    v4 -->|ch_trimmed| v5
    v2 --> v5
    v5 --> v6
    v4 --> v7
    v3 --> v9
    v6 --> v9
    v7 --> v9
    v9 --> v10
"""

stop = False

# (cores actually used, fraction of requested memory used) per process: drives tuning demos
USAGE = {"GTF2BED": (0.9, 0.3), "FASTQC": (1.0, 0.12), "TRIMGALORE": (3.6, 0.25), "STAR_ALIGN": (7.7, 0.93),
         "SAMTOOLS_SORT": (1.1, 0.35), "SALMON_QUANT": (5.7, 0.3), "MULTIQC": (0.9, 0.45)}


def write_task_files(t, failed):
    wd = t.get("workdir", "")
    if wd.startswith(("gs://", "s3://")):
        return
    d = Path(wd)
    d.mkdir(parents=True, exist_ok=True)
    short = t["process"].split(":")[-1]
    (d / ".command.sh").write_text(f"#!/bin/bash -euo pipefail\n{short.lower()} \\\n    --threads {t['cpus']} \\\n"
                                   f"    --sample {t.get('tag') or 'all'} \\\n    --out {t.get('tag') or 'out'}.result\n")
    (d / ".command.out").write_text(f"{short} starting for {t.get('tag')}\nprocessed 1,204,331 reads\n")
    if failed:
        err = ("EXITING because of fatal ERROR: not enough memory for BAM sorting:\n"
               "SOLUTION: re-run STAR with at least --limitBAMsortRAM 34359738368\n"
               f"Dec 03 06:12:44 ...... FATAL ERROR, exiting\n/bin/bash: line 1: 431 Killed  STAR --runThreadN {t['cpus']}\n")
    else:
        err = "WARNING: deprecated option --foo, using --bar\n"
    (d / ".command.err").write_text(err)
    (d / ".command.log").write_text((d / ".command.out").read_text() + err)
    (d / ".exitcode").write_text("137" if failed else "0")


def _sig(*_):
    global stop
    stop = True


def arg(args, name, default=None):
    if name in args:
        i = args.index(name)
        return args[i + 1] if i + 1 < len(args) else default
    return default


def post(url, payload):
    if not url:
        return
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=5).read()
    except Exception as exc:
        print(f"WARN weblog post failed: {exc}", file=sys.stderr)


def write_results(outdir, samples):
    """An nf-core-style output folder, so the demo's Results tab has something to show."""
    if not outdir or "://" in outdir:
        return
    out = Path(outdir)
    try:
        for d in ("multiqc/star_salmon", "salmon", "star_salmon/bigwig", "pipeline_info"):
            (out / d).mkdir(parents=True, exist_ok=True)
        rows = "".join(f"<tr><td>{s}</td><td>{random.randint(18, 42)} M</td><td>{random.uniform(85, 96):.1f}%</td></tr>"
                       for s in samples)
        (out / "multiqc/star_salmon/multiqc_report.html").write_text(
            "<!doctype html><title>MultiQC report (demo)</title><body style='font-family:sans-serif'>"
            "<h1>MultiQC report</h1><p>Simulated by nf-sluice's demo.</p><table border=1 cellpadding=6>"
            f"<tr><th>Sample</th><th>Reads</th><th>Aligned</th></tr>{rows}</table></body>")
        genes = [("ENSG00000075624", "ACTB"), ("ENSG00000111640", "GAPDH"), ("ENSG00000163631", "ALB"),
                 ("ENSG00000148773", "MKI67"), ("ENSG00000132639", "SNAP25")]
        header = "gene_id\tgene_name\t" + "\t".join(samples) + "\n"
        (out / "salmon/salmon.merged.gene_counts.tsv").write_text(header + "".join(
            f"{g}\t{n}\t" + "\t".join(str(random.randint(0, 30000)) for _ in samples) + "\n" for g, n in genes))
        for s in samples:
            (out / f"star_salmon/{s}.markdup.sorted.bam").write_bytes(os.urandom(random.randint(200, 900) * 1024))
            (out / f"star_salmon/bigwig/{s}.forward.bigWig").write_bytes(os.urandom(random.randint(50, 200) * 1024))
        (out / "pipeline_info/software_versions.yml").write_text("Workflow:\n  Nextflow: 25.10.0\n  demo/rnaseq-lite: 1.2.0\n")
    except OSError:
        pass  # results are a demo nicety; never fail the run over them


def main(argv):
    if not argv:
        return 0
    logfile = None
    if argv[0] == "-log":
        logfile, argv = argv[1], argv[2:]
    cmd, args = argv[0], argv[1:]
    if cmd in ("pull", "info", "-v", "-version"):
        print("nextflow version 25.10.0 (fake)")
        return 0
    if cmd != "run":
        print(f"fake nextflow: unsupported command {cmd}", file=sys.stderr)
        return 1
    if "-preview" in args:
        dag = arg(args, "-with-dag")
        if dag:
            Path(dag).write_text(MERMAID)
        return 0

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    speed = float(os.environ.get("FAKE_NF_SPEED", "1"))
    url = arg(args, "-with-weblog")
    if not url and arg(args, "-c") and Path(arg(args, "-c")).is_file():
        import re as _re
        m = _re.search(r"weblog\s*\{[^}]*url\s*=\s*'([^']+)'", Path(arg(args, "-c")).read_text())
        url = m.group(1) if m else None
    name = arg(args, "-name", "fake-run")
    resume = arg(args, "-resume")
    params = json.loads(Path(arg(args, "-params-file")).read_text()) if arg(args, "-params-file") else {}
    session = resume or str(uuid.uuid4())
    logf = open(logfile, "a") if logfile else None

    def say(msg):
        line = f"{dt.datetime.now():%b-%d %H:%M:%S.%f}"[:-3] + f" [main] INFO  nextflow - {msg}"
        print(msg, flush=True)
        if logf:
            logf.write(line + "\n")
            logf.flush()

    samples = ["SAMPLE_1", "SAMPLE_2", "SAMPLE_3", "SAMPLE_4"]
    sheet = params.get("input")
    if sheet and Path(str(sheet)).is_file():
        with open(sheet) as fh:
            samples = sorted({r["sample"] for r in csv.DictReader(fh)}) or samples
    fail_at = params.get("fail_at")
    work = os.environ.get("FAKE_WORKDIR", "gs://demo-bucket/work")
    cfg_file = arg(args, "-c")
    if cfg_file and Path(cfg_file).is_file():
        import re as _re
        m = _re.search(r"(?m)^workDir\s*=\s*'([^']+)'", Path(cfg_file).read_text())
        if m:
            work = m.group(1)
    say(f"N E X T F L O W  ~  version 25.10.0 (fake)")
    say(f"Launching `{args[0]}` [{name}] - revision: {arg(args, '-r', 'main')}")
    now_ms = lambda: int(time.time() * 1000)  # noqa: E731
    post(url, {"runName": name, "runId": session, "event": "started", "utcTime": dt.datetime.now(dt.timezone.utc).isoformat(),
               "metadata": {"workflow": {"sessionId": session, "runName": name, "workDir": work,
                                         "nextflow": {"version": "25.10.0"}, "resume": bool(resume)},
                            "parameters": params}})
    task_id, ok, err = 0, True, None
    for pi, (proc, kind, cpus, mem_gb) in enumerate(PROCESSES):
        if stop:
            break
        tags = samples if kind == "per_sample" else [None]
        tasks = []
        for tag in tags:
            task_id += 1
            short = proc.split(":")[-1]
            base = {"task_id": task_id, "process": proc, "name": f"{proc} ({tag})" if tag else proc, "tag": tag,
                    "hash": f"{random.randrange(16**2):02x}/{uuid.uuid4().hex[:6]}", "cpus": cpus,
                    "memory": mem_gb * 1024 ** 3, "attempt": 1, "workdir": f"{work}/{uuid.uuid4().hex[:2]}/{uuid.uuid4().hex}",
                    "native_id": f"nf-{uuid.uuid4().hex[:8]}-{now_ms()}", "machine_type": "n2-standard-8",
                    "price_model": "spot", "container": f"quay.io/biocontainers/{short.lower()}:1.0"}
            if resume and pi < 3:
                post(url, {"runName": name, "runId": session, "event": "process_completed",
                           "trace": {**base, "status": "CACHED", "submit": now_ms() - 600000,
                                     "start": now_ms() - 590000, "complete": now_ms() - 500000, "realtime": 90000,
                                     "exit": 0}})
                continue
            t = {**base, "status": "SUBMITTED", "submit": now_ms()}
            post(url, {"runName": name, "runId": session, "event": "process_submitted", "trace": t})
            tasks.append(t)
        if tasks:
            say(f"[{tasks[0]['hash']}] Submitted process > {proc.split(':')[-1]} ({len(tasks)})")
        time.sleep(0.8 / speed)
        for t in tasks:
            t.update(status="RUNNING", start=now_ms())
            post(url, {"runName": name, "runId": session, "event": "process_started", "trace": t})
        dur = random.uniform(1.5, 3.5) / speed
        deadline = time.time() + dur
        while time.time() < deadline and not stop:
            time.sleep(0.1)
        for t in tasks:
            failed = (fail_at and fail_at in t["process"] and t is tasks[-1])
            rt = now_ms() - t["start"]
            short = t["process"].split(":")[-1]
            cores, mem_frac = USAGE.get(short, (0.8, 0.5))
            t.update(status="FAILED" if failed else ("ABORTED" if stop else "COMPLETED"), complete=now_ms(),
                     realtime=rt, duration=now_ms() - t["submit"], exit=137 if failed else 0,
                     **{"%cpu": round(min(t["cpus"], cores * random.uniform(0.85, 1.05)) * 100, 1),
                        # small jitter only: each process's memory profile (e.g. STAR_ALIGN close to
                        # its limit) must hold on every run, or the right-sizing verdicts flip at random
                        "peak_rss": int(t["memory"] * min(0.99, mem_frac * random.uniform(0.97, 1.03)))})
            write_task_files(t, failed)
            post(url, {"runName": name, "runId": session, "event": "process_completed", "trace": t})
            if failed:
                ok = False
                err = f"Process `{t['process']} ({t['tag']})` terminated with an error exit status (137)"
                post(url, {"runName": name, "runId": session, "event": "error", "trace": t})
        if not ok:
            say("ERROR ~ " + err)
            break
    if stop:
        ok, err = False, "Execution aborted by user (SIGINT)"
        say("WARN  Killing running tasks")
    for f, content in (("-with-report", "<html><body><h1>Fake report</h1></body></html>"),
                       ("-with-timeline", "<html><body><h1>Fake timeline</h1></body></html>"),
                       ("-with-trace", "task_id\thash\tname\tstatus\n"),
                       ("-with-dag", MERMAID)):
        if arg(args, f):
            Path(arg(args, f)).write_text(content)
    if ok:
        write_results(params.get("outdir"), samples)
    post(url, {"runName": name, "runId": session, "event": "completed", "utcTime": dt.datetime.now(dt.timezone.utc).isoformat(),
               "metadata": {"workflow": {"success": ok, "errorMessage": err, "exitStatus": 0 if ok else 1,
                                         "duration": 30000, "sessionId": session,
                                         "stats": {"succeededCount": task_id if ok else task_id - 1,
                                                   "failedCount": 0 if ok else 1}}}})
    say("Pipeline completed successfully" if ok else "Pipeline failed")
    return 0 if ok else (130 if stop else 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
