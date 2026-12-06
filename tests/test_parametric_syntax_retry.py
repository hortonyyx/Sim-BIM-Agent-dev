"""A bad delimiter in a large batch should cost one local edit, never a silent write."""
import asyncio
import hashlib
import json

import pytest

from scripts.tool_scripts import bim_agent_parametric as subject
from tests.test_bim_agent_tools import (
    _ParametricFunctionToolkit, _parametric_file_hashes, _parametric_function_op as op,
    _parametric_function_plan,
)


@pytest.fixture
def base(tmp_path):
    kit = _ParametricFunctionToolkit(tmp_path / "run")
    saved = subject.build_parametric(kit, json.dumps(_parametric_function_plan()))
    return kit, {"candidate": saved["candidate"], "expected_sha": saved["parametric"]["plan_sha256"]}


def reject(kit, args, raw):
    before = _parametric_file_hashes(kit.run)
    failure = subject.patch_parametric(kit, raw, **args)
    assert not failure["save_effects"]["geometry_applied"] and not failure["saved_candidate"]
    batch = failure["failed_batch"]
    after = _parametric_file_hashes(kit.run)
    audit_name = f"parametric_patch_failures/{batch['id']}.json"
    assert {key: val for key, val in after.items() if key != audit_name} == before
    record = json.loads((kit.run / audit_name).read_bytes())
    assert batch["sha256"] == after[audit_name] and record["raw_operations_json"] == raw
    assert batch["raw_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert len(batch["syntax"]["context"]) <= 192
    assert batch["retry_arguments"]["expected_plan_sha256"] == args["expected_sha"]
    return batch


@pytest.mark.parametrize("count", [53, 60])
def test_delimiter_before_reason_retains_large_batch_and_reuses_receipt(base, count):
    # The parser reports the colon following "reason", ten code points after
    # the premature closing brace. Include non-ASCII text to test offset units.
    kit, args = base
    changes = [op("add", "/assumptions/-", f"测量 🏢 {i}") for i in range(count - 1)]
    changes.append({"op": "replace", "path": "/unresolved", "value": ["待确认"],
                    "reason": "observed gap", "source_refs": ["plan"]})
    raw = json.dumps(changes, ensure_ascii=False, separators=(",", ":"))
    index = raw.rindex(',"reason"')
    batch = reject(kit, args, raw[:index] + "}" + raw[index:])
    assert batch["syntax"]["suggested"] and batch["syntax"]["offset"] == index + 10
    retry = batch["retry_arguments"]["operations_json"]
    assert len(retry) < 250 and json.loads(retry)["syntax_edit"] == {"offset": index, "old": "}", "new": ""}
    saved = subject.patch_parametric(kit, retry, **args)
    assert saved["saved_candidate"] == "candidate_02" and saved["retry_receipt"]["status"] == "completed"
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert audit["operations"] == changes and audit["retry"]["syntax_edit"]["offset"] == index
    files = _parametric_file_hashes(kit.run)
    again = subject.patch_parametric(kit, retry, **args)
    assert again["retry_receipt"]["status"] == "reused" and len(kit.calls) == 2
    divergent = json.loads(retry)
    divergent["syntax_edit"]["new"] = "?"
    refused = subject.patch_parametric(kit, json.dumps(divergent), **args)
    assert "different write attempt" in refused["error"] and "failed_batch" not in refused
    assert _parametric_file_hashes(kit.run) == files


def test_syntax_fix_still_requires_semantic_checks_and_supports_indexed_retry(base):
    kit, args = base
    raw = json.dumps([op("replace", "/connections", [])])[:-1]
    batch = reject(kit, args, raw)
    result = subject.patch_parametric(kit, batch["retry_arguments"]["operations_json"], **args)
    assert result["error_details"]["operation_index"] == 0 and len(kit.calls) == 1
    retry = json.loads(result["failed_batch"]["retry_arguments"]["operations_json"])
    retry["edits"] = [{"op": "replace", "index": 0, "operation": op("add", "/connections", [])}]
    saved = subject.patch_parametric(kit, json.dumps(retry), **args)
    assert saved["saved_candidate"] == "candidate_02"


def test_manual_edit_then_second_syntax_error_uses_new_context_and_expands_batch(base):
    kit, args = base
    compact = [{"op": "batch", "reason": "correction", "source_refs": ["plan"],
                "changes": [["append", "/assumptions", ["one", "two"]]]}]
    raw = json.dumps(compact).replace('"op":', '"op"!?')[:-1]
    batch = reject(kit, args, raw)
    assert not batch["syntax"]["suggested"]
    request = json.loads(batch["retry_arguments"]["operations_json"])
    request["syntax_edit"] = {"offset": raw.index("!?"), "old": "!?", "new": ":"}
    second = subject.patch_parametric(kit, json.dumps(request), **args)["failed_batch"]
    assert second["id"] != batch["id"] and second["syntax"]["suggested"]
    saved = subject.patch_parametric(kit, second["retry_arguments"]["operations_json"], **args)
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert [item["value"] for item in audit["operations"]] == ["one", "two"]
    assert len(kit.calls) == 2


@pytest.mark.parametrize("change", [
    "offset", "negative", "boolean", "old", "noop", "too_long", "edits", "extra", "hash", "stale", "tamper",
])
def test_invalid_or_unbound_repairs_never_build(base, change):
    kit, args = base
    raw = json.dumps([op("add", "/assumptions/-", "a" * 300)])[:-1]
    batch = reject(kit, args, raw)
    request = json.loads(batch["retry_arguments"]["operations_json"])
    edit = request["syntax_edit"]
    if change == "offset":
        edit["offset"] = 12
    elif change == "negative":
        edit["offset"] = -1
    elif change == "boolean":
        edit["offset"] = True
    elif change == "old":
        edit["old"] = "wrong"
    elif change == "noop":
        edit["new"] = ""
    elif change == "too_long":
        edit["new"] = " " * 64 + "]"
    elif change == "edits":
        request = {"retry_failed_batch": request["retry_failed_batch"], "edits": []}
    elif change == "extra":
        edit["extra"] = True
    elif change == "hash":
        request["retry_failed_batch"]["sha256"] = "0" * 64
    elif change == "stale":
        other = subject.build_parametric(kit, json.dumps(_parametric_function_plan()))
        args["candidate"] = other["candidate"]
    elif change == "tamper":
        path = kit.run / "parametric_patch_failures" / (batch["id"] + ".json")
        record = json.loads(path.read_bytes())
        record["raw_operations_json"] = raw.replace("aaa", "bbb")
        path.write_text(json.dumps(record), encoding="utf-8")
        request["retry_failed_batch"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    before, calls = _parametric_file_hashes(kit.run), len(kit.calls)
    result = subject.patch_parametric(kit, json.dumps(request), **args)
    assert result["error"] and "failed_batch" not in result and len(kit.calls) == calls
    assert _parametric_file_hashes(kit.run) == before


def test_syntax_repair_never_captures_malformed_retry_envelope_or_stale_request(base):
    kit, args = base
    before = _parametric_file_hashes(kit.run)
    for raw, kwargs in [('{"retry_failed_batch":', args), ("[", {**args, "expected_sha": "0" * 64})]:
        result = subject.patch_parametric(kit, raw, **kwargs)
        assert result["error"] and "failed_batch" not in result
    assert _parametric_file_hashes(kit.run) == before


@pytest.mark.parametrize("compact", [False, True])
def test_mcp_returns_executable_retry_without_repeating_side_effect_options(tmp_path, compact):
    from tests.test_bim_agent_tools import _run_with_one_image, _server_session, _json_result
    run = _run_with_one_image(tmp_path)

    async def scenario():
        async with _server_session(run, readonly=False) as session:
            first = _json_result(await session.call_tool("build_parametric_bim", {
                "plan_json": json.dumps(_parametric_function_plan())}))
            raw = (json.dumps([_compact(["append", "/assumptions", "missing array"])]) if compact else
                   json.dumps([op("add", "/assumptions/-", "local repair")])[:-1])
            failed = await session.call_tool("patch_parametric_bim", {
                "candidate": first["candidate"], "expected_plan_sha256": first["parametric"]["plan_sha256"],
                "operations_json": raw,
                "mesh_observations": ["mesh_001"], "inferences_json": "[]"})
            assert failed.isError
            args = failed.structuredContent["failed_batch"]["retry_arguments"]
            assert set(args) == {"candidate", "expected_plan_sha256", "operations_json"}
            if compact:
                request = json.loads(args["operations_json"])
                request["compact_edit"]["change"] = ["append", "/assumptions", ["local repair"]]
                args["operations_json"] = json.dumps(request)
            saved = _json_result(await session.call_tool("patch_parametric_bim", args))
            again = _json_result(await session.call_tool("patch_parametric_bim", args))
            assert saved["saved_candidate"] == again["saved_candidate"] == "candidate_02"
            assert again["retry_receipt"]["status"] == "reused"
            assert not again["save_effects"]["created_candidates"]

    asyncio.run(scenario())


def _compact(*rows):
    return {"op": "batch", "reason": "observed", "source_refs": ["plan"], "changes": list(rows)}


def _scattered_closers(count):
    raw, edits, values = "[", [], []
    for i in range(count):
        # Include escaped quotes, backslashes and apparent structural characters in strings.
        values.append(f'测量 {i} 🏢 "}}]{{[" \\ }}]}}')
        group = json.dumps(_compact(["append", "/assumptions", [values[-1]]]), ensure_ascii=False)
        if i:
            raw += ","
        close = "}" if i % 2 == 0 else "]"
        index = len(group) - (2 if close == "}" else 1)
        edits.append({"offset": len(raw) + index, "old": close, "new": ""})
        raw += group[:index] + close + group[index:]
    return raw + "]", edits, values


def _missing_changes_closers(count):
    raw, edits, values = "[", [], []
    for i in range(count):
        values.append(f'楼层 {i} 🏢 "}}]{{[" \\ }}]}}')
        group = json.dumps(_compact(["append", "/assumptions", [values[-1]]]), ensure_ascii=False)
        raw += ("," if i else "") + group[:-2] + " \n "
        edits.append({"offset": len(raw), "old": "", "new": "]"})
        raw += "}"
    return raw + "," + json.dumps(_compact(["add", "/assumptions/-", "tail"])) + "]", edits, values


@pytest.mark.parametrize("count", [2, 4, 6])
def test_missing_batch_changes_closers_require_exact_approval_and_preserve_all_rows(base, count):
    kit, args = base
    raw, edits, values = _missing_changes_closers(count)
    batch = reject(kit, args, raw)
    assert batch["syntax"]["syntax_edits"] == edits and len(kit.calls) == 1
    retry = batch["retry_arguments"]["operations_json"]
    modified = json.loads(retry)
    modified["syntax_edits"][-1]["new"] = "]]"
    assert "exactly match" in subject.patch_parametric(kit, json.dumps(modified), **args)["error"]
    assert len(kit.calls) == 1
    result = subject.patch_parametric(kit, retry, **args)
    audit = json.loads((kit.run / result["parametric"]["patch"]["file"]).read_bytes())
    assert audit["retry"]["syntax_edits"] == edits
    assert [row["value"] for row in audit["operations"]] == values + ["tail"]
    assert subject.patch_parametric(kit, retry, **args)["retry_receipt"]["status"] == "reused"
    assert len(kit.calls) == 2


def test_no_multi_insertion_for_other_arrays_nested_changes_invalid_rows_or_mixed_errors(base):
    kit, args = base
    raw, edits, _ = _missing_changes_closers(2)
    i = edits[1]["offset"]
    nested = '{"op":"add","path":"/assumptions/-","value":{"op":"batch","changes":[["remove","/a"]}}'
    for invalid in (raw.replace('"changes"', '"source_info"'), raw.replace('"batch"', '"add"'),
                    "[" + nested + "," + nested + "]", raw.replace('"append"', '"invalid"'),
                    raw[:i] + "]]" + raw[i:], _missing_changes_closers(7)[0]):
        assert "syntax_edits" not in reject(kit, args, invalid)["syntax"]
    assert len(kit.calls) == 1


@pytest.mark.parametrize("count", [2, 6])
def test_multiple_closers_one_explicit_retry_uses_original_offsets_and_preserves_strings(base, count):
    kit, args = base
    raw, edits, values = _scattered_closers(count)
    batch = reject(kit, args, raw)
    assert batch["syntax"]["syntax_edits"] == edits
    retry = batch["retry_arguments"]["operations_json"]
    assert json.loads(retry)["syntax_edits"] == edits and len(kit.calls) == 1
    saved = subject.patch_parametric(kit, retry, **args)
    assert saved["saved_candidate"] == "candidate_02"
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert audit["retry"]["syntax_edits"] == edits
    assert [row["value"] for row in audit["operations"]] == values
    assert subject.patch_parametric(kit, retry, **args)["retry_receipt"]["status"] == "reused"
    assert len(kit.calls) == 2


def test_multiple_closers_still_allow_explicit_single_edit_and_later_manual_repair(base):
    kit, args = base
    raw, edits, _ = _scattered_closers(2)
    batch = reject(kit, args, raw)
    retry = json.loads(batch["retry_arguments"]["operations_json"])
    retry["syntax_edit"] = retry.pop("syntax_edits")[0]
    second = subject.patch_parametric(kit, json.dumps(retry), **args)["failed_batch"]
    assert "syntax_edits" not in second["syntax"] and len(kit.calls) == 1
    next_retry = second["retry_arguments"]["operations_json"]
    assert json.loads(next_retry)["syntax_edit"]["offset"] == edits[1]["offset"] - 1
    assert subject.patch_parametric(kit, next_retry, **args)["saved_candidate"] == "candidate_02"


@pytest.mark.parametrize("change", ["omitted", "float", "reordered", "value", "shifted", "extra", "base", "record"])
def test_multi_retry_cannot_change_suggestion_or_bypass_binding(base, change):
    kit, args = base
    raw, _, _ = _scattered_closers(3)
    batch = reject(kit, args, raw)
    retry = json.loads(batch["retry_arguments"]["operations_json"])
    edits = retry["syntax_edits"]
    if change == "omitted":
        edits.pop()
    elif change == "float":
        edits[0]["offset"] = float(edits[0]["offset"])
    elif change == "reordered":
        edits.reverse()
    elif change == "value":
        edits[0]["new"] = " "
    elif change == "shifted":
        edits[1]["offset"] -= 1
    elif change == "extra":
        retry["syntax_edit"] = edits[0]
    elif change == "base":
        args["candidate"] = subject.build_parametric(kit, json.dumps(_parametric_function_plan()))["candidate"]
    elif change == "record":
        path = kit.run / "parametric_patch_failures" / (batch["id"] + ".json")
        record = json.loads(path.read_bytes())
        edits[0]["offset"] -= 1
        record["error_details"]["syntax_edits"] = edits
        path.write_text(json.dumps(record), encoding="utf-8")
        retry["retry_failed_batch"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    before = _parametric_file_hashes(kit.run)
    refused = subject.patch_parametric(kit, json.dumps(retry), **args)
    assert refused["error"] and "failed_batch" not in refused
    assert _parametric_file_hashes(kit.run) == before


def test_multiple_suggestions_require_only_forced_closers_and_complete_operation_array(base):
    kit, args = base
    raw, edits, _ = _scattered_closers(2)
    i = edits[1]["offset"]
    for rejected in (_scattered_closers(7)[0], raw[:-1], raw[:i] + "," + raw[i + 1:],
                     raw.replace('"batch"', '"unknown"'), raw.replace('"op"', '"other"')):
        batch = reject(kit, args, rejected)
        assert "syntax_edits" not in batch["syntax"]
        request = json.loads(batch["retry_arguments"]["operations_json"])
        assert "syntax_edit" in request
        request["syntax_edits"] = edits
        del request["syntax_edit"]
        assert subject.patch_parametric(kit, json.dumps(request), **args)["error"]
    assert len(kit.calls) == 1


def _compact_failure(kit, args, operations):
    before = _parametric_file_hashes(kit.run)
    failure = subject.patch_parametric(kit, json.dumps(operations), **args)
    assert not failure["save_effects"]["geometry_applied"] and not failure["saved_candidate"]
    assert failure["error_details"]["kind"] == "parametric_batch_expansion"
    batch = failure["failed_batch"]
    audit_name = f"parametric_patch_failures/{batch['id']}.json"
    assert {k: v for k, v in _parametric_file_hashes(kit.run).items() if k != audit_name} == before
    assert json.loads((kit.run / audit_name).read_bytes())["operations"] == operations
    assert len(batch["compact"]["original_excerpt"]) <= 256
    return json.loads(batch["retry_arguments"]["operations_json"])


def test_compact_repair_uses_raw_indices_retains_unaffected_rows_and_reuses_receipt(base):
    kit, args = base
    additions = [f"measurement {i}" for i in range(80)]
    operations = [_compact(["append", "/assumptions", additions]),
                  _compact(["add", "/assumptions/-", "before"], ["add", "/assumptions/-"],
                           ["add", "/assumptions/-", "after"]),
                  op("add", "/assumptions/-", "last")]
    request = _compact_failure(kit, args, operations)
    assert request["compact_edit"] == {"operation_index": 1, "change_index": 1, "change": None}
    request["compact_edit"]["change"] = ["add", "/assumptions/-", "repaired"]
    raw = json.dumps(request)
    assert len(raw) < 300
    saved = subject.patch_parametric(kit, raw, **args)
    assert saved["saved_candidate"] == "candidate_02" and len(kit.calls) == 2
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert [row["value"] for row in audit["operations"]] == additions + ["before", "repaired", "after", "last"]
    assert audit["retry"]["compact_edit"] == request["compact_edit"]
    assert subject.patch_parametric(kit, raw, **args)["retry_receipt"]["status"] == "reused"
    request["compact_edit"]["change"][-1] = "different"
    refused = subject.patch_parametric(kit, json.dumps(request), **args)
    assert "different write attempt" in refused["error"] and len(kit.calls) == 2


def test_compact_header_and_missing_rows_repairs_preserve_other_operations(base):
    kit, args = base
    invalid = _compact(["add", "/assumptions/-", "retained"])
    header = {k: v for k, v in invalid.items() if k != "changes"}
    invalid["reason"] = ""
    request = _compact_failure(kit, args, [invalid, header])
    assert request["compact_edit"] == {"operation_index": 0, "header": None}
    request["compact_edit"]["header"] = _compact(["remove", "/unresolved"])
    refused = subject.patch_parametric(kit, json.dumps(request), **args)
    assert "cannot replace" in refused["error"] and "failed_batch" not in refused
    request["compact_edit"]["header"] = header
    second = subject.patch_parametric(kit, json.dumps(request), **args)["failed_batch"]
    next_request = json.loads(second["retry_arguments"]["operations_json"])
    assert next_request["compact_edit"] == {"operation_index": 1, "group": None}
    next_request["compact_edit"]["group"] = _compact(["add", "/assumptions/-", "restored"])
    saved = subject.patch_parametric(kit, json.dumps(next_request), **args)
    audit = json.loads((kit.run / saved["parametric"]["patch"]["file"]).read_bytes())
    assert [row["value"] for row in audit["operations"]] == ["retained", "restored"]


def test_compact_repair_can_then_reject_invalid_expanded_target(base):
    kit, args = base
    request = _compact_failure(kit, args, [_compact(["append", "/assumptions", ["a", "b"]], [])])
    request["compact_edit"]["change"] = ["replace", "/instances/98/template", "office"]
    rejected = subject.patch_parametric(kit, json.dumps(request), **args)
    assert len(kit.calls) == 1 and rejected["error_details"]["operation_index"] == 2
    assert "compact" not in rejected["failed_batch"] and rejected["failed_batch"]["operation_count"] == 3
    assert "edits" in json.loads(rejected["failed_batch"]["retry_arguments"]["operations_json"])


@pytest.mark.parametrize("change", [
    "wrong_group", "wrong_row", "bool", "extra", "edits", "noop", "stale", "oversize_retry", "hash",
])
def test_compact_repair_rejects_unbound_or_oversize_changes_without_writes(base, change):
    kit, args = base
    request = _compact_failure(kit, args, [_compact([], ["add", "/assumptions/-", "keep"])])
    edit = request["compact_edit"]
    edit["change"] = ["add", "/assumptions/-", "corrected"]
    if change == "wrong_group":
        edit["operation_index"] = -1
    elif change == "wrong_row":
        edit["change_index"] = 1
    elif change == "bool":
        edit["change_index"] = False
    elif change == "extra":
        edit["header"] = {}
    elif change == "edits":
        del request["compact_edit"]
        request["edits"] = [{"op": "remove", "index": 0}]
    elif change == "noop":
        edit["change"] = []
    elif change == "stale":
        args["candidate"] = subject.build_parametric(kit, json.dumps(_parametric_function_plan()))["candidate"]
    elif change == "oversize_retry":
        edit["change"] = ["append", "/assumptions", ["a"] * 1000]
    elif change == "hash":
        request["retry_failed_batch"]["sha256"] = "0" * 64
    before = _parametric_file_hashes(kit.run)
    refused = subject.patch_parametric(kit, json.dumps(request), **args)
    assert refused["error"] and "failed_batch" not in refused
    assert _parametric_file_hashes(kit.run) == before


def test_over_limit_compact_inputs_receive_no_retry_or_audit(base):
    kit, args = base
    before = _parametric_file_hashes(kit.run)
    malformed = json.dumps([_compact(["add", "/assumptions/-", "图" * 350000])], ensure_ascii=False)[:-1]
    assert "failed_batch" not in subject.patch_parametric(kit, malformed, **args)
    for group in [_compact(["append", "/assumptions", ["a"] * 1001]),
                  _compact(["add", "/assumptions/-", "x" * 1048576]),
                  _compact(["replace", "/instances/{i}/height", 4, [0, 1000]]),
                  _compact(["remove", "/assumptions/0", 1001]),
                  _compact(*([["remove", "/assumptions/0"]] * 1001)),
                  _compact(["replace", "/instances/{i}/height", "x" * 5000, [0, 999]])]:
        refused = subject.patch_parametric(kit, json.dumps([group]), **args)
        assert refused["error"] and "failed_batch" not in refused
    assert _parametric_file_hashes(kit.run) == before
