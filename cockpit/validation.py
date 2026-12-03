"""Pre-run validation against the pipeline's own JSON schemas.

1. Parameters vs nextflow_schema.json (JSON Schema draft-07 or 2020-12), with
   schema defaults filled in, so only real problems are reported.
2. Paths: inputs marked ``exists`` must exist; local paths can't work in cloud mode.
3. Samplesheets: every row vs the input's ``schema`` (e.g. assets/schema_input.json):
   types, patterns, enums, required columns, uniqueness and file existence.
4. Friendly warnings: unknown profiles, output folder already has files.
"""
from __future__ import annotations

import csv
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor

from jsonschema import Draft7Validator, Draft202012Validator

PATH_FORMATS = {"file-path", "directory-path", "path"}
REMOTE = ("gs://", "s3://", "az://", "http://", "https://", "ftp://")
BUILTIN_PROFILES = {"docker", "singularity", "podman", "conda", "mamba", "apptainer", "test", "test_full",
                    "wave", "charliecloud", "shifter", "arm", "gitpod", "debug", "gpu", "google"}
MAX_ROW_ERRORS = 60
MAX_FILE_CHECKS = 400


def _validator(schema: dict):
    cls = Draft202012Validator if "2020-12" in str(schema.get("$schema", "")) or "$defs" in schema else Draft7Validator
    return cls(schema)


def _groups(schema: dict) -> list[dict]:
    groups = list((schema.get("$defs") or schema.get("definitions") or {}).values())
    if schema.get("properties"):
        groups.append(schema)
    return groups


def param_specs(schema: dict) -> dict[str, dict]:
    out = {}
    for g in _groups(schema):
        for k, spec in (g.get("properties") or {}).items():
            out[k] = spec
    return out


def defaults(schema: dict) -> dict:
    return {k: s["default"] for k, s in param_specs(schema).items() if "default" in s and s["default"] is not None}


def _humanize(err, spec: dict | None) -> str:
    if spec and spec.get("errorMessage"):
        return spec["errorMessage"]
    v = err.validator
    if v == "required":
        return "Required"
    if v == "enum":
        return "Must be one of: " + ", ".join(map(str, err.validator_value))
    if v == "pattern":
        return f"Doesn't match the expected format ({err.validator_value})"
    if v == "type":
        return f"Must be a {err.validator_value}"
    if v in ("minimum", "exclusiveMinimum"):
        return f"Must be at least {err.validator_value}"
    if v in ("maximum", "exclusiveMaximum"):
        return f"Must be at most {err.validator_value}"
    if v == "anyOf" or v == "oneOf":
        return "Doesn't match any allowed form"
    return err.message


def _missing_name(err) -> str | None:
    m = re.match(r"'([^']+)' is a required property", err.message)
    return m.group(1) if m else None


def _coerce(value: str, spec: dict):
    t = spec.get("type")
    types = t if isinstance(t, list) else [t]
    try:
        if "integer" in types and re.fullmatch(r"-?\d+", value):
            return int(value)
        if "number" in types and re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", value):
            return float(value)
        if "boolean" in types and value.lower() in ("true", "false"):
            return value.lower() == "true"
    except ValueError:
        pass
    return value


def parse_sheet(text: str, name: str) -> list[dict]:
    low = name.lower()
    if low.endswith(".json"):
        data = json.loads(text)
        return data if isinstance(data, list) else []
    if low.endswith((".yml", ".yaml")):
        try:
            import yaml
        except ImportError as exc:
            raise ValueError("YAML samplesheets can't be checked here (PyYAML missing)") from exc
        data = yaml.safe_load(text)
        return data if isinstance(data, list) else []
    delim = "\t" if low.endswith(".tsv") else ","
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()}
            for row in csv.DictReader(io.StringIO(text), delimiter=delim)]


class Report:
    def __init__(self):
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.checked = {"params": 0, "samplesheet_rows": 0, "files": 0}

    def error(self, param: str, message: str, **extra):
        self.errors.append({"param": param, "message": message, **extra})

    def warn(self, param: str, message: str, **extra):
        self.warnings.append({"param": param, "message": message, **extra})

    def as_dict(self) -> dict:
        return {"ok": not self.errors, "errors": self.errors, "warnings": self.warnings, "checked": self.checked}


def _check_exists(storage, uris: list[str]) -> dict[str, bool | None]:
    uris = list(dict.fromkeys(uris))[:MAX_FILE_CHECKS]
    with ThreadPoolExecutor(max_workers=16) as pool:
        return dict(zip(uris, pool.map(storage.exists, uris)))


def validate_samplesheet(rep: Report, storage, param: str, uri: str, sheet_schema: dict) -> None:
    try:
        text = storage.read_text(uri, 5_000_000)
    except Exception as exc:
        rep.warn(param, f"Couldn't open the samplesheet to check it: {exc}")
        return
    try:
        rows = parse_sheet(text, uri)
    except Exception as exc:
        rep.error(param, f"The samplesheet can't be read: {exc}")
        return
    items = sheet_schema.get("items") or {}
    if "$defs" in sheet_schema or "definitions" in sheet_schema:
        items = {**items, **{k: sheet_schema[k] for k in ("$defs", "definitions") if k in sheet_schema}}
    props = items.get("properties") or {}
    rep.checked["samplesheet_rows"] = len(rows)
    if not rows:
        rep.error(param, "The samplesheet has no rows")
        return
    header = set(rows[0].keys())
    missing_cols = [c for c in items.get("required", []) if c not in header]
    for c in missing_cols:
        rep.error(param, f"Column '{c}' is missing from the samplesheet", column=c)
    unknown = sorted(header - set(props)) if props else []
    if unknown:
        rep.warn(param, f"Columns not in the pipeline's samplesheet schema will be ignored: {', '.join(unknown)}")
    validator = _validator({**items, "$schema": sheet_schema.get("$schema", "")})
    n_err = 0
    for i, raw in enumerate(rows):
        row = {k: _coerce(v, props.get(k, {})) if isinstance(v, str) else v
               for k, v in raw.items() if v not in ("", None)}
        for err in validator.iter_errors(row):
            col = err.path[0] if err.path else _missing_name(err)
            if col in missing_cols:
                continue
            if n_err < MAX_ROW_ERRORS:
                rep.error(param, _humanize(err, props.get(col)), row=i + 1, column=col)
            n_err += 1
    if n_err > MAX_ROW_ERRORS:
        rep.error(param, f"…and {n_err - MAX_ROW_ERRORS} more samplesheet problems")
    # uniqueness (nf-schema: top-level uniqueEntries, or per-column "unique")
    combos = [sheet_schema.get("uniqueEntries")] if sheet_schema.get("uniqueEntries") else []
    combos += [[c] for c, s in props.items() if s.get("unique") is True]
    combos += [[c, *s["unique"]] for c, s in props.items() if isinstance(s.get("unique"), list)]
    for combo in combos:
        seen: dict[tuple, int] = {}
        for i, r in enumerate(rows):
            key = tuple(r.get(c, "") for c in combo)
            if key in seen:
                rep.error(param, f"Duplicate {' + '.join(combo)} '{' / '.join(map(str, key))}' (also in row {seen[key]})",
                          row=i + 1, column=combo[0])
            else:
                seen[key] = i + 1
    # do the referenced files exist?
    file_cols = [c for c, s in props.items() if s.get("exists") or s.get("format") in ("file-path", "directory-path")]
    targets = [(i, c, r[c]) for i, r in enumerate(rows) for c in file_cols if r.get(c)]
    found = _check_exists(storage, [t[2] for t in targets])
    rep.checked["files"] += len(found)
    unknown_n = 0
    for i, c, uri_ in targets:
        state = found.get(uri_)
        if state is False:
            rep.error(param, f"File not found: {uri_}", row=i + 1, column=c)
        elif state is None:
            unknown_n += 1
    if unknown_n:
        rep.warn(param, f"{unknown_n} file(s) in the samplesheet are outside the browsable storage, so they weren't checked")


def validate_launch(*, meta: dict, params: dict, profile: str, storage, settings, mode: str = "now",
                    skip: set[str] | None = None) -> dict:
    rep = Report()
    skip = skip or set()
    schema = meta.get("schema")
    user_params = {k: v for k, v in params.items() if v not in (None, "")}
    if schema:
        specs = param_specs(schema)
        merged = {**defaults(schema), **user_params}
        for k in skip:
            merged.setdefault(k, "__set_by_trigger__")
        rep.checked["params"] = len(user_params)
        try:
            validator = _validator(schema)
            errors = list(validator.iter_errors(merged))
        except Exception as exc:
            rep.warn("", f"The pipeline schema couldn't be used for validation: {exc}")
            errors = []
        for err in errors:
            name = err.path[0] if err.path else _missing_name(err)
            if name in skip:
                continue
            if name and name not in user_params and err.validator != "required":
                continue  # a schema default that fails its own schema is the pipeline's problem
            rep.error(name or "", _humanize(err, specs.get(name)))
        unknown = sorted(k for k in user_params if k not in specs and not k.startswith("validation"))
        if unknown:
            rep.warn("", f"Not in the pipeline schema (Nextflow may warn or ignore them): {', '.join('--' + u for u in unknown)}")
        # paths
        path_checks = []
        for name, spec in specs.items():
            value = user_params.get(name)
            if name in skip or not isinstance(value, str) or spec.get("format") not in PATH_FORMATS:
                continue
            if settings.is_cloud and not value.startswith(REMOTE):
                rep.error(name, "Use a gs:// path: in cloud mode the pipeline runs on Google Batch and can't see local files")
                continue
            if spec.get("format") == "file-path" and value.endswith("/"):
                rep.warn(name, "This should be a file, but the path ends with '/'")
            if spec.get("mimetype") == "text/csv" and not re.search(r"\.(csv|tsv|json|ya?ml)$", value, re.I):
                rep.warn(name, "Expected a CSV samplesheet")
            if spec.get("exists") and "*" not in value:
                path_checks.append((name, value))
        found = _check_exists(storage, [v for _, v in path_checks])
        rep.checked["files"] += len(found)
        for name, value in path_checks:
            if found.get(value) is False:
                rep.error(name, f"Not found: {value}")
            elif found.get(value) is None:
                rep.warn(name, "Outside the browsable storage, so its existence wasn't checked")
        # samplesheets
        for name, sheet_schema in (meta.get("input_schemas") or {}).items():
            value = user_params.get(name)
            if name in skip or not isinstance(value, str) or not sheet_schema:
                continue
            if found.get(value) is False:
                continue
            validate_samplesheet(rep, storage, name, value, sheet_schema)
        # output folder
        outdir = user_params.get("outdir")
        if isinstance(outdir, str) and "{" not in outdir and storage.is_nonempty_dir(outdir):
            rep.warn("outdir", "This folder already has files; results with the same names will be overwritten")
    else:
        rep.warn("", "This pipeline has no nextflow_schema.json, so parameters can't be checked before launch")
    if profile:
        known = set(meta.get("profiles") or []) | BUILTIN_PROFILES
        for p in [x.strip() for x in profile.split(",") if x.strip()]:
            if meta.get("profiles") and p not in known:
                rep.warn("", f"Profile '{p}' isn't defined in the pipeline's nextflow.config")
    return rep.as_dict()
