import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile

import pytest

from src.agent.viewer_publication import VIEWER_FILENAME
from src.workbench import parcel_export
from src.workbench.parcel_catalog import ParcelCatalog
from src.workbench.storage import save_json


UNIT = "KB-003"
BUILD = "run-20261201-120000-abcdef00"
EDIT = "run-20261201-122000-abcdef01"
FAILED = "run-20261201-123000-abcdef02"


@pytest.fixture
def catalog(tmp_path):
    unit = {"id": UNIT, "bounds": [[1, 1, 1], [2, 2, 2]], "sha256_full_resolution": "b" * 64}
    save_json(tmp_path / "样本资料/高清建筑清单.json", {"models": [unit], "revision": "1"})
    save_json(tmp_path / "筛选清单.json", {"schema":"sim-bim.kowloon-sample.v1", "revision": "1",
                                         "retained": [UNIT], "excluded": []})
    return ParcelCatalog(tmp_path)


def add_run(catalog, identity, parent=None, status="completed"):
    path = catalog.workspace(UNIT) / "runs" / identity
    draft = {"locale": "en", "blocks": [], "taskBrief": "All floors </script><b> & units",
             "coordinator": {"model": "model-a", "provider": "chatgpt-subscription"}, "workers": []}
    if parent:
        draft["parentRunId"] = parent
    save_json(path / "input.json", draft)
    save_json(path / "status.json", {"status": status})
    if status == "completed":
        (path / VIEWER_FILENAME).write_text("<html>" + identity + "</html>")
    return path


def offline_payload(archive):
    index = archive.read("index.html").decode("utf-8")
    embedded = re.search(r"window\.ParcelOffline=(.*?);</script>", index, re.S).group(1)
    return index, json.loads(embedded)


def test_empty_parcel_export_contains_local_page(catalog):
    result = parcel_export.build_snapshot(catalog, {"units": [], "ring": []})
    try:
        with ZipFile(result) as archive:
            assert archive.namelist() == ["index.html"] and archive.testzip() is None
            index, payload = offline_payload(archive)
            assert payload["locale"] == "en" and payload["cases"][UNIT]["roots"] == []
            assert payload["geometry"] == {} and payload["overview"]["cases"][0]["nodeId"] is None
            assert '<script src="/static/' not in index and 'href="/static/parcel.css"' not in index
            assert index.index("window.ParcelOffline=") < index.index("const offline = window.ParcelOffline")
    finally:
        result.unlink()


def test_old_file_entry_opens_the_project_and_keeps_its_scene_source(catalog):
    from scripts.release.parcel_entry import write_entries
    from src.workbench.parcel_server import project_id
    from src.workbench.parcel_site import ParcelSite

    scene = {"units": [{"id": UNIT, "bounds": [[1, 1, 1], [2, 2, 2]], "glb": ""}], "ring": []}
    data = '<script type="application/json" id="parcelData">' + json.dumps(scene) + '</script>'
    asset = catalog.root / "样本资料/九龙湾底图.html"
    entry = catalog.root / "九龙湾地块.html"
    for path in (asset, entry):
        path.write_text(data, encoding="utf-8")
    add_run(catalog, BUILD)
    write_entries(catalog.root)
    page = entry.read_text(encoding="utf-8")
    assert "/api/instance/" + project_id(catalog.root) + "/mark.svg" in page
    assert "window.ParcelOffline=" in page and BUILD not in page
    assert ParcelSite(catalog.root, official=True).scene() == scene
    write_entries(catalog.root)
    assert entry.read_text(encoding="utf-8") == page
    entry.write_text("custom page", encoding="utf-8")
    with pytest.raises(ValueError, match="Unrecognized page"):
        write_entries(catalog.root)
    assert entry.read_text(encoding="utf-8") == "custom page"


def test_zip_contains_exact_models_and_filtered_paginated_history(catalog, monkeypatch):
    root = add_run(catalog, BUILD)
    edit = add_run(catalog, EDIT, BUILD)
    add_run(catalog, FAILED, BUILD, "failed")
    catalog.update(UNIT, {"revision": 0, "rootId": BUILD, "nodeId": EDIT})
    journal = edit / "production/private/dsh/session/events.jsonl"
    journal.parent.mkdir(parents=True)
    events = [{"type": "step_start", "step": 12, "turn": 1},
              {"type": "tool_call", "tool": "inspect", "callId": "c", "input": {"candidate": "c01", "secret": "private-credential"}}]
    events.extend({"type":"text", "text":f"Message {i}"} for i in range(135))
    events.extend([{"type": "tool_result", "callId": "c", "result": {"status": "ok", "counts":{"floors":4}}},
                   {"type": "text", "text": "<think>unpublished-thought</think>public tail"},
                   {"type": "step_end", "step": 12, "turn": 1, "usage":{"totalTokens": 45}}])
    journal.write_text("".join(json.dumps(i) + "\n" for i in events), encoding="utf-8")
    geometry_calls = []

    def project(path, unit):
        geometry_calls.append((path, unit["id"]))
        return {"positions": [1, 2, 3], "unit": unit["id"]}

    monkeypatch.setattr(parcel_export, "geometry_for_run", project)
    result = parcel_export.build_snapshot(catalog, {"units": [], "ring": []}, "zh-CN")
    try:
        with ZipFile(result) as archive:
            assert archive.testzip() is None
            index, payload = offline_payload(archive)
            assert payload["geometry"][UNIT]["positions"] == [1, 2, 3] and geometry_calls == [(edit, UNIT)]
            case = payload["cases"][UNIT]
            assert case["nodeId"] == EDIT and payload["locale"] == "zh-CN"
            assert all("private" not in p and "input.json" not in p for p in archive.namelist())
            assert "</script><b>" not in index
            nodes = {n["id"]: n for n in case["roots"][0]["nodes"]}
            assert set(nodes) == {BUILD, EDIT, FAILED}
            for identity, path in [(BUILD, root), (EDIT, edit)]:
                node = nodes[identity]
                assert node["traceUrl"] in archive.namelist() and node["modelUrl"] in archive.namelist()
                standalone = str(Path(node["modelUrl"]).parent / VIEWER_FILENAME).replace("\\","/")
                assert hashlib.sha256(archive.read(standalone)).digest() == hashlib.sha256((path / VIEWER_FILENAME).read_bytes()).digest()
            assert "modelUrl" not in nodes[FAILED] and nodes[FAILED]["traceUrl"] in archive.namelist()
            page = archive.read(nodes[EDIT]["traceUrl"]).decode("utf-8")
            assert "private-credential" not in page and "unpublished-thought" not in page
            trace = json.loads(re.search(r"const data = (\{.*?\});\n",page,re.S).group(1))
            assert trace["parentTrace"] and trace["meta"]["parentRunId"] == BUILD
            assert trace["node"]["config"]["taskBrief"].startswith("All floors </script>")
            assert any(e.get("text") == "Message 134" for e in trace["events"])
            tool = next(e for e in trace["events"] if e["kind"] == "tool")
            assert tool["tool"] == "inspect" and tool["args"] == {"candidate": "c01"}
            assert next(e for e in trace["events"] if e["kind"] == "step")["result"]["totalTokens"] == 45
    finally:
        result.unlink()
