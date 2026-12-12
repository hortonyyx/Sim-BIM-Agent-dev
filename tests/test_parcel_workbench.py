import hashlib
import os
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from src.workbench.runs import workspace_tag
from src.workbench.server import Workbench, create_app
from src.workbench.storage import save_json


def test_formal_home_can_read_catalog_while_native_provider_refresh_owns_credential_lock():
    from types import SimpleNamespace
    from src.workbench.parcel_product_host import share_catalog_during_refresh

    calls = []
    def configured(provider):
        calls.append(provider)
        if provider == "locked":
            raise BlockingIOError
        return True

    connections = SimpleNamespace(configured=configured, models={"cached": [], "locked": []}, busy={"cached", "new"})
    share_catalog_during_refresh(connections)
    assert connections.configured("cached") and not connections.configured("new")
    assert connections.configured("locked") and connections.configured("ready")
    assert calls == ["locked", "ready"]


def test_official_desktop_preferences_start_clean_and_persist_across_releases(tmp_path):
    from types import SimpleNamespace
    from src.workbench.parcel_product_host import use_official_preferences

    legacy = tmp_path / "desktop-preferences.json"
    save_json(legacy, {"workspace": "old parcel site", "locale": "en"})
    before = legacy.read_bytes()
    service = SimpleNamespace(preferences=legacy, prefs={"workspace": "old parcel site", "locale": "en"})
    use_official_preferences(service, tmp_path)
    assert service.preferences == tmp_path / "official-desktop-preferences.json"
    assert service.prefs == {"workspace": None, "locale": "zh-CN"}
    save_json(service.preferences, {"workspace": "new official workspace", "locale": "en"})
    use_official_preferences(service, tmp_path)
    assert service.prefs == {"workspace": "new official workspace", "locale": "en"}
    assert legacy.read_bytes() == before


def test_synced_product_workspace_rebuilds_links_and_blocks_foreign_runs(tmp_path, monkeypatch):
    from src.workbench import parcel_product_host as host, runs, server, trace

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("SIM_BIM_WORKBENCH_HOME", str(tmp_path / "settings"))
    root = tmp_path / "synced"
    save_json(root / "地块程序/installation.json", {"schema": "sim-bim-kowloon-parcel-install.v1"})
    workspace = root / "工作区/KB-014"
    rid = "run-20261211-120000-abcde001"
    run = workspace / "runs" / rid
    save_json(run / "input.json", {"locale": "en", "blocks": []})
    old = f"/results/{workspace_tag(tmp_path / 'elsewhere')}/{rid}/Sim-BIM.html"
    save_json(run / "status.json", {"id": rid, "status": "completed", "viewer": old, "download": old + "?download=1"})
    (run / "Sim-BIM.html").write_text("model")
    saved = (run / "status.json").read_bytes()
    # The adapter is normally installed once in an isolated product host.
    for module, name in ((server, "workspace_path"), (runs, "status_at"), (server, "status_at"), (trace, "status_at")):
        monkeypatch.setattr(module, name, getattr(module, name))
    host.guard_workspaces(runs, server, trace)
    service = Workbench()
    monkeypatch.setattr(service.connections, "view", lambda locale: [])
    url = "http://127.0.0.1"
    client = TestClient(create_app(service, warm=False), base_url=url, headers={"Origin": url})
    relative = f"/results/{workspace_tag(workspace)}/{rid}/Sim-BIM.html"
    client.post("/api/workspace", json={"path": str(workspace)}).raise_for_status()
    for route in ("/api/state", f"/api/run?id={rid}", f"/api/run/trace?id={rid}"):
        status = client.get(route).json()["run"]
        assert status["viewer"] == relative and status["download"] == relative + "?download=1"
    assert client.get(relative).text == "model"
    assert (run / "status.json").read_bytes() == saved

    # The other machine starts while this window is already open. The local
    # supervisor lock is absent, but the native timeout must not mark it failed.
    save_json(run / "status.json", {"id": rid, "status": "running"})
    os.utime(run / "status.json", (1, 1))
    receipt = root / "正式跑测登记" / workspace.name / (rid + ".json")
    owner = {"runId": rid, "unitId": workspace.name, "machineId": "f" * 32}
    assert host.parcel_receipts.foreign_running(workspace)  # Incomplete cloud download.
    save_json(receipt, owner)
    with pytest.raises(ValueError, match="同步"):
        host.open_product(workspace, "en")
    assert runs.status_at(run)["status"] == "running"
    assert client.get("/api/state").json()["workspace"] is None
    for route in ("runs", "revisions", "project"):
        assert client.post(f"/api/{route}", json={"workspace": str(workspace)}).status_code == 409
    ordinary = tmp_path / "independent"
    assert client.post("/api/workspace", json={"path": str(ordinary)}).json()["workspace"] == str(ordinary)
    assert client.post("/api/workspace", json={"path": str(workspace)}).status_code == 409
    assert service.root() == ordinary
    assert not (run / ".running").exists()
    assert (run / "status.json").stat().st_mtime == 1
    save_json(receipt, {**owner, "machineId": host.parcel_receipts.machine_id()})
    assert not host.parcel_receipts.foreign_running(workspace)
    assert runs.status_at(run)["status"] == "failed"  # Native recovery on the originating machine.


def test_release_handoff_opens_new_and_selected_model_without_submitting_a_run(tmp_path, monkeypatch):
    from src.workbench import parcel_product_host as host
    from src.workbench.parcel_receipts import record_launch
    from src.workbench.parcel_server import create_app as project_app

    unit = "KB-014"
    root = tmp_path / "site"
    local = tmp_path / "settings"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    release = {"tag": "git-release", "productCommit": "a" * 40, "manifestSha256": "b" * 64}
    save_json(local / "Sim-BIM-Agent/official-releases.json", {
        "schema": "sim-bim-official-releases.v1", "activeTag": release["tag"], "releases": {release["tag"]: release}})
    save_json(root / "地块程序/installation.json", {"schema": "sim-bim-kowloon-parcel-install.v1"})
    source = b"glTF\x02\0\0\0" + (18).to_bytes(4, "little") + unit.encode()
    mesh = root / "高清建筑" / (unit + ".glb")
    mesh.parent.mkdir()
    mesh.write_bytes(source)
    save_json(root / "样本资料/高清建筑清单.json", {"revision": "1", "models": [
        {"id": unit, "sha256_full_resolution": hashlib.sha256(source).hexdigest()}]})
    save_json(root / "筛选清单.json", {"schema": "sim-bim.kowloon-sample.v1", "revision": "1",
                                     "retained": [unit], "excluded": []})
    calls = []
    def open_product(workspace, locale, model_path):
        calls.append((workspace, locale, model_path))
        return "http://127.0.0.1:30000/"
    monkeypatch.setattr(host, "available", lambda: True)
    monkeypatch.setattr(host, "open_product", open_product)
    client = TestClient(project_app(root), base_url="http://127.0.0.1")
    route = f"/api/parcel/prepare/{unit}"
    workspace = root / "工作区" / unit
    assert client.post(route, json={"locale": "zh-CN"}).json()["url"] == "http://127.0.0.1:30000/"
    assert calls == [(workspace, "zh-CN", None)] and not (workspace / "runs").exists()
    rid = "run-20261211-120000-abcde009"
    run = workspace / "runs" / rid
    save_json(run / "status.json", {"id": rid, "status": "completed"})
    save_json(run / "input.json", {"locale": "en", "blocks": []})
    (run / "Sim-BIM.html").write_text("<html></html>")
    assert client.post(route, json={"runId": rid}).status_code == 404
    assert record_launch(workspace, rid, release)
    info = client.get(f"/api/parcel/case/{unit}").json()
    assert info["canLaunch"] and info["roots"][0]["nodes"][0]["canEdit"]
    client.post(route, json={"locale": "en", "runId": rid}).raise_for_status()
    assert calls[-1] == (workspace, "en", f"/results/{workspace_tag(workspace)}/{rid}/Sim-BIM.html")
    save_json(run / "status.json", {"id": rid, "status": "failed"})
    assert client.post(route, json={"runId": rid}).status_code == 409
    assert len(calls) == 2


def test_standalone_parcel_serves_only_indexed_materials(tmp_path, monkeypatch):
    from src.workbench.parcel_server import create_app as project_app

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    unit, root = "KB-014", tmp_path / "parcel"
    save_json(root / "地块程序/installation.json", {"schema": "sim-bim-kowloon-parcel-install.v1"})
    save_json(root / "样本资料/高清建筑清单.json", {"revision": "1", "models": [{"id": unit}]})
    save_json(root / "筛选清单.json", {"schema": "sim-bim.kowloon-sample.v1", "revision": "1",
                                     "retained": [unit], "excluded": []})
    client = TestClient(project_app(root), base_url="http://127.0.0.1")
    assert not client.get("/api/parcel/case/" + unit).json().get("hasMaterials")
    library = root / "建筑素材库"
    save_json(library / unit / "case.json", {"materials": [{"file": "plan.pdf"}]})
    save_json(library / "建模输入" / unit / "manifest.json", [{"file": "one.png"}])
    (root / "高清建筑").mkdir()
    for path in [library / "index.html", library / "catalog.js", library / "选案.html",
                 library / unit / "plan.pdf", library / "建模输入" / unit / "one.png",
                 root / "高清建筑" / (unit + ".glb")]:
        path.write_bytes(b"asset")
        assert client.get("/" + path.relative_to(root).as_posix()).content == b"asset"
    assert client.get("/api/parcel/case/" + unit).json()["hasMaterials"]
    (library / unit / "private.pdf").write_bytes(b"private")
    for url in ["建筑素材库/KB-014/private.pdf", "建筑素材库/KB-014/case.json", "高清建筑/KB-015.glb",
                "建筑素材库/建模输入/KB-014/manifest.json", "建筑素材库/KB-014/..%5Ccatalog.js",
                "建筑素材库/KB-015/plan.pdf", "筛选清单.json"]:
        assert client.get("/" + url).status_code == 404
    assert not (root / "工作区").exists()


def test_standalone_parcel_exposes_only_registered_runs_without_starting_or_repairing_them(tmp_path, monkeypatch):
    from src.workbench.parcel_receipts import record_launch
    from src.workbench.parcel_server import create_app as project_app, project_id

    local = tmp_path / "local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    release = {"tag": "release-test", "productCommit": "a" * 40, "manifestSha256": "b" * 64}
    save_json(local / "Sim-BIM-Agent/official-releases.json", {
        "schema": "sim-bim-official-releases.v1", "activeTag": None, "releases": {"release-test": release},
    })
    unit = "KB-014"
    root = tmp_path / "parcel"
    save_json(root / "地块程序/installation.json", {"schema": "sim-bim-kowloon-parcel-install.v1"})
    workspace = root / "工作区" / unit
    save_json(root / "样本资料/高清建筑清单.json", {"revision": "1", "models": [{"id": unit}]})
    save_json(root / "筛选清单.json", {"schema": "sim-bim.kowloon-sample.v1", "revision": "1",
                                     "retained": [unit], "excluded": []})
    save_json(workspace / "project.json", {})
    recorded, development = "run-20261211-120000-abcde001", "run-20261211-130000-abcde002"
    client = TestClient(project_app(root), base_url="http://127.0.0.1")
    for rid in (recorded, development):
        path = workspace / "runs" / rid
        save_json(path / "input.json", {"locale": "en", "blocks": []})
        save_json(path / "status.json", {"status": "running"})
        os.utime(path / "status.json", (1, 1))
        (path / "Sim-BIM.html").write_text(rid)
    assert client.get("/").url.path == "/parcel"
    assert client.get("/api/parcel/overview").json()["cases"][0]["runCount"] == 0
    assert client.post(f"/api/parcel/prepare/{unit}", json={"locale": "en"}).status_code == 409
    assert client.post("/api/runs", json={}).status_code == 404
    assert client.post("/api/revisions", json={}).status_code == 404
    assert client.get(f"/api/run/trace?unit={unit}&id={development}").status_code == 404
    tag = workspace_tag(workspace)
    assert client.get(f"/results/{tag}/{development}/Sim-BIM.html").status_code == 404
    frozen = workspace / "runs" / recorded / "input.json"
    assert record_launch(workspace, development, {**release, "manifestSha256": "c" * 64}) is None
    assert record_launch(workspace, recorded, release)["runId"] == recorded
    detail = client.get(f"/api/parcel/case/{unit}").json()
    assert detail["canLaunch"] is False and detail["runCount"] == 1
    node = detail["roots"][0]["nodes"][0]
    assert node["id"] == recorded and node["status"] == "running" and node["releaseTag"] == "release-test"
    assert client.get(f"/api/run/trace?unit={unit}&id={recorded}").json()["run"]["status"] == "running"
    assert client.get(f"/results/{tag}/{recorded}/Sim-BIM.html").text == recorded
    assert not (frozen.parent / ".running").exists()
    assert (frozen.parent / "status.json").stat().st_mtime == 1
    status = frozen.parent / "status.json"
    save_json(status, {"status": "completed", "viewer": "/results/0000000000000000/stale"})
    original = status.read_bytes()
    result = client.get(f"/api/run/trace?unit={unit}&id={recorded}").json()["run"]
    assert result["viewer"] == f"/results/{tag}/{recorded}/Sim-BIM.html"
    assert result["download"] == result["viewer"] + "?download=1"
    assert status.read_bytes() == original
    frozen.write_text("{}")
    assert client.get("/api/parcel/overview").json()["cases"][0]["runCount"] == 0
    assert client.get(f"/results/{tag}/{recorded}/Sim-BIM.html").status_code == 404


def test_building_tabs_keep_separate_inputs_runs_and_model_links(tmp_path, monkeypatch):
    monkeypatch.setenv("SIM_BIM_WORKBENCH_HOME", str(tmp_path / "settings"))
    site = tmp_path / "reviewed"
    assets = site / "高清建筑"
    assets.mkdir(parents=True)
    units = ["KB-002", "KB-003"]
    models = []
    for unit in units:
        data = b"glTF\x02\0\0\0" + (18).to_bytes(4, "little") + unit.encode()
        (assets / f"{unit}.glb").write_bytes(data)
        models.append({"id": unit, "sha256_full_resolution": hashlib.sha256(data).hexdigest()})
    save_json(site / "样本资料/高清建筑清单.json", {"revision": "1", "models": models})
    save_json(site / "筛选清单.json", {"schema": "sim-bim.kowloon-sample.v1", "revision": "1",
                                     "retained": units, "excluded": []})
    main = Workbench()
    monkeypatch.setattr(main.connections, "view", lambda locale: [])
    url = "http://127.0.0.1"
    client = TestClient(create_app(main, warm=False, parcel_root=site), base_url=url, headers={"Origin": url})
    main_workspace = str(tmp_path / "independent")
    client.post("/api/workspace", json={"path": main_workspace}).raise_for_status()
    assert client.get("/parcel").status_code == 200
    for unit, locale in zip(units, ["en", "zh-CN"]):
        response = client.post(f"/api/parcel/prepare/{unit}", json={"locale": locale})
        assert response.status_code == 200 and unit in response.json()["url"]
        state = client.get(f"/api/state?unit={unit}").json()
        assert state["locale"] == locale and Path(state["workspace"]).name == unit
        asset = state["project"]["blocks"][0]["assets"][0]["url"]
        assert client.get(asset, params={"unit": unit}).content == (assets / f"{unit}.glb").read_bytes()
        assert client.get(asset, params={"unit": units[1] if unit == units[0] else units[0]}).status_code == 404
    assert client.get("/api/state").json()["workspace"] == main_workspace
    assert client.post("/api/workspace?unit=KB-002", json={"path": main_workspace}).status_code == 409

    rid = "run-20261202-130000-abcdef01"
    for unit in units:
        ws = site / "工作区" / unit
        directory = ws / "runs" / rid
        save_json(directory / "input.json", {"locale": "en", "blocks": []})
        save_json(directory / "status.json", {"status": "completed"})
        (directory / "Sim-BIM.html").write_text(unit)
        result = client.get(f"/api/parcel/case/{unit}").json()["roots"][0]["nodes"][0]
        assert "mode=edit" in result["editUrl"]
        assert result["previewUrl"].endswith("?parcel=1#preview")
        assert client.get(result["previewUrl"]).text == unit
        assert client.post("/api/revisions?unit=" + unit, json={"draft": {"northAngle": 20}}).status_code == 400
        assert client.get(f"/api/run/trace?unit={unit}&id={rid}").json()["meta"]["workspace_name"] == unit
        assert client.get(f"/results/{workspace_tag(ws)}/{rid}/Sim-BIM.html").text == unit
    assert client.get("/api/runs").json() == {"runs": []}
