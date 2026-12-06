"""A template variant is an audited, independent copy in the existing patch batch."""
import copy
import json

import pytest

from scripts.tool_scripts import bim_agent_parametric as subject
from scripts.tool_scripts.bim_agent_edit_route import patch_contract
from src.agent.geometry.parametric_proposal import expand_parametric_proposal
from tests.test_bim_agent_tools import (
    _ParametricFunctionToolkit, _parametric_file_hashes, _parametric_function_op as op,
    _parametric_function_plan,
)


def _clone(source="/templates/office", destination="/templates/upper"):
    return {"op": "copy", "from": source, "path": destination,
            "reason": "The upper storey has the same layout with a revised room use.",
            "source_refs": ["synthetic repeated plan"]}


def test_template_copy_matches_full_declaration_with_independent_evidence():
    plan = _parametric_function_plan()
    before = copy.deepcopy(plan)
    variant = copy.deepcopy(plan["templates"]["office"])
    variant["spaces"][0].update(role="meeting", source_refs=["upper plan"])
    instance = {"id": "B", "template": "upper", "z": 3, "height": 3}
    updated = subject._apply(plan, [
        _clone(), op("replace", "/templates/upper/spaces/0/role", "meeting"),
        op("replace", "/templates/upper/spaces/0/source_refs/0", "upper plan"),
        op("add", "/instances/-", instance),
    ])
    original = subject._apply(plan, [op("add", "/templates/upper", variant), op("add", "/instances/-", instance)])
    assert plan == before and updated["templates"]["office"] == plan["templates"]["office"]
    assert subject._json(updated) == subject._json(original)
    assert expand_parametric_proposal(updated) == expand_parametric_proposal(original)
    assert "copy" in patch_contract(plan)["operations"]


def test_copy_resolves_escaped_keys_and_uses_state_at_that_operation():
    plan = {"templates": {"office/1": {"nested": [1, 2]}}}
    result = subject._apply(plan, [
        op("replace", "/templates/office~11/nested/0", 9),
        _clone("/templates/office~11", "/templates/upper~01"),
        op("replace", "/templates/office~11/nested/0", 8),
        op("replace", "/templates/upper~01/nested/1", 7),
    ])
    assert result["templates"] == {"office/1": {"nested": [8, 2]}, "upper~1": {"nested": [9, 7]}}
    assert plan["templates"]["office/1"]["nested"] == [1, 2]


@pytest.mark.parametrize("bad", [
    {"path": "/templates/office"}, {"path": "/templates/inUse"}, {"path": "/templates"},
    {"path": "/templates/office/doors"}, {"path": "/templates/"}, {"path": "/templates/   "},
    {"path": "/instances/-"}, {"path": ""}, {"path": "/templates/~2"},
    {"from": "/templates/unknown"}, {"from": "/templates/inUse"},
    {"from": "/templates/office/spaces"}, {"from": "/instances/0"}, {"from": "/templates"},
    {"from": ""}, {"from": None}, {"from": ["templates", "office"]},
    {"value": {}}, {"reason": ""}, {"source_refs": []}, {"source_refs": [""]},
])
def test_only_whole_existing_templates_can_be_copied_to_an_unused_key(bad):
    plan = _parametric_function_plan()
    plan["templates"]["inUse"] = None
    unchanged = copy.deepcopy(plan)
    with pytest.raises(ValueError):
        subject._apply(plan, [op("replace", "/instances/0/height", 4), {**_clone(), **bad}])
    assert plan == unchanged


def test_copy_batch_binds_base_and_recovers_with_the_existing_retry_protocol(tmp_path):
    kit = _ParametricFunctionToolkit(tmp_path / "run")
    first = subject.build_parametric(kit, json.dumps(_parametric_function_plan()))
    base = {"candidate": first["candidate"], "expected_sha": first["parametric"]["plan_sha256"]}
    original = _parametric_file_hashes(kit.run)
    operations = [_clone(), op("replace", "/templates/upper/spaces/99/role", "meeting"),
                  op("replace", "/instances/0/template", "upper")]
    stale = subject.patch_parametric(kit, json.dumps(operations), **{**base, "expected_sha": "0" * 64})
    assert "stale" in stale["error"] and not stale["saved_candidate"]
    failed = subject.patch_parametric(kit, json.dumps(operations), **base)
    assert failed["error_details"]["operation_index"] == 1
    assert not failed["save_effects"]["geometry_applied"] and len(kit.calls) == 1
    assert all(_parametric_file_hashes(kit.run)[key] == digest for key, digest in original.items())
    request = {"retry_failed_batch": {k: failed["failed_batch"][k] for k in ("id", "sha256")},
               "edits": [{"op": "replace", "index": 1,
                          "operation": op("replace", "/templates/upper/spaces/0/role", "meeting")}]}
    saved = subject.patch_parametric(kit, json.dumps(request), **base)
    assert saved["saved_candidate"] == "candidate_02"
    result = subject.inspect_parametric(kit, saved["candidate"], full=True)["value"]
    assert result["templates"]["office"]["spaces"][0]["role"] == "office"
    assert result["templates"]["upper"]["spaces"][0]["role"] == "meeting"
    assert result["instances"][0]["template"] == "upper"
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert audit["operations"][0] == _clone()
    assert audit["new_draft_sha256"] == saved["draft_sha256"]
    assert subject.patch_parametric(kit, json.dumps(request), **base)["retry_receipt"]["status"] == "reused"
    assert len(kit.calls) == 2


def test_bad_copied_geometry_keeps_repairable_draft(tmp_path):
    kit = _ParametricFunctionToolkit(tmp_path / "run")
    first = subject.build_parametric(kit, json.dumps(_parametric_function_plan()))
    ops = [_clone(), op("remove", "/templates/upper/footprint"),
           op("replace", "/instances/0/template", "upper")]
    failed = subject.patch_parametric(kit, json.dumps(ops), candidate=first["candidate"],
                                      expected_sha=first["parametric"]["plan_sha256"])
    assert failed["error"] and not failed["saved_candidate"] and "failed_batch" not in failed
    draft = subject.inspect_parametric(kit, draft=failed["draft"])
    fixed = subject.patch_parametric(kit, json.dumps([
        op("add", "/templates/upper/footprint", _parametric_function_plan()["templates"]["office"]["footprint"])
    ]), draft=failed["draft"], expected_sha=draft["plan_sha256"])
    assert fixed["saved_candidate"] == "candidate_02"
