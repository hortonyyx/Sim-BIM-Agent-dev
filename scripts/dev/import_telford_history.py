"""Install the four archived Telford benchmark runs without modifying original inputs or outputs.

Run from the repository with python -m scripts.dev.import_telford_history --help.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import tempfile

from src.run_trace.event_data import timestamp, tool_feedback
from src.run_trace.native import Attachments
from src.run_trace.privacy import public_value
from src.workbench.parcel_legacy_geometry import project_legacy_delivery


UNIT = "KB-072"
OBJECT_IDS = ["B397872044302063A0", "B397932039501063A0"]
MESH = "5aba580103abf8506dcbcc3c0b901fa204e321e8f0c103a7ebca6c7ca621de5a"
SHOWCASE = "4cbb6e1b3dcf7dcb89bc7da5f3f43cb1941f8b794cd873a0acebca3a7ee9a06a"
FAILURES = {
    "timeout": {"en": "The product run timed out before delivery.", "zh-CN": "产品运行超时，未交付模型。"},
    "model_failed": {"en": "A model request failed before delivery.", "zh-CN": "模型请求失败，未交付模型。"},
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    return digest(path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def public_text(value, limit=4500):
    value = public_value(value)
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if len(value) <= limit:
        return value
    return value[:limit] + "…"


def fields(source, keys):
    return {k: source[k] for k in keys if k in source}


def portable_records(records, archive_path):
    """Use logical archive paths in public text, retaining exact paths in local provenance."""
    segments = PureWindowsPath(archive_path).parts
    # Status.run is e.g. <benchmark>/runs/T2/G0/attempt-01. Handle embedded JSON and
    # PowerShell-escaped strings as well as paths printed with forward slashes.
    old_root = segments[:-4]
    sep = r"[\\/]+"
    archive_prefix = re.compile(sep.join(re.escape(s.rstrip("\\/")) for s in old_root), re.I)
    user_prefix = re.compile(r"\b[A-Z]:[\\/]+Users[\\/]+[^\\/\s\"'<>:|]+", re.I)

    def visit(value):
        if isinstance(value, str):
            return user_prefix.sub("{user-home}", archive_prefix.sub("{benchmark}", value))
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, dict):
            return {k: visit(v) for k, v in value.items()}
        return value
    return visit(records)


def codex_trace(rollout):
    events, calls, response_ids = [], {}, set()
    step = 1
    for line in rollout.open(encoding="utf-8"):
        record = json.loads(line)
        payload = record["payload"]
        what = payload.get("type")
        when = timestamp(record.get("timestamp"))
        base = {"source": "codex", "turn": 1, "step": step, "time": when}
        if record["type"] == "token_usage_record":
            response_id = payload["response_id"]
            if response_id not in response_ids:
                response_ids.add(response_id)
                events.append({**base, "id": response_id, "kind": "step", "status": "completed",
                               "result": fields(payload["usage"], ("input_tokens", "cached_input_tokens",
                                                                   "output_tokens", "total_tokens"))})
                step += 1
        elif record["type"] == "response_item" and what == "custom_tool_call":
            code = payload.get("input", "")
            call_id = payload["call_id"]
            row = {**base, "id": call_id, "kind": "tool", "call_id": call_id, "tool": payload["name"],
                   "args": {"input": public_text(code)}, "status": "recorded"}
            calls[call_id] = row
            events.append(row)
        elif record["type"] == "response_item" and what == "custom_tool_call_output":
            row = calls[payload["call_id"]]
            output = payload["output"]
            blocks = output if isinstance(output, list) else [{"type": "input_text", "text": output}]
            text = "\n".join(public_text(i.get("text", "")) for i in blocks if i.get("type") == "input_text")
            row.update(status="completed", result={"output": public_text(text),
                       "imageCount": sum("image" in i.get("type", "") for i in blocks)}, endedAt=when)
        elif (record["type"] == "response_item" and what == "message" and payload.get("role") == "assistant"
              and payload.get("phase") in ("commentary", "final_answer")):
            text = "\n".join(i["text"] for i in payload["content"] if i.get("type") == "output_text")
            if text:
                events.append({**base, "id": payload["id"], "kind": "message", "text": public_text(text)})
    return events


def product_trace(directory):
    events, steps, calls = [], {}, {}
    blobs = Attachments(directory.resolve())
    for line in (directory / "events.jsonl").open(encoding="utf-8"):
        record = json.loads(line)
        payload = record["payload"]
        kind = payload["event_type"]
        when = timestamp(record.get("occurred_at"))
        base = {"source": "sim-bim", "turn": 1, "step": len(steps), "time": when, "id": record["event_id"]}
        if kind == "adapter_request":
            row = {**base, "step": len(steps) + 1, "kind": "step", "status": "recorded"}
            steps[record["event_id"]] = row
            events.append(row)
        elif kind == "model_response":
            row = steps[payload["request_event_id"]]
            row.update(status="completed", endedAt=when)
            text = "\n".join(s for s in payload.get("visible_text", []) if isinstance(s, str))
            if text:
                events.append({**base, "step": row["step"], "kind": "message", "text": public_text(text)})
        elif kind == "tool_invocation":
            row = {**base, "kind": "tool", "tool": payload["tool_name"], "call_id": payload["call_id"],
                   "args": {k: public_text(v, 1600) if isinstance(v, (str, list, dict)) else v
                            for k,v in payload["full_arguments"].items()}, "status": "recorded"}
            calls[record["event_id"]] = row
            events.append(row)
        elif kind == "tool_execution":
            row = calls[payload["invocation_event_id"]]
            capture = payload.get("shown_result") or {}
            shown = blobs.capture(capture)
            feedback = tool_feedback(shown)
            result = {"outcome": payload["outcome"], "captureSha256": capture.get("wire_sha256")}
            if feedback:
                result.update(public_value(feedback))
            else:
                result["output"] = public_text(shown)
            failure = bool(feedback.get("error")) or feedback.get("status") in ("error", "failed", "rejected")
            row.update(endedAt=when, status="completed" if payload["outcome"] == "succeeded" and not failure
                       else "failed", result=result)
        elif kind == "run_lifecycle":
            failure = payload.get("model_failure") or {}
            if (req := steps.get(failure.get("request_event_id"))) is not None:
                req.update(status="failed", endedAt=when)
            events.append({**base, "kind": "session", "action": str(payload["action"]),
                           "status": "failed" if failure else "recorded"})
    return events


def source_record(path):
    return {"path": str(path.resolve()), "bytes": path.stat().st_size, "sha256": digest(path)}


def import_run(stage, benchmark, showcase, unit, parcel_glb, pair, arm):
    identity = f"history-{pair.lower()}-{arm.lower()}"
    archive = benchmark / "runs" / pair / arm / "attempt-01"
    out = stage / identity
    out.mkdir()
    audit = read(archive / "audit_summary.json")
    status = read(archive / "status.json")
    settings = read(archive / "config.json")
    state = audit["status"]
    success = state == "delivered"
    require((audit["pair"], audit["arm"], bool(audit["complete_delivery"])) == (pair, arm, success),
            "The archive metadata does not match the expected arm.")
    require((arm == "G0" and success) or (arm == "P" and state in FAILURES), "Unexpected archived outcome.")
    source_files = [p for p in archive.iterdir() if p.is_file()]
    inputs = []
    expected = status["inputs_before"]
    require(status["inputs_unchanged"] and expected == status["inputs_after"] and
            expected["building.glb"] == MESH, "Original inputs do not match the run's frozen hashes.")
    inputs_dir = benchmark / "inputs/telford"
    for filename, checksum in expected.items():
        path = inputs_dir / filename
        require(path.resolve().is_relative_to(inputs_dir.resolve()) and digest(path) == checksum, str(path))
        kind = {".jpg": "image", ".glb": "mesh", ".json": "declaration"}[path.suffix]
        inputs.append({"id": filename, "name": path.name, "kind": kind, "sha256": checksum})
        source_files.append(path)
    if arm == "G0":
        log, = archive.glob("rollout-*.jsonl")
        events = codex_trace(log)
    else:
        native = benchmark / "product/runs" / pair
        events = product_trace(native)
        source_files.extend(native / f for f in ("events.jsonl", "versions.json", "task.txt", "guide.txt"))
    counts = Counter(e["kind"] for e in events)
    require(counts["tool"] == audit["tool_count"] and counts["step"] == audit["request_count"],
            f"Archived request/tool totals disagree for {identity}: {counts}")
    started, ended = timestamp(status["started_at"]), timestamp(status["ended_at"])
    config = {"locale": "zh-CN", "coordinator": {"provider": settings["model_provider"], "model": settings["model"]},
              "workers": [], "taskBrief": (archive / "initial_prompt.txt").read_text("utf-8-sig"),
              "inputs": [{**a, "blockId": "inputs", "caption": ""} for a in inputs],
              "blocks": [{"id": "inputs", "caption": "", "assets": inputs}], "thicknessCandidatesMm": {},
              "edits": None, "parameters": {"arm": arm, "pair": pair, "reasoning_effort": status["reasoning_effort"],
                  "timeout_seconds": status["diagnostic_limit_seconds"], "actual_models": audit["actual_models"],
                  "request_count": counts["step"], "tool_count": counts["tool"]}}
    row = {"id": identity, "label": f"{pair} · {arm}", "status": "completed" if success else "failed",
           "startedAt": started, "endedAt": ended, "elapsedSeconds": audit["end_to_end_seconds"],
           "config": portable_records(public_value(config), status["run"]), "modelSha256": None}
    if not success:
        row.update(failureCode=state, message=FAILURES[state]["en"], messageTranslations=FAILURES[state])
    trace = {"events": events, "meta": {"workspace_name": "Telford House", "locale": "en",
             "started_at": started, "ended_at": ended, "model": settings["model"], "source": f"{pair}/{arm}"}}
    row["traceSha256"] = save(out / "trace.json", portable_records(trace, status["run"]))
    if success:
        submission = archive / "submission"
        viewer, source = submission / "delivery.html", submission / "source_model.json"
        geometry, proof = project_legacy_delivery(source_model=source, viewer=viewer,
            original_glb=inputs_dir / "building.glb", parcel_glb=parcel_glb, unit=unit)
        row["geometrySha256"] = save(out / "geometry.json", geometry)
        save(out / "placement-proof.json", proof)
        shown = showcase if pair == "T2" else viewer
        shutil.copyfile(shown, out / "Sim-BIM.html")
        row["modelSha256"] = digest(out / "Sim-BIM.html")
        require(row["modelSha256"] == digest(shown), "The copied viewer does not match its original.")
        source_files += [source, viewer, shown, benchmark / "evaluation/pairs" / pair /
                         ("Y" if pair == "T2" else "X") / "viewer.html"]
    save(out / "provenance.json", {"benchmark": "harness-advantage-proposal-20261026",
         "pair": pair, "arm": arm, "attempt": "attempt-01", "originalStatus": state,
         "files": [source_record(p) for p in sorted(set(source_files))]})
    return row


def install(sample, benchmark, showcase, output):
    manifest = read(sample / "样本资料/高清建筑清单.json")
    selected = read(sample / "筛选清单.json")
    unit, = (u for u in manifest["models"] if u["id"] == UNIT)
    require(UNIT in selected["retained"] and sorted(unit["source_object_ids"]) == OBJECT_IDS,
            "The sample does not identify Telford House using both official object IDs.")
    require(digest(showcase) == SHOWCASE, "The T2/G0 presentation must match its verified showcase copy.")
    parcel_glb = sample / "高清建筑" / (UNIT + ".glb")
    require(digest(parcel_glb) == unit["sha256_full_resolution"], "The parcel GLB checksum does not match.")
    parent = output / "历史成果"
    parent.mkdir(exist_ok=True, parents=True)
    target = parent / UNIT
    with tempfile.TemporaryDirectory(dir=parent, prefix=".telford-import-") as temporary:
        stage = Path(temporary) / UNIT
        stage.mkdir()
        rows = [import_run(stage, benchmark, showcase, unit, parcel_glb, pair, arm)
                for pair in ("T1", "T2") for arm in ("G0", "P")]
        save(stage / "registry.json", {"schema": "sim-bim.parcel-history.v1", "unitId": UNIT,
            "names": {"en": "Telford House", "zh-CN": "德福大厦"}, "sourceObjectIds": OBJECT_IDS,
            "sourceMeshSha256": MESH, "preferredRootId": "history-t2-g0", "runs": rows})
        try:
            stage.rename(target)
        except OSError:
            if not target.is_dir():
                raise
            generated = {p.relative_to(stage): digest(p) for p in stage.rglob("*") if p.is_file()}
            existing = {p.relative_to(target): digest(p) for p in target.rglob("*") if p.is_file()}
            require(existing == generated, f"An existing import differs; leaving it intact: {target}")
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample-root", required=True, type=Path, help="Read-only reviewed sample with KB-072 GLB.")
    parser.add_argument("--output-root", required=True, type=Path, help="Publish under this directory's 历史成果/KB-072.")
    parser.add_argument("--benchmark", required=True, type=Path, help="Archived harness-advantage-proposal-20261026.")
    parser.add_argument("--showcase", required=True, type=Path, help="Existing single-file T2/G0 desktop presentation.")
    args = parser.parse_args()
    print(install(args.sample_root.resolve(), args.benchmark.resolve(), args.showcase.resolve(), args.output_root.resolve()))


if __name__ == "__main__":
    main()
