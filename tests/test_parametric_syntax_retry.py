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


def test_mcp_returns_executable_retry_without_repeating_side_effect_options(tmp_path):
    from tests.test_bim_agent_tools import _run_with_one_image, _server_session, _json_result
    run = _run_with_one_image(tmp_path)

    async def scenario():
        async with _server_session(run, readonly=False) as session:
            first = _json_result(await session.call_tool("build_parametric_bim", {
                "plan_json": json.dumps(_parametric_function_plan())}))
            failed = await session.call_tool("patch_parametric_bim", {
                "candidate": first["candidate"], "expected_plan_sha256": first["parametric"]["plan_sha256"],
                "operations_json": json.dumps([op("add", "/assumptions/-", "local repair")])[:-1],
                "mesh_observations": ["mesh_001"], "inferences_json": "[]"})
            assert failed.isError
            args = failed.structuredContent["failed_batch"]["retry_arguments"]
            assert set(args) == {"candidate", "expected_plan_sha256", "operations_json"}
            saved = _json_result(await session.call_tool("patch_parametric_bim", args))
            again = _json_result(await session.call_tool("patch_parametric_bim", args))
            assert saved["saved_candidate"] == again["saved_candidate"] == "candidate_02"
            assert again["retry_receipt"]["status"] == "reused"
            assert not again["save_effects"]["created_candidates"]

    asyncio.run(scenario())
