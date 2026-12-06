"""Compact patches preserve the ordinary update, provenance and retry semantics."""
import copy
import json

import pytest

from scripts.tool_scripts import bim_agent_parametric as patch
from scripts.tool_scripts.bim_agent_batch import BatchExpansionError, expand_batch_operations as expand
from tests.test_bim_agent_tools import _ParametricFunctionToolkit, _parametric_function_plan


EVIDENCE = {"reason": "Same observed facade band", "source_refs": ["section:003"]}


def group(*changes, at=""):
    return {"op": "batch", **EVIDENCE, "at": at, "changes": list(changes)}


def test_repeated_declared_changes_match_explicit_patches_in_order():
    floor = {"doors": list(range(15)), "window_rows": [{"z": [1, 2]} for _ in range(4)]}
    base = {"templates": {"A/1": floor}, "instances": [], "continuous_spaces": [{} for _ in range(9)]}
    instances = [{"id": "B", "template": "upper"}, {"id": "C", "template": "upper"}]
    compact = [
        group(["copy", "", "/templates/A~11"], ["remove", "/doors/0", 12],
              ["replace", "/window_rows/{i}/z", [1, 3], [0, 3]], at="/templates/upper"),
        {"op": "test", "path": "/templates/upper/doors", "value": [12, 13, 14]},
        group(["append", "/instances", instances],
              ["add", "/continuous_spaces/{i}/instance_ids", ["B", "C"], [0, 8]]),
    ]
    original = copy.deepcopy(compact)
    explicit = [
        {"op": "copy", "path": "/templates/upper", "from": "/templates/A~11", **EVIDENCE},
        *[{"op": "remove", "path": "/templates/upper/doors/0", **EVIDENCE} for _ in range(12)],
        *[{"op": "replace", "path": f"/templates/upper/window_rows/{i}/z", "value": [1, 3],
           **EVIDENCE} for i in range(4)],
        compact[1],
        *[{"op": "add", "path": "/instances/-", "value": item, **EVIDENCE} for item in instances],
        *[{"op": "add", "path": f"/continuous_spaces/{i}/instance_ids",
           "value": ["B", "C"], **EVIDENCE} for i in range(9)],
    ]
    operations = expand(compact)
    assert operations == explicit and expand(operations) is operations
    assert len(json.dumps(compact)) < len(json.dumps(explicit)) / 3
    updated = patch._apply(base, operations)
    assert updated == patch._apply(base, explicit)
    updated["templates"]["upper"]["window_rows"][0]["z"][0] = 99
    assert updated["templates"]["upper"]["window_rows"][1]["z"] == [1, 3]
    assert base["templates"]["A/1"]["doors"] == list(range(15))
    assert compact == original


def test_rejected_batch_is_atomic_then_retries_by_expanded_index(tmp_path):
    kit = _ParametricFunctionToolkit(tmp_path / "run")
    first = patch.build_parametric(kit, json.dumps(_parametric_function_plan()))
    base = {"candidate": first["candidate"], "expected_sha": first["parametric"]["plan_sha256"]}
    compact = [group(["copy", "", "/templates/office"], ["replace", "/spaces/0/role", "meeting"],
                     at="/templates/upper"),
               group(["replace", "/instances/9/template", "upper"])]
    failed = patch.patch_parametric(kit, json.dumps(compact), **base)
    assert not failed["saved_candidate"] and len(kit.calls) == 1
    assert failed["error_details"]["operation_index"] == 2
    assert failed["failed_batch"]["operation_count"] == 3
    retry = {"retry_failed_batch": {k: failed["failed_batch"][k] for k in ("id", "sha256")},
             "edits": [{"op": "replace", "index": 2, "operation": {
                 "op": "replace", "path": "/instances/0/template", "value": "upper", **EVIDENCE}}]}
    saved = patch.patch_parametric(kit, json.dumps(retry), **base)
    assert saved["saved_candidate"] == "candidate_02" and len(kit.calls) == 2
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert audit["operations"] == expand(compact)[:2] + [retry["edits"][0]["operation"]]
    plan = patch.inspect_parametric(kit, saved["candidate"], full=True)["value"]
    assert plan["templates"]["office"]["spaces"][0]["role"] == "office"
    assert plan["templates"]["upper"]["spaces"][0]["role"] == "meeting"
    assert plan["instances"][0]["template"] == "upper"


@pytest.mark.parametrize("row", [
    [], {}, ["batch", "/templates", {}], ["copy", "/templates/A", "B"],
    ["remove", "/templates/1", 2], ["remove", "/instances/-", 2], ["remove", "/instances/01", 2],
    ["remove", "/instances/0", False], ["remove", "/instances/0", 0], ["remove", "/instances/0", 1001],
    ["append", "/templates", [1]], ["append", "/instances", []], ["append", "/instances", {}],
    ["add", "/instances/{i}", 1], ["replace", "/instances/{i}", 1, [2, 1]],
    ["add", "/instances/{i}", 1, [0, 1000]], ["add", "/instances/{i}", 1, [False, 3]],
    ["add", "/instances/{i}/{i}", 1, [0, 1]], ["replace", "/templates/X{i}", 1, [0, 1]],
    ["add", "/instances", 1, [0, 1]], ["add", "", {}], ["remove", "/~2"],
])
def test_invalid_change_identifies_group_and_row(row):
    with pytest.raises(ValueError, match=r"operations\[0\]: changes\[1\]"):
        expand([group(["remove", "/instances/0"], row)])


@pytest.mark.parametrize("fields", [{"extra": 1}, {"source_refs": []}, {"source_refs": [" "]},
                                    {"reason": " "}, {"changes": []}, {"at": "templates"}])
def test_invalid_envelope(fields):
    with pytest.raises(ValueError):
        expand([{**group(["remove", "/instances/0"]), **fields}])


def test_bounded_expansion_and_existing_patch_restrictions():
    thousand = group(["remove", "/instances/0", 1000])
    assert len(expand([thousand])) == 1000
    with pytest.raises(ValueError, match="1000"):
        expand([thousand, {"op": "remove"}])
    with pytest.raises(ValueError, match="1 MiB"):
        expand([group(["add", "/assumptions/-", "文" * 350000])])
    with pytest.raises(ValueError, match="4 MiB"):
        expand([group(["replace", "/instances/{i}/id", "z" * 4600, [0, 999]])])
    with pytest.raises(ValueError, match="explicit parametric field"):
        patch._apply({}, expand([group(["add", "/other", 1])]))
    with pytest.raises(ValueError, match="copy requires"):
        patch._apply({}, expand([group(["copy", "/instances/0", "/templates/A"])]))


@pytest.mark.parametrize("collection", ["window_rows", "opening_rows"])
def test_compact_spans_match_explicit_window_and_opening_changes(collection):
    # Same nested variable-length arrays as the Telford facade templates.
    plan = {"templates": {"typical": {collection: [
        {"spans": [[1.2, 2.9], [4.1, 5.8], [7, 8.7]]}]}}}
    path = f"/{collection}/0/spans"
    compact = [group(["remove", path + "/1", 2], ["append", path, [[4, 6], [7, 9]]],
                     at="/templates/typical")]
    full = "/templates/typical" + path
    explicit = [{"op": "remove", "path": full + "/1", **EVIDENCE} for _ in range(2)]
    explicit += [{"op": "add", "path": full + "/-", "value": span, **EVIDENCE}
                 for span in [[4, 6], [7, 9]]]
    assert expand(compact) == explicit
    updated = patch._apply(plan, expand(compact))
    assert updated["templates"]["typical"][collection][0]["spans"] == [[1.2, 2.9], [4, 6], [7, 9]]


@pytest.mark.parametrize("target", [
    "/templates/A~11/spaces/8/holes", "/instances/1/spanning_space_ids",
    "/repeats/11/exclude_ids", "/repeats/0/spanning_space_ids", "/core_connections/0/instance_ids",
    "/continuous_spaces/9/repeat_ids", "/enclosure_declaration/boundaries", "/enclosure_declaration/spaces",
])
def test_variable_length_arrays_accept_count_and_append(target):
    assert expand([group(["remove", target + "/3", 1], ["append", target, ["v"]])]) == [
        {"op": "remove", "path": target + "/3", **EVIDENCE},
        {"op": "add", "path": target + "/-", "value": "v", **EVIDENCE}]


@pytest.mark.parametrize("target", [
    "/templates/T/window_rows/00/spans", "/templates/T/opening_rows/-/spans",
    "/templates/T/window_rows/0/z", "/templates/T/spaces/3/rect", "/templates/T/footprint",
    "/templates/T/window_rows/0/spans/0", "/templates/T/spaces/0/holes/0", "/instances/0/exclude_ids",
])
def test_nested_path_rejection_identifies_unexpanded_change(target):
    operations = [group(["remove", "/instances/0", 21]),
                  group(["remove", "/connections/0", 10], ["append", target, [1]])]
    with pytest.raises(BatchExpansionError) as exc:
        expand(operations)
    assert (exc.value.operation_index, exc.value.change_index) == (1, 1)
    assert exc.value.details == {"kind": "parametric_batch_expansion", "operation_index": 1,
                                 "change_index": 1, "index_base": 0, "applied": False}
    with pytest.raises(BatchExpansionError) as exc:
        expand([operations[0], {**operations[1], "reason": ""}])
    assert (exc.value.operation_index, exc.value.change_index) == (1, None)


@pytest.mark.parametrize("operation", [
    group(["remove", "/instances/0", 1001]), group(["replace", "/instances/{i}/z", 4, [100, 1100]]),
    group(["remove", "/instances/0", 1000], ["remove", "/instances/0"]),
    group(*[["remove", "/instances/0"]] * 1001), group(["append", "/instances", ["x"] * 1001]),
    group(["add", "/assumptions/-", "z" * 1048576]),
    group(["replace", "/instances/{i}/id", "z" * 4600, [0, 999]]),
])
def test_excessive_input_or_expansion_does_not_offer_local_replay(operation):
    with pytest.raises(ValueError) as exc:
        expand([operation])
    assert not isinstance(exc.value, BatchExpansionError)


def test_copy_conflicts_preview_all_target_names_without_mutating_or_predicting_past_reset():
    from scripts.tool_scripts.bim_agent_batch import copy_collision_hints
    from scripts.tool_scripts.bim_agent_parametric import _apply, _PatchError

    value = {"templates": {key: {} for key in ("low", "high", "removed", "first/floor")}}
    operations = [{"op": "copy", "path": "/templates/" + key, "from": "/templates/low",
                   "reason": "same core", "source_refs": ["plan"]}
                  for key in ("high", "first~1floor", "removed", "new", "new")]
    operations.insert(2, {"op": "remove", "path": "/templates/removed"})
    operations.extend([{"op": "replace", "path": "/templates", "value": {}}, operations[0]])
    before = repr(value)
    hints = copy_collision_hints(value, operations, 0)
    assert [item["index"] for item in hints["copy_target_conflicts"]] == [0, 1, 5]
    with pytest.raises(_PatchError) as exc:
        _apply(value, operations)
    assert exc.value.details["copy_target_conflicts"] == hints["copy_target_conflicts"]
    assert repr(value) == before
