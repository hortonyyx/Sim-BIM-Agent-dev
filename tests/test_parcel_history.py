import hashlib
import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from starlette.testclient import TestClient

from src.agent.viewer_publication import VIEWER_FILENAME
from src.workbench.parcel_catalog import ParcelCatalog
from src.workbench.server import Workbench, create_app
from src.workbench.storage import InputError, save_json


UNIT = "KB-072"
OTHER = "KB-008"
FIRST = "history-t1-g0"
SECOND = "history-t2-g0"
FAILED = "history-t2-p"
OBJECTS = ["object-tower", "object-podium"]
SOURCE = "0" * 64


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def registered(tmp_path):
    models = [{"id": id, "source_object_ids": OBJECTS if id == UNIT else ["elsewhere"],
               "sha256_full_resolution": "1" * 64} for id in (UNIT, OTHER)]
    save_json(tmp_path / "样本资料/高清建筑清单.json", {"revision": "r1", "models": models})
    save_json(tmp_path / "筛选清单.json", {"schema": "sim-bim.kowloon-sample.v1", "revision": "r1",
                                           "retained": [UNIT, OTHER], "excluded": []})
    folder = tmp_path / "历史成果" / UNIT
    rows = []
    for index, rid in enumerate((FIRST, SECOND, FAILED)):
        active = rid != FAILED
        directory = folder / rid
        trace = directory / "trace.json"
        save_json(trace, {"events": [{"id": "e1", "title": "measured"}], "meta": {"model": "example"}})
        row = {"id": rid, "status": "completed" if active else "failed", "label": rid,
               "startedAt": 100 + index, "endedAt": 200 + index, "elapsedSeconds": 100,
               "config": {"inputs": [{"name": "building.glb", "kind": "mesh", "sha256": SOURCE}]},
               "traceSha256": digest(trace)}
        if active:
            model = directory / VIEWER_FILENAME
            model.write_bytes(("<html>preserved-" + rid + "</html>").encode())
            geom = directory / "geometry.json"
            save_json(geom, {"unit": UNIT, "modelId": rid, "positions": [1, 2, 3]})
            row.update(modelSha256=digest(model), geometrySha256=digest(geom))
        else:
            row.update(message="Model request failed.", failureCode="model_request_failed",
                       messageTranslations={"zh-CN": "模型请求失败", "en": "Model request failed."})
        rows.append(row)
    reg = folder / "registry.json"
    save_json(reg, {"schema": "sim-bim.parcel-history.v1", "names": {"en": "Telford House", "zh-CN": "德福大厦"},
                    "unitId": UNIT, "sourceObjectIds": OBJECTS[::-1], "sourceMeshSha256": SOURCE,
                    "preferredRootId": SECOND, "runs": rows})
    return ParcelCatalog(tmp_path)


def test_historical_catalog_ranking_and_identity(registered):
    cat = registered
    detail = cat.case(UNIT)
    assert detail["runCount"] == 3 and detail["nodeId"] == SECOND
    assert [r["id"] for r in detail["roots"]] == [SECOND, FIRST, FAILED]
    assert cat.overview()["cases"][0]["names"] == {"en": "Telford House", "zh-CN": "德福大厦"}
    failed = detail["roots"][-1]["nodes"][0]
    assert failed["historical"] and not failed["editable"] and not failed["modelReady"]
    assert failed["messageTranslations"]["en"] == "Model request failed."
    assert not (cat.workspace(UNIT) / "project.json").exists()
    assert cat.update(UNIT, {"revision": 0, "order": [FIRST, SECOND]})["nodeId"] == FIRST
    assert cat.update(UNIT, {"revision": 1, "rootId": FIRST, "nodeId": FIRST})["rootId"] == FIRST
    with pytest.raises(InputError):
        cat.update(UNIT, {"revision": 2, "order": [FAILED, SECOND, FIRST]})
    assert cat.case(OTHER)["runCount"] == 0
    reg = cat.root / "历史成果" / UNIT / "registry.json"
    data = json.loads(reg.read_text("utf-8"))
    data["sourceObjectIds"] = ["elsewhere"]
    save_json(reg, data)
    with pytest.raises(InputError):
        cat.case(UNIT)


def test_registered_trace_restores_both_tool_offsets_without_rewriting_result(registered, monkeypatch):
    from src.workbench.parcel_site import _restore_refs
    events = [{"id": "call", "ref": "1.125", "time": 12, "result": "archived"}]
    pages = {
        None: {"events": [{"id": "call", "ref": "1.0", "time": 10}], "more": True, "cursor": "next"},
        "next": {"events": [{"id": "call", "ref": "1.125", "result": "other"}], "more": False},
    }
    monkeypatch.setattr("src.workbench.parcel_site.trace_page", lambda _, cursor: pages[cursor])
    assert _restore_refs(events, registered.root)
    assert events[0]["refs"] == ["1.0", "1.125"]
    assert events[0]["started"] == 10 and events[0]["result"] == "archived"
    mismatched = [{"id": "call", "ref": "1.999"}]
    assert not _restore_refs(mismatched, registered.root)
    assert "refs" not in mismatched[0]


def test_hide_registered_records_without_removing_or_replacing_them(registered):
    cat = registered
    original = cat.history(UNIT)
    before = {p: digest(p) for p in original.directory.rglob("*") if p.is_file()}
    settings = cat.workspace(UNIT) / "parcel-selection.json"
    state = {"revision": 1, "order": [SECOND], "adopted": {}, "hiddenHistoryIds": list(original.records)}
    save_json(settings, state)
    empty = cat.case(UNIT)
    assert not empty["roots"] and empty["nodeId"] is None and empty["runCount"] == 0
    assert cat.overview()["cases"][0]["names"]["zh-CN"] == "德福大厦"
    save_json(settings, {**state, "hiddenHistoryIds": []})
    assert cat.case(UNIT)["nodeId"] == SECOND and cat.case(UNIT)["runCount"] == 3
    assert before == {p: digest(p) for p in original.directory.rglob("*") if p.is_file()}


def test_historical_http_snapshot_and_immutability(registered, monkeypatch):
    cat = registered
    def scene():
        return {"units": [{"id": UNIT}, {"id": OTHER}], "ring": []}
    monkeypatch.setattr("src.workbench.parcel_site.ParcelSite.scene", lambda _: scene())
    monkeypatch.setenv("SIM_BIM_WORKBENCH_HOME", str(cat.root / "settings"))
    base = "http://127.0.0.1"
    client = TestClient(create_app(Workbench(), warm=False, parcel_root=cat.root),
                        base_url=base, headers={"Origin": base})
    selected = client.get(f"/api/parcel/case/{UNIT}").json()["roots"][0]["nodes"][0]
    assert selected["id"] == SECOND and not selected["editable"] and "editUrl" not in selected
    model = client.get(selected["modelUrl"])
    assert model.status_code == 200 and '"view":"model"' in model.text
    prefix = f"/api/parcel/history/{UNIT}/{SECOND}/"
    assert selected["traceUrl"] == f"/static/run.html?unit={UNIT}&id={SECOND}"
    trace = client.get(prefix + "trace.html?lang=zh-CN")
    assert trace.status_code == 200 and 'id="trace-find"' in trace.text
    assert str(trace.url) == base + selected["traceUrl"] + "&lang=zh-CN"
    saved = client.get(prefix + "trace.json").json()
    assert saved["events"] == [{"id": "e1", "title": "measured"}]
    assert saved["run"]["historical"] and not saved["run"]["hasSource"]
    assert not saved["run"]["editable"] and not saved["more"]
    assert client.get(prefix.replace(UNIT, OTHER)+"trace.json").status_code == 404
    for endpoint in ("setup", "detail", "material"):
        assert client.get(prefix + "trace/" + endpoint).status_code == 404
        assert client.post(prefix + "trace/" + endpoint, json={}).status_code == 405
    original = client.get(prefix + VIEWER_FILENAME).content
    assert original == cat.history(UNIT).artifact(SECOND, VIEWER_FILENAME).read_bytes()
    assert client.get(prefix+"registry.json").status_code == 404
    assert client.get(prefix.replace(UNIT, OTHER)+VIEWER_FILENAME).status_code == 404
    assert client.get(prefix.replace(SECOND, FAILED)+VIEWER_FILENAME).status_code == 404
    assert client.get(f"/api/parcel/geometry/{UNIT}/{SECOND}").json()["modelId"] == SECOND
    response = client.get("/api/parcel/export?lang=en")
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        name = f"runs/{UNIT}/{SECOND}/"
        assert archive.read(name+VIEWER_FILENAME) == original
        assert b"measured" in archive.read(name+"trace.html")
        assert f"runs/{UNIT}/{FAILED}/"+VIEWER_FILENAME not in archive.namelist()
        assert SECOND in archive.read("index.html").decode()
    cat.history(UNIT).artifact(SECOND, VIEWER_FILENAME).write_bytes(b"file replaced")
    with pytest.raises(InputError):
        cat.case(UNIT)
