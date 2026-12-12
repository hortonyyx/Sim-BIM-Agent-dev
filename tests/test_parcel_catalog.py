from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
from threading import Barrier

import pytest

from src.agent.viewer_publication import VIEWER_FILENAME
from src.workbench import storage
from src.workbench.parcel_catalog import ParcelCatalog


UNIT = "KB-002"
OTHER = "KB-010"
ROOT = "run-20261201-120000-01234567"
ROOT2 = "run-20261201-130000-01234567"
EDIT = "run-20261201-140000-01234567"
EDIT2 = "run-20261201-150000-01234567"
FAILED = "run-20261201-160000-01234567"
ACTIVE = "run-20261201-170000-01234567"
MISSING = "run-20261201-180000-01234567"


@pytest.fixture
def catalog(tmp_path):
    models = []
    mesh_dir = tmp_path / "高清建筑"
    mesh_dir.mkdir()
    for identity in (UNIT, OTHER):
        glb = b"glTF" + (2).to_bytes(4, "little") + (18).to_bytes(4, "little") + identity.encode()
        (mesh_dir / (identity + ".glb")).write_bytes(glb)
        models.append({"id": identity, "label": identity, "bounds": [[0, 0, 0], [5, 5, 5]],
                       "sha256_full_resolution": hashlib.sha256(glb).hexdigest()})
    storage.save_json(tmp_path / "样本资料/高清建筑清单.json", {"revision": "v1", "models": models})
    storage.save_json(tmp_path / "筛选清单.json", {"schema": "sim-bim.kowloon-sample.v1", "revision": "v1",
                                                 "retained": [UNIT, OTHER], "excluded": ["KB-001"]})
    return ParcelCatalog(tmp_path)


def run_record(catalog, identity, parent=None, status="completed", viewer=True, unit=UNIT):
    path = catalog.workspace(unit) / "runs" / identity
    route = {"provider": "chatgpt-subscription", "model": "sol"}
    inputs = {"locale": "en", "blocks": [{"id": "b", "caption": "plans", "assets": [
        {"id": "a", "name": "plans.png", "kind": "image", "sha256": "d" * 64}]}],
              "coordinator": route, "workers": [], "taskBrief": "Build all floors. api_key=classified", "thicknessCandidatesMm": {}}
    if parent:
        inputs.update(parentRunId=parent, edits={"instructions": "Revise floor.", "notes": [], "northAngle": 0})
    storage.save_json(path / "input.json", inputs)
    storage.save_json(path / "status.json", {"status": status})
    storage.save_json(path / "case.json", {"cases": [{"case_id": identity, **route,
        "workers": [{"provider": "deepseek", "model": "flash", "api_key": "classified"}],
        "output_tokens": 8200, "reasoning_effort": "high", "headers": {"auth": "classified"},
        "limits": {"seconds": 4000, "secret": "classified"}, "dsh_executable": "classified"}]})
    if viewer:
        (path / VIEWER_FILENAME).write_text("<html>delivered</html>")
    return path


def test_official_catalog_recovers_direct_product_run_and_edits_from_native_freeze(catalog, monkeypatch):
    local = catalog.root / "local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    release = {"tag": "release-1", "productCommit": "a" * 40, "sourceCommit": "b" * 40,
               "manifestSha256": "c" * 64, "domainVersion": "domain-product-v1-one",
               "runtimeVersion": "runtime-product-v1-two"}
    registry = local / "Sim-BIM-Agent/official-releases.json"
    storage.save_json(registry, {"schema": "sim-bim-official-releases.v1", "activeTag": release["tag"],
                                 "releases": {release["tag"]: release}})
    official = ParcelCatalog(catalog.root, official=True)
    for rid, parent in ((ROOT, None), (EDIT, ROOT), (EDIT2, ROOT), (FAILED, None)):
        path = run_record(catalog, rid, parent=parent)
        config = storage.read_json(path / "case.json")
        run_root = path.with_name("another-workspace") if rid == EDIT2 else path
        config.update(batch_id=rid, input_root=str(path / "inputs"), run_root=str(run_root))
        storage.save_json(path / "case.json", config)
        storage.save_json(path / "production/shared/freeze.json", {
            "domain": {"version_id": release["domainVersion"]},
            "runtime": {"version_id": "runtime-dev" if rid == FAILED else release["runtimeVersion"]},
            "source_commit": release["sourceCommit"]})
    info = official.case(UNIT)
    assert info["runCount"] == 2 and info["rootId"] == ROOT
    assert [(node["id"], node["releaseTag"]) for node in info["roots"][0]["nodes"]] == [
        (ROOT, release["tag"]), (EDIT, release["tag"])]
    # A native Edit with an output directory from a different machine, and a
    # run made by the source checkout, have no product receipts.
    receipts = catalog.root / "正式跑测登记" / UNIT
    assert {p.stem for p in receipts.glob("*.json")} == {ROOT, EDIT}
    for rid in (ROOT, EDIT):
        (catalog.workspace(UNIT) / "runs" / rid / "production/shared/freeze.json").unlink()
    assert ParcelCatalog(catalog.root, official=True).case(UNIT)["runCount"] == 2


def test_synced_project_reads_other_tag_but_can_only_launch_a_local_release(catalog, monkeypatch, tmp_path_factory):
    from src.workbench import parcel_receipts as receipts
    from src.workbench.parcel_site import ParcelSite

    other = tmp_path_factory.mktemp("other")
    cloud = tmp_path_factory.mktemp("different") / "异机地块"
    first = {"tag": "release-1", "productCommit": "1" * 40, "manifestSha256": "a" * 64,
             "installation": "machine A"}
    second = {"tag": "release-2", "productCommit": "2" * 40, "manifestSha256": "b" * 64,
              "installation": "machine B"}

    def profile(home, release):
        monkeypatch.setenv("LOCALAPPDATA", str(home))
        storage.save_json(home / "Sim-BIM-Agent/official-releases.json", {
            "schema": "sim-bim-official-releases.v1", "activeTag": release["tag"],
            "releases": {release["tag"]: release}})

    profile(other / "A", first)
    storage.save_json(catalog.root / "地块程序/installation.json", {"schema": "sim-bim-kowloon-parcel-install.v1"})
    workspace = catalog.prepare(UNIT, "zh-CN")
    run_record(catalog, ROOT)
    run_record(catalog, ROOT2)  # development run without a receipt
    run_record(catalog, ACTIVE, status="running")
    for rid in (ROOT, ACTIVE):
        assert receipts.record_launch(workspace, rid, first)["machineId"] == receipts.machine_id()
    assert not receipts.foreign_running(workspace)
    shutil.copytree(catalog.root, cloud)
    profile(other / "B", second)
    mirror = ParcelCatalog(cloud, official=True)
    assert mirror.case(UNIT)["runCount"] == 2
    target = mirror.workspace(UNIT)
    assert receipts.foreign_running(target) and not receipts.foreign_running(mirror.workspace(OTHER))
    assert receipts.record_launch(target, ROOT2, first) is None
    product = type("Available", (), {"available": staticmethod(lambda: True)})
    with pytest.raises(storage.InputError, match="sync"):
        ParcelSite(cloud, official=True, product=product).open_building(UNIT, "en")
    assert storage.read_project(target)["locale"] == "zh-CN"
    with pytest.raises(storage.InputError, match="sync"):
        mirror.update(UNIT, {"revision": 0, "mapRootId": ROOT})
    storage.save_json(target / "runs" / ACTIVE / "status.json", {"status": "completed"})
    assert not receipts.foreign_running(target)
    run_record(mirror, EDIT, parent=ROOT)
    assert receipts.record_launch(target, EDIT, second)
    assert mirror.case(UNIT)["runCount"] == 3
    assert not any(b"machine " in p.read_bytes() for p in (cloud / "正式跑测登记").rglob("*.json"))
    profile(other / "A", first)
    assert mirror.case(UNIT)["runCount"] == 3
    assert receipts.release_record(target / "runs" / EDIT)["tag"] == "release-2"
    profile(other / "C", {**second, "manifestSha256": "c" * 64})
    assert receipts.release_record(target / "runs" / EDIT) is None
    (target / "runs" / ROOT / "input.json").write_bytes(b"{}")
    assert receipts.release_record(target / "runs" / ROOT) is None


def test_prepare_validates_source_and_does_not_mutate_existing_drafts(catalog):
    assert catalog.overview()["cases"][0]["runCount"] == 0
    assert not catalog.workspace(UNIT).exists()
    gate = Barrier(3)
    def open_unit(_):
        gate.wait(timeout=10)
        return ParcelCatalog(catalog.root).prepare(UNIT)
    with ThreadPoolExecutor(3) as executor:
        dirs = list(executor.map(open_unit, range(3)))
    assert dirs == [catalog.workspace(UNIT)] * 3
    work = dirs[0]
    saved = storage.read_project(work)
    assert saved["locale"] == "en"
    assert len(saved["blocks"]) == 1
    asset = saved["blocks"][0]["assets"][0]
    assert (work / asset["path"]).read_bytes() == (catalog.root / "高清建筑" / (UNIT + ".glb")).read_bytes()
    storage.update_project(work, {**saved, "blocks": [], "taskBrief": "My draft."})
    catalog.prepare(UNIT, "zh-CN")
    assert storage.read_project(work)["blocks"] == []
    assert storage.read_project(work)["taskBrief"] == "My draft."
    changed = catalog.root / "高清建筑" / (OTHER + ".glb")
    good = changed.read_bytes()
    changed.write_bytes(good[:-1] + b"?")
    with pytest.raises(storage.InputError, match="checksum"):
        catalog.prepare(OTHER)
    assert not (catalog.workspace(OTHER) / "project.json").exists()
    changed.write_bytes(good)
    assert storage.read_project(catalog.prepare(OTHER, "zh-CN"))["locale"] == "zh-CN"


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length realpath spelling")
def test_windows_long_paths_keep_the_same_workspace_boundary(catalog, monkeypatch):
    original = Path.resolve
    leaf = catalog.root / "工作区" / UNIT
    prefix = "\\\\?\\"
    def extended(path):
        actual = original(path)
        return Path(prefix + str(actual)) if path == leaf else actual
    monkeypatch.setattr(Path, "resolve", extended)
    assert catalog.workspace(UNIT) == leaf
    # The same display alias still rejects a path that actually resolves outside the sample.
    monkeypatch.setattr(Path, "resolve", lambda p: Path(prefix + str(catalog.root.parent / "other"))
                        if p == leaf else original(p))
    with pytest.raises(storage.InputError, match="outside"):
        catalog.workspace(UNIT)
    unc = Path(r"\\server\share\sample")
    monkeypatch.setattr(Path, "resolve", lambda p: Path(prefix + "UNC\\" + str(p)[2:]))
    assert storage.inside(unc, UNIT) == unc / UNIT


def test_default_ranking_uses_completion_and_manual_ranking_stays_first(catalog):
    first = run_record(catalog, ROOT, status="running")
    second = run_record(catalog, ROOT2, status="completed")
    start = 1_807_000_000_000_000_000
    def stamp(path, nanoseconds):
        os.utime(path, ns=(nanoseconds, nanoseconds))
    stamp(first / "input.json", start)
    stamp(second / "input.json", start + 10_000_000_000)
    stamp(second / "status.json", start + 20_000_000_000)
    current = catalog.case(UNIT)
    assert current["rootId"] == ROOT2 and current["roots"][1]["nodes"][0]["endedAt"] is None
    storage.save_json(first / "status.json", {"status": "completed"})
    stamp(first / "status.json", start + 35_000_000_000)
    current = catalog.case(UNIT)
    assert [r["id"] for r in current["roots"]] == [ROOT2, ROOT]
    node = current["roots"][1]["nodes"][0]
    assert node["startedAt"] == start / 1e9
    assert node["endedAt"] == start / 1e9 + 35 and node["elapsedSeconds"] == 35
    assert "_finishedNs" not in node
    assert catalog.update(UNIT, {"order": [ROOT, ROOT2], "revision": 0})["rootId"] == ROOT
    new = run_record(catalog, EDIT)
    stamp(new / "status.json", start + 40_000_000_000)
    assert [r["id"] for r in catalog.case(UNIT)["roots"]] == [ROOT, ROOT2, EDIT]


def test_history_rank_and_adopt(catalog):
    run_record(catalog, ROOT)
    run_record(catalog, ROOT2)
    run_record(catalog, EDIT, ROOT)
    run_record(catalog, EDIT2, EDIT)
    run_record(catalog, FAILED, ROOT, "failed")
    run_record(catalog, ACTIVE, status="running")
    old = run_record(catalog, MISSING, viewer=False)
    (old / "delivery.html").write_text("<html>legacy report</html>")
    run_record(catalog, ROOT, unit=OTHER)
    detail = catalog.case(UNIT)
    assert detail["runCount"] == 7
    assert detail["rootId"] == detail["nodeId"] == ROOT
    assert [r["id"] for r in detail["roots"]] == [ROOT, ROOT2, ACTIVE, MISSING]
    root = detail["roots"][0]
    assert root["adoptedId"] == ROOT and root["rankable"]
    assert [(n["id"], n["parentId"]) for n in root["nodes"]] == [
        (ROOT, None), (EDIT, ROOT), (EDIT2, EDIT), (FAILED, ROOT)]
    assert not root["nodes"][-1]["modelReady"] and not detail["roots"][-1]["rankable"]
    assert not detail["roots"][-2]["rankable"]
    config = root["nodes"][1]["config"]
    assert (config["workers"][0]["model"], config["coordinator"]["model"]) == ("flash", "sol")
    assert config["edits"]["instructions"] == "Revise floor." and config["inputs"][0]["caption"] == "plans"
    assert config["parameters"] == {"output_tokens": 8200, "reasoning_effort": "high", "limits": {"seconds": 4000}}
    assert "classified" not in json.dumps(detail)
    for payload in ({"rootId": ROOT2, "nodeId": EDIT}, {"rootId": ROOT, "nodeId": FAILED},
                    {"order": [ROOT2, ACTIVE]}, {"order": [ROOT2, ROOT2]}):
        with pytest.raises(storage.InputError):
            catalog.update(UNIT, {"revision": 0, **payload})
    result = catalog.update(UNIT, {"revision": 0, "rootId": ROOT, "nodeId": EDIT2})
    assert result["revision"] == 1 and result["nodeId"] == EDIT2
    # A new child does not replace an explicitly adopted revision.
    run_record(catalog, "run-20261201-190000-01234567", EDIT2)
    assert ParcelCatalog(catalog.root).case(UNIT)["nodeId"] == EDIT2
    result = catalog.update(UNIT, {"revision": 1, "order": [ROOT2, ROOT]})
    assert (result["rootId"], result["nodeId"]) == (ROOT2, ROOT2)
    assert result["roots"][1]["adoptedId"] == EDIT2
    summary = ParcelCatalog(catalog.root).overview()["cases"]
    assert [x["nodeId"] for x in summary] == [ROOT2, ROOT] and "roots" not in summary[0]
    assert catalog.run(UNIT, EDIT) == catalog.workspace(UNIT) / "runs" / EDIT
    for case, run_id in [(OTHER, EDIT), (UNIT, "../" + EDIT), ("../bad", ROOT), ("KB-001", ROOT)]:
        with pytest.raises(storage.InputError):
            catalog.run(case, run_id)


def test_representative_is_one_optional_leaf_and_map_has_a_separate_root(catalog):
    for item, parent in [(ROOT, None), (ROOT2, None), (EDIT, ROOT), (EDIT2, EDIT), (ACTIVE, ROOT)]:
        run_record(catalog, item, parent)
    original = catalog.case(UNIT)["roots"][0]
    assert original["representativeId"] is None and original["adoptedId"] == ROOT
    def choose(rev, node):
        return catalog.update(UNIT, {"revision": rev, "rootId": ROOT, "nodeId": node})
    with pytest.raises(storage.InputError):
        choose(0, EDIT)
    assert choose(0, EDIT2)["nodeId"] == EDIT2
    assert choose(1, ACTIVE)["nodeId"] == ACTIVE
    pending = run_record(catalog, FAILED, ACTIVE, status="failed")
    assert catalog.case(UNIT)["nodeId"] == ACTIVE
    storage.save_json(pending / "status.json", {"status": "completed"})
    assert catalog.case(UNIT)["nodeId"] == ACTIVE
    assert catalog.update(UNIT, {"revision": 2, "mapRootId": ROOT2})["nodeId"] == ROOT2
    reset = choose(3, None)
    assert reset["nodeId"] == ROOT2
    assert reset["roots"][1]["representativeId"] is None and reset["roots"][1]["adoptedId"] == ROOT
    assert catalog.update(UNIT, {"revision": 4, "mapRootId": ROOT})["nodeId"] == ROOT


def test_concurrent_updates_detect_stale_clients_and_orphans(catalog):
    run_record(catalog, ROOT)
    run_record(catalog, ROOT2)
    run_record(catalog, EDIT, ROOT)
    run_record(catalog, EDIT2, FAILED)
    assert not catalog.case(UNIT)["roots"][-1]["rankable"]

    def apply(order):
        try:
            return catalog.update(UNIT, {"revision": 0, "order": order})["revision"]
        except storage.InputError as error:
            return error.status

    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(apply, [[ROOT, ROOT2], [ROOT2, ROOT]])) == [1, 409]
