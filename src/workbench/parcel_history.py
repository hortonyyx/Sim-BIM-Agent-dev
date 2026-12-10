"""Explicit, read-only registrations of independently produced parcel results."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

from src.agent.viewer_publication import VIEWER_FILENAME
from src.run_trace.privacy import public_value
from .runs import RUN_ID
from .storage import InputError, inside, read_json, resolved_path


HISTORY_ID = re.compile(r"history-[a-z0-9]+(?:-[a-z0-9]+)*")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ARTIFACTS = {VIEWER_FILENAME: "modelSha256", "trace.json": "traceSha256", "geometry.json": "geometrySha256"}


def _invalid():
    return InputError("历史成果登记与来源资料不一致。", "The historical registration does not match its sources.")


def _missing():
    return InputError("未找到该单元的历史成果。", "Historical result not found in this building.", 404)


def _valid_digest(value):
    return isinstance(value, str) and bool(_DIGEST.fullmatch(value))


@lru_cache(maxsize=64)
def _checksum(path, size, modified, changed):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _trace_directory(parcel, relative, workspace):
    """Only the user's allowlist can grant access outside the open parcel."""
    local = parcel / relative
    if workspace is None or Path(workspace) == local:
        return local
    # Compare the untrusted string lexically. Never resolve or probe a supplied
    # path (in particular a network share) before matching a configured root.
    config = read_json(Path.home() / ".sim-bim" / "parcel-trace-roots.json")
    for owner, roots in config.items():
        if Path(owner) != parcel or not isinstance(roots, list):
            continue
        for value in roots:
            base = Path(value)
            if base.is_absolute() and base / relative == Path(workspace):
                return base / relative
    return None


def _verified_bytes(path, expected):
    if not _valid_digest(expected) or resolved_path(path) != path:
        raise _invalid()
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise _invalid()
    return raw


def _input_identity(items):
    return [(a["id"], a["name"], a["kind"], a["sha256"]) for a in items]


class RegisteredHistory:
    def __init__(self, root, unit):
        identity = unit["id"]
        folder = root / "历史成果" / identity
        self.directory = folder
        self.records = {}
        self.preferred = None
        self.names = {}
        self.source_ids = []
        self.mesh_digest = None
        index = folder / "registry.json"
        if not index.is_file():
            return
        if resolved_path(index) != index:
            raise _invalid()
        info = read_json(index)
        self.source_ids = info.get("sourceObjectIds")
        self.mesh_digest = info.get("sourceMeshSha256")
        ids = unit.get("source_object_ids")
        if (info.get("schema") != "sim-bim.parcel-history.v1" or info.get("unitId") != identity
                or not isinstance(ids, list) or not ids or not isinstance(self.source_ids, list)
                or len(self.source_ids) != len(ids) or set(self.source_ids) != set(ids)
                or len(set(ids)) != len(ids) or not _valid_digest(self.mesh_digest)):
            raise _invalid()
        names = info.get("names", {})
        self.names = {lang: names[lang] for lang in ("en", "zh-CN") if isinstance(names.get(lang), str)}
        for row in info["runs"]:
            rid = row.get("id")
            completed = row.get("status") == "completed"
            if (not isinstance(rid, str) or not HISTORY_ID.fullmatch(rid) or rid in self.records
                    or row.get("status") not in ("completed", "failed", "interrupted")
                    or not _valid_digest(row.get("traceSha256"))
                    or completed != _valid_digest(row.get("modelSha256"))
                    or completed != _valid_digest(row.get("geometrySha256"))
                    or not any(a.get("sha256") == self.mesh_digest for a in row.get("config", {}).get("inputs", []))):
                raise _invalid()
            for field in ("startedAt", "endedAt", "elapsedSeconds"):
                value = row.get(field)
                if value is not None and (type(value) not in (float, int) or not math.isfinite(value) or value < 0):
                    raise _invalid()
            self.records[rid] = row
            self.artifact(rid, "trace.json")
            if completed:
                self.artifact(rid, VIEWER_FILENAME)
                self.artifact(rid, "geometry.json")
        self.preferred = info.get("preferredRootId")
        if self.preferred is not None and self.records.get(self.preferred, {}).get("status") != "completed":
            raise _invalid()

    def nodes(self, details):
        for rid, row in self.records.items():
            finished = row.get("endedAt") or row.get("startedAt") or 0
            node = {k: row.get(k) for k in ("id", "label", "status", "startedAt", "endedAt", "elapsedSeconds")}
            node.update(parentId=None, kind="run", historical=True, editable=False, modelReady=row["status"] == "completed",
                        _finishedNs=round(finished * 1e9))
            if details:
                node["config"] = public_value(row["config"])
                node["sourceMeshSha256"] = self.mesh_digest
                node["sourceObjectIds"] = self.source_ids
                for key in ("failureCode", "messageTranslations"):
                    if row.get(key):
                        node[key] = public_value(row[key])
                if row.get("message"):
                    node["message"] = public_value(row["message"])
            yield node

    def artifact(self, run_id, name):
        if run_id not in self.records or name not in _ARTIFACTS:
            raise _missing()
        expected = self.records[run_id].get(_ARTIFACTS[name])
        path = inside(self.directory, str(Path(run_id, name)))
        if not expected or path != self.directory / run_id / name or not path.is_file():
            raise _missing()
        stat = path.stat()
        if _checksum(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != expected:
            raise _invalid()
        return path

    def trajectory(self, run_id):
        trace = read_json(self.artifact(run_id, "trace.json"))
        if not isinstance(trace.get("events"), list) or not isinstance(trace.get("meta"), dict):
            raise _invalid()
        return public_value({k: trace[k] for k in ("events", "meta")})

    def trace_source(self, run_id: str) -> Path | None:
        """Resolve a verified original for read-only inspection, or use the saved trace."""
        try:
            row = self.records[run_id]
            source = row["sourceRunId"]
            if not RUN_ID.fullmatch(source) or row["status"] != "completed":
                return None
            audit_path = self.directory / run_id / "verification.json"
            if resolved_path(audit_path) != audit_path:
                return None
            audit = read_json(audit_path)
            if audit["originalRun"] != source:
                return None
            relative = Path("工作区", self.directory.name, "runs", source)
            directory = _trace_directory(self.directory.parents[1], relative, audit.get("workspace"))
            if directory is None or resolved_path(directory) != directory:
                return None

            # Offline recovery preserves the failed run and its original hashes.
            recovered = audit.get("originalStatus") == "failed"
            status_hash = audit["originalStatusSha256" if recovered else "statusSha256"]
            terminal_hash = audit["originalTerminalSha256" if recovered else "terminalSha256"]
            status = json.loads(_verified_bytes(directory / "status.json", status_hash))
            if status["id"] != source or status["status"] != ("failed" if recovered else "completed"):
                return None
            _verified_bytes(directory / "production/control/terminal.json", terminal_hash)
            frozen = directory / "input.json"
            if recovered and "inputSha256" not in audit:
                if resolved_path(frozen) != frozen:
                    return None
                draft = read_json(frozen)
            else:
                draft = json.loads(_verified_bytes(frozen, audit["inputSha256"]))
            assets = [a for block in draft["blocks"] for a in block["assets"]]
            if ([a["sha256"] for a in assets if a["kind"] == "mesh"] != [self.mesh_digest]
                    or _input_identity(assets) != _input_identity(row["config"]["inputs"])):
                return None
            return directory
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            # Old registrations, unavailable drives, and broken links must not
            # interfere with viewing the already verified historical artifacts.
            return None

    def geometry(self, run_id):
        if self.records.get(run_id, {}).get("status") != "completed":
            return None
        data = read_json(self.artifact(run_id, "geometry.json"))
        if data.get("unit") != self.directory.name:
            raise _invalid()
        return data
