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
import secrets
import tempfile


_RUN = re.compile(r"run-\d{8}-\d{6}-[a-f0-9]{8}\Z")
_RELEASE_KEYS = ("tag", "productCommit", "manifestSha256")


def _local_home():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "Sim-BIM-Agent"


def machine_id():
    """Opaque, persistent owner for this Windows profile, never copied with the project."""
    path = _local_home() / "parcel-machine.json"
    if not path.is_file():
        _publish_once(path, {"id": secrets.token_hex(16)})
    value = _json(path)["id"]
    if not re.fullmatch("[a-f0-9]{32}", value):
        raise ValueError("Invalid local machine identifier")
    return value


def foreign_running(workspace):
    """A cloud copy of a supervisor's lock cannot indicate that the process has stopped."""
    if not workspace:
        return False
    workspace = Path(workspace)
    if (workspace.parent.name != "工作区" or not re.fullmatch(r"KB-\d{3}", workspace.name)
            or not (workspace.parent.parent / "地块程序/installation.json").is_file()):
        return False
    for directory in (workspace / "runs").glob("run-*"):
        if not _RUN.fullmatch(directory.name) or not directory.is_dir():
            continue
        try:
            status = _json(directory / "status.json")
            if status["status"] != "running":
                continue
            receipt = _json(_receipt_path(workspace, directory.name))
            if (receipt.get("machineId") != machine_id() or receipt.get("unitId") != workspace.name
                    or receipt.get("runId") != directory.name):
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # A partially synced run is not safe to open in the authoring workbench.
            return True
    return False


def _json(path):
    return json.loads(path.read_bytes())


def read_releases():
    """The per-machine record is written only when a Git release is installed."""
    try:
        data = _json(_local_home() / "official-releases.json")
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


def _publish_once(path, row):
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


def _project_release(receipt, row):
    key = hashlib.sha256(row["tag"].encode()).hexdigest()
    path = receipt.parent.parent / "发行信息" / (key + ".json")
    if path.resolve() != path:
        raise ValueError("Unexpected linked release metadata")
    return path


def _new_receipt(path, directory, release, *, launched=False):
    # The project carries version provenance for offline history, never installation
    # locations, credentials or the authority to start an executable.
    row = {key: release[key] for key in _RELEASE_KEYS}
    if not _publish_once(_project_release(path, row), row):
        raise ValueError("Conflicting project release identity")
    row.update(unitId=directory.parent.parent.name, runId=directory.name,
               inputSha256=_hash(directory / "input.json"))
    if launched:
        row["machineId"] = machine_id()
    return _publish_once(path, row)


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
    return _new_receipt(_receipt_path(workspace, run_id), directory, trusted, launched=True)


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
            local = read_releases()["releases"]
            # A previous release may never have been installed on this computer.
            # A locally verified tag always wins, even in a conflicting synced copy.
            release = local[row["tag"]] if row["tag"] in local else _json(_project_release(receipt, row))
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
