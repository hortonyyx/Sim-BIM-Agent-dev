"""Construction checks and one-call publication keep native authority intact."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from src.agent.sdk import BimSession
from tests.test_bim_agent_mesh import _prepare
from tests.test_parametric_proposal import plan


def _uncertain_roof_plan():
    from tests.test_source_enclosure_intent import boundary, intent

    value = plan()
    value["enclosure_declaration"] = intent([
        boundary({"space_id": "F2:hall", "geometry_type": "ceiling"}, condition="unknown"),
        boundary({"space_id": "F2:office", "geometry_type": "ceiling"}, condition="unknown",
                 scope="partial", vertices=[[3, 0, 6], [4, 0, 6], [4, 1, 6], [3, 1, 6]]),
    ])
    return value


def test_finish_attests_whole_and_partial_unknown_enclosures_without_erasing_warning(tmp_path, monkeypatch):
    from src.agent.runtime_delivery import attest_finished_handoff

    _, run, _ = _prepare(tmp_path, monkeypatch)
    value = _uncertain_roof_plan()
    manifest = json.loads((run / "inputs.json").read_bytes())
    value["mesh_frame"] = {"mesh_sha256": manifest["mesh_input"]["sha256"], "yaw_degrees": 0,
        "translation_m": [0, 0, 0], "reason": "Synthetic roof fixture", "source_refs": ["fixture"]}
    with BimSession(run) as session:
        candidate = session.call("build_parametric_bim", plan_json=value).require_ok()["candidate"]
        observation = session.call("view_mesh").require_ok()["observation"]
        overlay = session.call("overlay_mesh_candidate", candidate=candidate, observation=observation).require_ok()
        finish = session.call("finish_bim", candidate=candidate, reviews_json={"mesh_review": {
            "coverage": "whole_building", "summary": "Roof closure remains uncertain.",
            "overlay_ids": [overlay["overlay_id"]]}}).require_ok()
    source = json.loads((run / candidate / "source_model.json").read_bytes())
    delivery = json.loads((run / "delivery.json").read_bytes())
    assert source["schema_version"] == "source_bim_v3"
    assert source["validation"] == delivery["source_validation"]
    assert source["validation"]["status"] == "warning"
    finding, = source["validation"]["findings"]
    assert finding["code"] == "source.enclosure_unknown"
    assert len(finding["boundary_ids"]) == 2
    proof = attest_finished_handoff(run, finish, candidate)
    assert proof and proof["source_model_sha256"] == source["source_model_sha256"]
    assert proof["mesh_review"]["coverage"] == "whole_building"

    # Even a correctly hashed delivery cannot silently upgrade the warning to pass.
    delivery["source_validation"] = {"status": "pass", "findings": []}
    path = run / "delivery.json"
    path.write_text(json.dumps(delivery), encoding="utf-8")
    finish["delivery_artifact_sha256"]["delivery.json"] = hashlib.sha256(path.read_bytes()).hexdigest()
    assert attest_finished_handoff(run, finish, candidate) is None


@pytest.mark.parametrize("defect", [
    "wrong_schema", "other_warning", "mixed_warning", "mixed_severe", "empty_findings", "false_pass",
    "wrong_boundary", "omitted_boundary_id", "missing_boundary", "missing_region", "mismatched_application",
    "missing_evidence", "missing_assumption", "wrong_scope", "wrong_kind", "stale_declaration",
])
def test_delivery_rejects_unsubstantiated_enclosure_warning(defect):
    from src.agent.execution.source_proposal import compile_source_proposal
    from src.agent.geometry.parametric_proposal import expand_parametric_proposal
    from src.agent.runtime_delivery import _delivery_validation_ok

    source, _ = compile_source_proposal(expand_parametric_proposal(_uncertain_roof_plan()))
    validation = source["validation"]
    finding, = validation["findings"]
    partial = next(row for row in source["boundaries"] if row["enclosure"] == "mixed")
    application = next(row for row in source["source_enclosure"]["applications"] if row["target_id"] == partial["id"])
    if defect == "wrong_schema":
        source["schema_version"] = "source_bim_v2"
    elif defect == "other_warning":
        finding["code"] = "source.other_warning"
    elif defect in {"mixed_warning", "mixed_severe"}:
        validation["findings"].append({"code": "source.other", "severity": defect.split("_")[1]})
    elif defect == "empty_findings":
        validation["findings"].clear()
    elif defect == "false_pass":
        validation["status"] = "pass"
    elif defect == "wrong_boundary":
        finding["boundary_ids"][0] = next(b["id"] for b in source["boundaries"] if b["enclosure"] == "physical")
    elif defect == "omitted_boundary_id":
        finding["boundary_ids"].remove(partial["id"])
    elif defect == "missing_boundary":
        source["boundaries"].remove(partial)
    elif defect == "missing_region":
        partial["enclosure_regions"].clear()
    elif defect == "mismatched_application":
        application["source_refs"] = ["different observation"]
    elif defect == "wrong_scope":
        application["scope"] = "whole"
    elif defect == "wrong_kind":
        partial["kind"] = "virtual"
    elif defect == "stale_declaration":
        source["source_enclosure"]["declaration"]["boundaries"].clear()
    elif defect in {"missing_evidence", "missing_assumption"}:
        # Keep both records identical so the evidence check itself must reject them.
        for row in (partial["enclosure_regions"][0], application):
            row["assumptions"] = []
            if defect == "missing_evidence":
                row["source_refs"] = []
    assert not _delivery_validation_ok(source, {"source_validation": copy.deepcopy(validation)})


def test_width_summary_does_not_call_a_horizontal_hatch_diagonal_a_door_width():
    from scripts.tool_scripts.bim_agent_inference import _door_fact, door_width_summary
    horizontal = {"id": "hatch", "host_boundary_id": "roof", "space_ids": ["plant"],
                  "vertices": [[0, 0, 3], [1, 0, 3], [1, 2, 3], [0, 2, 3]]}
    vertical = {"id": "door", "host_boundary_id": "wall", "space_ids": ["plant", "hall"],
                "vertices": [[0, 0, 0], [0.17, 0, 0], [0.17, 0, 2], [0, 0, 2]]}
    boundaries = {"roof": {"geometry_type": "ceiling", "vertices": horizontal["vertices"]},
                  "wall": {"geometry_type": "wall", "vertices": vertical["vertices"]}}
    facts = [_door_fact(row, boundaries, {}) for row in (horizontal, vertical)]
    summary = door_width_summary(facts)
    assert summary["unmeasured_count"] == 1
    assert summary["width_range_m"] == [0.17, 0.17]
    assert summary["smallest_measured_doors"][0]["id"] == "door"


def test_check_plan_preserves_real_failures_and_does_not_allocate_or_render(tmp_path, monkeypatch):
    from src.agent.execution import source_proposal
    _, run, _ = _prepare(tmp_path, monkeypatch)
    original = plan()
    before = copy.deepcopy(original)
    def forbidden(*args, **kwargs):
        pytest.fail("checking a construction must not render/export a candidate")
    with BimSession(run, readonly=True) as session:
        with monkeypatch.context() as scope:
            scope.setattr(source_proposal, "export_source_proposal", forbidden)
            scope.setattr(source_proposal, "source_view_geometry", forbidden)
            checked = session.check_plan(original)
        assert checked.geometry_ready, str(checked)
        assert checked.source["openings"]
        assert json.loads(str(checked))["check_only"]
        assert "boundaries" not in json.loads(str(checked))
        assert json.loads(Path(checked.receipt_file).read_bytes())["source"] == json.loads(json.dumps(checked.source))
        broken = copy.deepcopy(original)
        broken["templates"]["typical"]["doors"][0]["p1"] = [2, 0.4]
        rejected = session.check_plan(broken)
        assert not rejected.geometry_ready
        assert rejected.report.get("error") or rejected.report.get("source_validation", {}).get("findings")
    assert original == before
    assert not list(run.glob("candidate_*"))


def test_check_plan_honors_mesh_identity_and_deadline(tmp_path, monkeypatch):
    _, run, _ = _prepare(tmp_path, monkeypatch)
    value = plan()
    value["mesh_frame"] = {"mesh_sha256": "0" * 64, "yaw_degrees": 0,
        "translation_m": [0, 0, 0], "reason": "test mismatch", "source_refs": ["fixture"]}
    with BimSession(run) as session:
        checked = session.check_plan(value)
        assert not checked.geometry_ready
        assert "admitted original mesh" in checked.report["error"]
        from scripts.tool_scripts import bim_agent_budget
        monkeypatch.setattr(bim_agent_budget, "time_status", lambda _: {"remaining_seconds": 0})
        with pytest.raises(ValueError, match="deadline"):
            session.check_plan(plan())


def test_finish_to_requires_real_complete_handoff_and_preserves_bytes(tmp_path, monkeypatch):
    from src.agent.sdk_delivery import publish_finished
    from src.agent.runtime_delivery import attest_finished_handoff
    _, run, _ = _prepare(tmp_path, monkeypatch, images=True)
    with BimSession(run) as session:
        value = plan()
        manifest = json.loads((run / "inputs.json").read_bytes())
        value["mesh_frame"] = {"mesh_sha256": manifest["mesh_input"]["sha256"], "yaw_degrees": 0,
            "translation_m": [0, 0, 0], "reason": "Synthetic protocol fixture", "source_refs": ["fixture"]}
        candidate = session.call("build_parametric_bim", plan_json=value).require_ok()["candidate"]
        target = tmp_path / "public"
        with pytest.raises(ValueError, match="incomplete"):
            session.finish_to(target, candidate)
        assert not target.exists()
        observation = session.call("view_mesh").require_ok()["observation"]
        projection = session.call("overlay_candidate", candidate=candidate, image="plan.png", floor_id="F1",
            x_anchors=[[0, 0], [9, 6]], y_anchors=[[0, 5], [9, 0]], basis="Synthetic publication fixture").require_ok()
        overlay = session.call("overlay_mesh_candidate", candidate=candidate,
                               observation=observation).require_ok()
        result = session.finish_to(target, candidate, reviews={"mesh_review": {
            "coverage": "whole_building", "summary": "Synthetic protocol test, not a quality result",
            "overlay_ids": [overlay["overlay_id"]]}})
        assert list(target.iterdir()) == [Path(result["viewer"])]
        assert Path(result["viewer"]) == target / "Sim-BIM.html"
        assert Path(result["viewer"]).read_bytes() == (run / candidate / "viewer.html").read_bytes()
        assert Path(result["source_model"]) == run / candidate / "source_model.json"
        record = Path(result["publication_file"])
        assert record.is_relative_to(run)
        manifest = json.loads(record.read_bytes())
        for name, digest in manifest["public_files"].items():
            assert hashlib.sha256((target / name).read_bytes()).hexdigest() == digest
        assert (run / candidate / "proposal.json").exists()
        assert (run / candidate / "report.json").exists()
        projection_file = projection["overlay_image"]
        assert (run / projection_file).is_file()
        saved = (run / "delivery.json").read_bytes()
        with pytest.raises(FileExistsError):
            session.finish_to(target, candidate)
        assert (run / "delivery.json").read_bytes() == saved
        finish = session.call("finish_bim", candidate=candidate)
        assert attest_finished_handoff(run, finish.data, candidate)
        native_delivery = (run / "delivery.json").read_bytes()
        def fail_staged_copy(*args, **kwargs):
            raise OSError("synthetic publication storage failure")
        with monkeypatch.context() as scope:
            scope.setattr("src.agent.sdk_delivery.publish_attested_viewer", fail_staged_copy)
            with pytest.raises(OSError, match="synthetic publication storage failure") as caught:
                publish_finished(run, candidate, finish, tmp_path / "failed-copy")
        assert not (tmp_path / "failed-copy").exists()
        assert len(list(tmp_path.glob(".failed-copy-*"))) == 1
        assert finish.receipt_file in " ".join(caught.value.__notes__)
        assert (run / "delivery.json").read_bytes() == native_delivery
        assert attest_finished_handoff(run, finish.data, candidate)
        source_path = run / candidate / "source_model.json"
        source_path.write_bytes(source_path.read_bytes() + b" ")
        assert attest_finished_handoff(run, finish.data, candidate) is None
        with pytest.raises(ValueError, match="stale"):
            publish_finished(run, candidate, finish, tmp_path / "tampered")
        assert not (tmp_path / "tampered").exists()
