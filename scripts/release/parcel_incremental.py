"""Publish one self-contained, offline regression sample per finished product run."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from src.agent.model_revision import CANDIDATE, _member
from src.run_trace.privacy import public_value
from src.workbench.parcel_catalog import ParcelCatalog, _configuration, _fields
from src.workbench.parcel_export import _trajectory
from src.workbench.parcel_receipts import read_releases, release_record
from src.workbench.runs import RUN_ID
from src.workbench.storage import read_json
from src.workbench.trace_detail import _asset


SCHEMA = "sim-bim-parcel-run.v1"


def _local(path):
    if path.resolve() != path:
        raise ValueError("Unexpected link")
    return path


def _write(archive, name, value):
    data = json.dumps(public_value(value), ensure_ascii=False, indent=2).encode()
    archive.writestr(name, data)


def _copy(archive, path, name, expected):
    data = _local(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Frozen file changed")
    value = None
    if path.suffix.lower() == ".json":
        value = json.loads(data)
        # Redacting a hashed model or declaration would break its frozen identity.
        if public_value(value) != value:
            raise ValueError("Private fields in frozen file")
    archive.writestr(name, data)
    return value


def _inputs(archive, directory, receipt):
    raw = (directory / "input.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt["inputSha256"]:
        raise ValueError("Input changed after registration")
    draft = json.loads(raw)
    frozen = _fields(draft, ("schema", "revision", "domainVersion", "runtimeVersion", "parentRunId",
                             "parentModelId", "editRequestId"))
    frozen.update(_fields(_configuration(draft, {}), ("locale", "taskBrief", "coordinator", "workers",
                                                       "thicknessCandidatesMm", "edits")))
    if "edits" not in draft:
        frozen.pop("edits")
    frozen["blocks"] = []
    declarations = []
    for i, block in enumerate(draft["blocks"]):
        assets = []
        for j, asset in enumerate(block["assets"]):
            path, _, _ = _asset(directory, f"{i}.{j}")
            value = _copy(archive, path, asset["path"], asset["sha256"])
            assets.append(_fields(asset, ("id", "number", "name", "kind", "file", "path", "sha256")))
            if asset["kind"] == "declaration":
                declarations.append({"block": block["id"], "file": asset["file"], "content": value})
        frozen["blocks"].append({**_fields(block, ("id", "number", "caption")), "assets": assets})
    if len(declarations) > 1:
        combined = {"declarations": declarations}
        if read_json(_local(directory / "inputs/building.json")) != combined:
            raise ValueError("Inconsistent declaration bundle")
        _write(archive, "inputs/building.json", combined)
    safe = public_value(frozen)
    archive.writestr("input.json", raw if safe == draft else json.dumps(safe, ensure_ascii=False, indent=2).encode())
    return draft, safe != draft


def _parent(archive, directory, draft, revision):
    root = _local(directory / "inputs/revision-parent")
    snapshot = _copy(archive, root / "snapshot.json", "inputs/revision-parent/snapshot.json", revision["snapshotSha256"])
    candidate = revision["parentCandidate"]
    if (revision["parentRun"] != draft["parentRunId"] or not RUN_ID.fullmatch(revision["parentRun"])
            or revision["parentModelId"] != draft["parentModelId"] or snapshot["candidate"] != candidate
            or snapshot["files"][f"{candidate}/source_model.json"] != revision["parentSourceSha256"]):
        raise ValueError("Inconsistent Edit parent")
    for name, digest in snapshot["files"].items():
        _copy(archive, _member(root, name), "inputs/revision-parent/" + name, digest)
    return {**_fields(revision, ("parentRun", "parentModelId", "parentCandidate", "parentSourceSha256",
                                  "parentViewerSha256", "snapshotSha256")),
            "draft": _configuration(draft, {})["edits"]}


def _result(archive, directory, status):
    path = _local(directory / "production/control/terminal.json")
    terminal = read_json(path) if path.is_file() else {}
    result = _fields(terminal, ("ended", "exit_code", "host_exit_code", "status", "delivered",
                                "model_requests", "tool_calls_reserved", "automatic_recoveries"))
    if status != "completed":
        result["failure"] = _fields(terminal.get("failure") or {}, ("category", "code", "message",
                                                                   "external", "retryable"))
        return result
    proof = terminal["proof"]
    candidate = proof["candidate"]
    hashes = proof["artifact_sha256"]
    if (terminal["delivered"] is not True or proof["origin"] != "domain_tool" or proof["tool_name"] != "finish_bim"
            or not CANDIDATE.fullmatch(candidate)):
        raise ValueError("Invalid model delivery")
    model = {}
    for file in ("source_model.json", "sim_inspection.json", "mesh_review.json"):
        name = f"{candidate}/{file}"
        if file == "mesh_review.json" and name not in hashes:
            continue
        _copy(archive, directory / "production/private/dsh/work/bim" / name, "model/" + name, hashes[name])
        model[name] = hashes[name]
    # The semantic model ID differs from the byte-level digest of source_model.json.
    result.update(candidate=candidate, modelId=proof["source_model_sha256"], artifact_sha256=model)
    return result


def _existing(dest, identity, status):
    with ZipFile(dest) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        if (_fields(manifest, identity) != identity or manifest["status"]["status"] != status["status"]
                or not {"input.json", "trajectory.json"} <= set(archive.namelist())):
            raise ValueError("Conflicting archive")
    return "existing"


def _publish(directory, dest, receipt, status):
    identity = {"schema": SCHEMA, "receipt": _fields(receipt, ("unitId", "runId", "tag", "inputSha256",
                                                               "productCommit", "manifestSha256"))}
    if dest.exists():
        return _existing(dest, identity, status)
    release = read_releases()["releases"][receipt["tag"]]
    case, = read_json(_local(directory / "case.json"))["cases"]
    if case["case_id"] != directory.name:
        raise ValueError("Wrong case")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as stream:
        pending = Path(stream.name)
    try:
        with ZipFile(pending, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            draft, redacted = _inputs(archive, directory, receipt)
            edit = "parentRunId" in draft
            manifest = {**identity, "kind": "Edit" if edit else "New Run", "inputRedacted": redacted,
                        "release": _fields(release, ("sourceCommit", "domainVersion", "runtimeVersion")),
                        "status": _fields(status, ("id", "status", "message", "parentRunId")),
                        "configuration": _configuration(draft, case),
                        "materials": _fields(case.get("materials", {}), ("images", "mesh", "building_input"))}
            if edit:
                manifest["revision"] = _parent(archive, directory, draft, case["revision"])
            manifest["result"] = _result(archive, directory, status["status"])
            _write(archive, "trajectory.json", _trajectory(directory, observe_only=True))
            _write(archive, "manifest.json", manifest)
        try:
            if os.name == "nt":
                pending.rename(dest)  # Windows never replaces an existing file.
            else:
                os.link(pending, dest)
        except FileExistsError:
            # A concurrent exporter won. Validate it exactly as on a subsequent run.
            return _existing(dest, identity, status)
        return "added"
    finally:
        pending.unlink(missing_ok=True)


def export_runs(root, output=None):
    catalog = ParcelCatalog(root, official=True)
    destination = Path(output).resolve() if output else _local(catalog.root / "跑测增量")
    counts = dict(added=0, existing=0, pending=0, errors=0)
    for unit in catalog.units():
        identity = unit["id"]
        # Never cold-scan the workspaces. Only explicitly registered runs qualify.
        for entry in sorted((catalog.root / "正式跑测登记" / identity).glob("run-*.json")):
            if not RUN_ID.fullmatch(entry.stem):
                continue
            try:
                directory = _local(catalog.workspace(identity) / "runs" / entry.stem)
                receipt = release_record(directory)
                if not receipt:
                    raise ValueError("Invalid receipt")
                status = read_json(_local(directory / "status.json"))
                if status.get("id", entry.stem) != entry.stem:
                    raise ValueError("Wrong run")
                if status["status"] not in {"completed", "failed", "cancelled", "canceled", "interrupted"}:
                    counts["pending"] += 1
                    continue
                dest = _local(destination / identity / (entry.stem + ".zip"))
                counts[_publish(directory, dest, receipt, status)] += 1
            except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, BadZipFile) as exc:
                counts["errors"] += 1
                print(f"未导出 {identity}/{entry.stem} ({type(exc).__name__})")
    return counts


def main():
    parser = argparse.ArgumentParser(description="增量导出香港地块已结束的正式跑测")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    counts = export_runs(args.root, args.output)
    print("新增 {added}，已存在 {existing}，未结束 {pending}，错误 {errors}".format(**counts))
    return int(bool(counts["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
