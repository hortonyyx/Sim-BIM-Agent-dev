import hashlib
from pathlib import Path

import pytest

from src.agent.viewer_publication import VIEWER_FILENAME
from src.workbench.parcel_history import RegisteredHistory
from src.workbench.storage import read_json, save_json


UNIT = {"id": "KB-123", "source_object_ids": ["tower"]}
RUN = "run-20260101-123456-aabbccdd"
HISTORY = "history-recovered-1"


def _write(path, data):
    save_json(path, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def config(tmp_path, monkeypatch):
    home = tmp_path / "user"
    monkeypatch.setattr(Path, "home", lambda: home)
    return home / ".sim-bim/parcel-trace-roots.json"


def _register(parcel, external=None):
    original = (external or parcel) / "工作区" / UNIT["id"] / "runs" / RUN
    folder = parcel / "历史成果" / UNIT["id"] / HISTORY
    mesh = {"id": "1", "kind": "mesh", "name": "tower.glb", "sha256": "1" * 64}
    inputs = [mesh, {"id": "2", "kind": "image", "name": "plan.png", "sha256": "2" * 64}]
    frozen = _write(original / "input.json", {"blocks": [{"assets": inputs}]})
    status = _write(original / "status.json", {"id": RUN, "status": "completed" if external else "failed"})
    terminal = _write(original / "production/control/terminal.json", {"delivered": bool(external)})
    if external:
        audit = {"workspace": str(original), "inputSha256": frozen, "statusSha256": status,
                 "terminalSha256": terminal}
    else:
        audit = {"originalStatus": "failed", "originalStatusSha256": status, "originalTerminalSha256": terminal}
    save_json(folder / "verification.json", {"originalRun": RUN, **audit})
    row = {"id": HISTORY, "sourceRunId": RUN, "status": "completed", "config": {"inputs": inputs},
           "traceSha256": _write(folder / "trace.json", {"events": [], "meta": {}}),
           "geometrySha256": _write(folder / "geometry.json", {"unit": UNIT["id"]}),
           "modelSha256": _write(folder / VIEWER_FILENAME, {})}
    save_json(folder.parent / "registry.json", {"schema": "sim-bim.parcel-history.v1", "unitId": UNIT["id"],
              "sourceObjectIds": UNIT["source_object_ids"], "sourceMeshSha256": mesh["sha256"], "runs": [row]})
    return RegisteredHistory(parcel, UNIT), original


def test_external_requires_exact_user_grant_and_matching_unit(tmp_path, config):
    parcel, other = tmp_path / "parcel", tmp_path / "other"
    history, original = _register(parcel, other)
    assert history.trace_source(HISTORY) is None
    save_json(config, {str(other): [str(other)]})
    assert history.trace_source(HISTORY) is None
    save_json(config, {parcel.as_posix(): [other.as_posix()]})
    assert history.trace_source(HISTORY) == original
    path = history.directory / HISTORY / "verification.json"
    audit = read_json(path)
    for invalid in [str(original).replace(UNIT["id"], "KB-124"), str(original.parent / ".." / "runs" / RUN),
                    str(tmp_path / "elsewhere"), "relative", str(original) + "-copy"]:
        save_json(path, {**audit, "workspace": invalid})
        assert history.trace_source(HISTORY) is None
    save_json(path, {**audit, "originalRun": "another"})
    assert history.trace_source(HISTORY) is None
    path.unlink()
    assert history.trace_source(HISTORY) is None
    assert history.trajectory(HISTORY)["events"] == []


@pytest.mark.parametrize("external", [False, True])
@pytest.mark.parametrize("name", ["status.json", "input.json", "production/control/terminal.json"])
def test_original_integrity_and_offline_recovery(tmp_path, config, external, name):
    parcel, other = tmp_path / "parcel", tmp_path / "other"
    history, original = _register(parcel, other if external else None)
    if external:
        save_json(config, {str(parcel): [str(other)]})
    assert history.trace_source(HISTORY) == original
    assert history.trace_source("history-missing") is None
    path = original / name
    data = read_json(path)
    if not external and name == "input.json":
        data["blocks"][0]["assets"][1]["sha256"] = "3" * 64
    else:
        data["changed"] = True
    save_json(path, data)
    assert history.trace_source(HISTORY) is None
    assert history.trajectory(HISTORY)["events"] == []


def test_reject_link_to_another_run(tmp_path, config):
    history, original = _register(tmp_path / "parcel")
    target = tmp_path / "outside"
    original.rename(target)
    try:
        original.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks is unavailable")
    assert history.trace_source(HISTORY) is None
