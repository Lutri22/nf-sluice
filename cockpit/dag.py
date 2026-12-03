"""Parse Nextflow's Mermaid DAG output into a process-level graph.

Nextflow writes nodes like::

    v0["Channel.fromPath"]      source / sink
    v3([FASTQC])                process
    v4(( ))                     operator
    v0 --> v3
    v3 -->|ch_reads| v5

and wraps sub-workflows in ``subgraph NAME`` … ``end``. We keep processes plus
input sources and collapse operators, so the UI gets a readable graph.
"""
from __future__ import annotations

import re

NODE_RE = re.compile(r'^\s*(v\d+)\s*(\(\[|\(\(|\[\(|\["|\[|\(|\{)(.*?)(\]\)|\)\)|\)\]|"\]|\]|\)|\})\s*$')
EDGE_RE = re.compile(r'(v\d+)\s*-->\s*(?:\|[^|]*\|\s*)?(v\d+)')
SUBGRAPH_RE = re.compile(r'^\s*subgraph\s+(.*)$')


def parse_mermaid(text: str) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[tuple[str, str]] = []
    stack: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("flowchart", "graph", "%%", "classDef", "style")):
            continue
        sg = SUBGRAPH_RE.match(line)
        if sg:
            title = sg.group(1).strip().strip('"').strip()
            stack.append(title)
            continue
        if line == "end":
            if stack:
                stack.pop()
            continue
        for a, b in EDGE_RE.findall(line):
            edges.append((a, b))
        if "-->" in line:
            continue
        m = NODE_RE.match(line)
        if not m:
            continue
        nid, opener, label, _ = m.groups()
        label = label.strip().strip('"').strip()
        if opener == "([":
            kind = "process"
        elif opener == "((":
            kind = "operator"
        else:
            kind = "source"
        scope = ":".join(s for s in stack if s and s.strip())
        nodes[nid] = {"id": nid, "label": label, "kind": kind, "scope": scope}
    return _collapse(nodes, edges)


def _collapse(nodes: dict[str, dict], edges: list[tuple[str, str]]) -> dict:
    out_edges: dict[str, set[str]] = {n: set() for n in nodes}
    for a, b in edges:
        if a in nodes and b in nodes:
            out_edges[a].add(b)
    keep = {n for n, d in nodes.items()
            if d["kind"] == "process" or (d["kind"] == "source" and d["label"])}

    # for every kept node, walk through non-kept nodes to the next kept ones
    def reach(start: str) -> set[str]:
        seen, stack, found = set(), list(out_edges[start]), set()
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            if n in keep:
                found.add(n)
            else:
                stack.extend(out_edges.get(n, ()))
        return found

    new_edges = sorted({(a, b) for a in keep for b in reach(a) if a != b})
    # drop sources that lead nowhere relevant (e.g. dangling view/sink nodes)
    connected = {a for a, _ in new_edges} | {b for _, b in new_edges}
    result_nodes = []
    for n in sorted(keep, key=lambda x: int(x[1:])):
        d = nodes[n]
        if d["kind"] == "source" and n not in connected:
            continue
        fq = f"{d['scope']}:{d['label']}" if d["scope"] and d["kind"] == "process" else d["label"]
        result_nodes.append({**d, "fqn": fq})
    return {"nodes": result_nodes, "edges": [{"from": a, "to": b} for a, b in new_edges]}


def match_process(dag: dict | None, process: str) -> str | None:
    """Map a weblog process name (e.g. NFCORE_RNASEQ:RNASEQ:FASTQC) to a DAG node id."""
    if not dag:
        return None
    best, best_len = None, -1
    short = process.split(":")[-1]
    for n in dag.get("nodes", []):
        if n["kind"] != "process" or n["label"] != short:
            continue
        fqn = n.get("fqn", n["label"])
        if process == fqn or process.endswith(":" + fqn) or fqn.endswith(":" + process):
            score = len(fqn)
        else:
            score = 0
        if score > best_len:
            best, best_len = n["id"], score
    return best
