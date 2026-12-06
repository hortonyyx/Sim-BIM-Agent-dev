"""Re-run admitted measurements on unchanged floors, never transfer verdicts."""
from copy import deepcopy
import hashlib
import json

import pytest

from src.agent.geometry.source_floor_selection import review_floor_scope
from src.agent.geometry.source_space_relations import revalidate_saved_relation_review
from tests.test_source_space_relations import (
    _rehash, _saved_relations, _toolkit_relation_fixture, source,
)
from src.agent.geometry.opening_review import review_openings


def test_floor_replay_keeps_conflicts_after_unrelated_roof_change():
    parent = source()
    saved, images, calibration, _ = _saved_relations(parent)
    child = deepcopy(parent)
    child["floors"].append({"id": "roof"})
    _rehash(child)
    with pytest.raises(ValueError, match="unchanged physical"):
        revalidate_saved_relation_review(parent, child, saved, images, calibration=calibration)
    report = revalidate_saved_relation_review(parent, child, saved, images,
                                              calibration=calibration, floor_scoped=True)
    assert report["source_model_sha256"] == child["source_model_sha256"]
    assert report["conflict_count"] == report["unassessed_count"] == 1


@pytest.mark.parametrize("key", ["spaces", "connections", "openings", "hosts", "unknown", "frame", "image"])
def test_floor_replay_rejects_changed_dependencies(key):
    parent = source()
    saved, images, calibration, _ = _saved_relations(parent)
    child = deepcopy(parent)
    if key == "spaces":
        child[key][0]["polygon"][0][0] += .01
    elif key == "hosts":
        child["opening_hosts"] = {"link": ["different"]}
    elif key == "image":
        images["plan.png"]["sha256"] = "0" * 64
    elif key == "frame":
        child["mesh_frame"] = {"translation_m": [1, 0, 0]}
    elif key == "unknown":
        child["future_geometry"] = True
    else:
        child[key] = []
    _rehash(child)
    with pytest.raises(ValueError):
        revalidate_saved_relation_review(parent, child, saved, images,
                                         calibration=calibration, floor_scoped=True)


def test_shaft_contact_on_another_level_does_not_hide_local_changes():
    parent = source()
    parent["floors"][0]["spanning_space_ids"] = ["lift"]
    parent["spaces"].append({"id": "lift", "floor_id": "stack"})
    parent["boundaries"] = [
        {"id": "lift_wall", "space_id": "lift", "counterpart_ids": ["room_wall", "roof_wall"],
         "adjacent_space_ids": ["right", "roof"]},
        {"id": "room_wall", "space_id": "right"}]
    before = deepcopy(parent)
    child = deepcopy(parent)
    child["boundaries"][0]["counterpart_ids"][1] = "another_roof_wall"
    child["boundaries"][0]["adjacent_space_ids"][1] = "another_roof"
    assert review_floor_scope(parent, "F1") == review_floor_scope(child, "F1")
    child["boundaries"][0]["counterpart_ids"].pop(0)
    assert review_floor_scope(parent, "F1") != review_floor_scope(child, "F1")
    assert parent == before


def test_scoped_build_rechecks_both_reports_and_rejects_modified_observations(tmp_path):
    toolkit, parent, model, _, _, calibration = _toolkit_relation_fixture(tmp_path)
    observations = {"floor_id": "F1", "kind": "door", "image": "plan.png", "coverage": "partial",
        "marks": [{"mark_id": "d1", "box": [1, 1, 6, 7], "opening_ids": ["door"],
                   "space_ids": ["left", "right"], "basis": "visible", "note": "observed"}]}
    report = review_openings(model, observations, toolkit.manifest["images"], plan_calibration=calibration)
    path = toolkit.run / "opening_reviews/review_001.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"candidate": parent, **report, "observations": observations}), encoding="utf8")
    toolkit.log("check_openings", {"review_file": path.relative_to(toolkit.run).as_posix(),
                                   "review_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    proposal = json.loads((toolkit.run / parent / "proposal.json").read_bytes())
    proposal.setdefault("assumptions", []).append("clarified roof evidence")
    result = toolkit.build(proposal, action="patch_parametric_bim", parent=parent)
    assert result["space_relation_revalidation"]["reports"][0]["conflict_count"] == 1
    assert result["opening_review_revalidation"]["reports"][0]["review_scope"]["floor_id"] == "F1"
    path.write_bytes(path.read_bytes() + b" ")
    replay = toolkit.revalidate_opening_reviews(parent, "unused", model, floor_scoped=True)
    assert not replay["reports"] and "digest" in replay["skipped"][0]["reason"]

