import hashlib
from pathlib import Path

from starlette.testclient import TestClient

from src.workbench.runs import workspace_tag
from src.workbench.server import Workbench, create_app
from src.workbench.storage import save_json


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
