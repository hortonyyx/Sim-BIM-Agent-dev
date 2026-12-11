"""Bind runs in a parcel's building workspaces to a locally verified product release.

Also imported by the official workbench host, outside either application's packages.
Keep this module independent of both applications and their Python environments.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


_RUN = re.compile(r"run-\d{8}-\d{6}-[a-f0-9]{8}\Z")
_RELEASE_KEYS = ("tag", "productCommit", "manifestSha256")


def _json(path):
    return json.loads(path.read_bytes())


def read_releases():
    """The per-machine record is written only when a Git release is installed."""
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    try:
        data = _json(local / "Sim-BIM-Agent/official-releases.json")
        if data["schema"] == "sim-bim-official-releases.v1" and isinstance(data["releases"], dict):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"activeTag": None, "releases": {}}


def _release_matches(row, release):
    if not isinstance(release, dict) or not isinstance(row.get("tag"), str) or not row["tag"].strip():
        return False
    if (not re.fullmatch("[a-f0-9]{40}", str(row.get("productCommit"))) or
            not re.fullmatch("[a-f0-9]{64}", str(row.get("manifestSha256")))):
        return False
    return all(row[key] == release.get(key) for key in _RELEASE_KEYS)


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _receipt_path(workspace, run_id):
    root = workspace.parent.parent
    path = root / "正式跑测登记" / workspace.name / (run_id + ".json")
    if path.resolve() != path:
        raise ValueError("Run receipt is outside its project directory")
    return path


def _new_receipt(path, directory, release):
    # Publish a complete file exactly once. A retry or concurrent cold scan
    # cannot replace the original input digest or relabel an existing run.
    row = {key: release[key] for key in _RELEASE_KEYS}
    row.update(unitId=directory.parent.parent.name, runId=directory.name,
               inputSha256=_hash(directory / "input.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        stream.write((json.dumps(row, indent=2) + "\n").encode("utf-8"))
    try:
        try:
            if os.name == "nt":
                pending.rename(path)  # Windows rename never replaces an existing file.
            else:
                os.link(pending, path)
        except FileExistsError:
            existing = _json(path)
            return existing if existing == row else None
        return row
    finally:
        pending.unlink(missing_ok=True)


def record_launch(workspace: Path, run_id: str, release: dict):
    """Called at native run creation in a verified official workbench process."""
    workspace = Path(workspace).absolute()
    if (workspace.parent.name != "工作区" or not re.fullmatch(r"KB-\d{3}", workspace.name)
            or not _RUN.fullmatch(run_id) or workspace != workspace.resolve()):
        return None
    root = workspace.parent.parent
    program = root / "地块程序/installation.json"
    if not program.is_file():
        return None
    selected = _json(root / "筛选清单.json")
    if (_json(program).get("schema") != "sim-bim-kowloon-parcel-install.v1"
            or selected.get("schema") != "sim-bim.kowloon-sample.v1" or workspace.name not in selected["retained"]):
        return None
    trusted = read_releases()["releases"].get(release.get("tag"))
    if not _release_matches(release, trusted):
        return None
    directory = workspace / "runs" / run_id
    if (directory / "input.json").resolve() != directory / "input.json":
        return None
    return _new_receipt(_receipt_path(workspace, run_id), directory, trusted)


def release_record(directory):
    """Read a receipt; recover a native model run from its original product freeze."""
    workspace = directory.parent.parent
    try:
        receipt = _receipt_path(workspace, directory.name)
        frozen = directory / "input.json"
        if frozen.resolve() != frozen:
            return None
        if receipt.is_file():
            row = _json(receipt)
            release = read_releases()["releases"].get(row["tag"])
            if (row.get("unitId") == workspace.name and row.get("runId") == directory.name
                    and _release_matches(row, release) and _hash(frozen) == row.get("inputSha256")):
                return row
            return None
        # A pre-freeze failure or local-only Edit has no on-disk release identity.
        # Only the official host can witness such a launch.
        evidence = directory / "production/shared/freeze.json"
        case = directory / "case.json"
        if not evidence.is_file() or evidence.resolve() != evidence or case.resolve() != case:
            return None
        plan = _json(case)
        if (plan["batch_id"] != directory.name or Path(plan["input_root"]) != directory / "inputs"
                or Path(plan["run_root"]) != directory or len(plan["cases"]) != 1
                or plan["cases"][0]["case_id"] != directory.name):
            return None
        snapshot = _json(evidence)
        identities = (snapshot["source_commit"], snapshot["domain"]["version_id"], snapshot["runtime"]["version_id"])
        matches = [r for r in read_releases()["releases"].values()
                   if (r["sourceCommit"], r["domainVersion"], r["runtimeVersion"]) == identities]
        if len(matches) == 1 and _release_matches(matches[0], matches[0]):
            return _new_receipt(receipt, directory, matches[0])
    except (OSError, ValueError, IndexError, AttributeError, KeyError, TypeError):
        pass
    return None
