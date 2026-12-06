"""Read-only DeepSeek Harness workbench metrics. No network requests or model calls.

python -B scripts/dev/dsh_run_metrics.py RUN [--wire] [--turns] [--verify]

RUN is a workbench run or its production/ directory. Re-run against an active
directory for a snapshot. No prompts, tool contents, headers or cache keys are
printed. Time fields are seconds relative to launch unless marked UTC.
A matching input prefix does not guarantee a cache hit. Concurrent worker time
can overlap tool execution and is never added to coordinator wall time.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import re
import time
import zlib


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def journal(path):
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                if line.strip():
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:
                        # A snapshot can race an append. Do not hide corrupt complete rows.
                        if line.endswith(b"\n"):
                            raise
                        return


def usage(raw):
    inputs = raw.get("input_tokens", raw.get("prompt_tokens"))
    details = raw.get("input_tokens_details") or raw.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", raw.get("prompt_cache_hit_tokens"))
    return {"input": inputs, "cached": cached,
            "output": raw.get("output_tokens", raw.get("completion_tokens"))}


def totals(rows):
    # An unreported cache counter is unknown, not a cache miss.
    def complete_sum(key):
        values = [r[key] for r in rows]
        return sum(values) if values and None not in values else None

    inputs, cached = complete_sum("input"), complete_sum("cached")
    measured = inputs is not None and cached is not None
    return {"input": inputs, "cached": cached, "output": complete_sum("output"),
            "uncached": inputs - cached if measured else None,
            "cache_pct": round(100 * cached / inputs, 3) if measured and inputs else None}


def relay(events, start, stop):
    turns, calls, recoveries = [], Counter(), 0
    connections, tails = [], Counter()
    payloads = []
    projected = {}
    for event in events:
        kind, t = event["event"], event["time"]
        if kind == "upstream_http_headers":
            connections.append(event.get("new_connection"))
        if kind == "upstream_payload":
            payloads.append(event)
            if event.get("protocol") == "websocket":
                connections.append(event.get("new_connection"))
        if kind == "completed_stream_tail":
            tails[event.get("outcome", "unknown")] += 1
        if kind == "image_history_projection":
            projected[event["turn"]] = event.get("projected_body_sha256")
        if kind == "automatic_request_recovery":
            recoveries += 1
        if kind == "request":
            # Archived bodies redact private items. Only compare pre-redaction digests.
            sha = projected.get(event["turn"])
            agrees = (sha == event["body_sha256"]) if sha and event.get("body_sha256") else None
            turns.append({"turn": event["turn"], "start": t - start, "state": "pending",
                          "bytes": event.get("bytes"), "projection_matches_request": agrees,
                          "relay_key_present": event.get("prompt_cache_key_present")})
        if not turns or turns[-1]["state"] != "pending":
            continue
        row = turns[-1]
        if event.get("turn", row["turn"]) != row["turn"]:
            continue
        elapsed = t - start - row["start"]
        if kind == "upstream_payload":
            row["payload_bytes"] = row.get("payload_bytes", 0) + event["bytes"]
            row["protocol"] = event["protocol"]
            row["incremental"] = event["incremental"]
            if "send_s" in event:
                row["send_s"] = row.get("send_s", 0) + event["send_s"]
        if kind == "first_event":
            row["first_event_s"] = elapsed
        if kind in ("response", "relay_error", "provider_error"):
            row.update(state=kind, seconds=elapsed)
            if kind == "provider_error":
                row["http_status"] = event.get("status")
            elif kind == "response" and event.get("finish_reason") in ("failed", "incomplete"):
                row["state"] = "response_" + event["finish_reason"]
            elif kind == "response":
                row.update(usage(event.get("usage") or {}))
                row["tools"] = event.get("tool_calls") or []
                calls.update(row["tools"])
    success = [row for row in turns if row["state"] == "response"]
    failed = 0
    spans = []
    for i, row in enumerate(turns):
        next_request = turns[i + 1]["start"] if i + 1 < len(turns) else stop - start
        if row["state"] not in ("response", "pending"):
            failed += next_request - row["start"]
        elif row["state"] == "pending":
            row["in_flight_s"] = next_request - row["start"]
        else:
            row["gap_s"] = next_request - row["start"] - row["seconds"]
            spans.append((row["start"], row["start"] + row["seconds"]))
    summary = {"requests": len(turns), "successful": len(success), "tokens": totals(success),
               "successful_request_s": sum(r["seconds"] for r in success),
               "successful_first_event_s": sum(r.get("first_event_s", 0) for r in success),
               "failed_request_through_next_start_s": failed, "automatic_recoveries": recoveries,
               "tool_calls": sum(calls.values()), "by_tool": dict(calls),
               "relay_keys_present": sum(r["relay_key_present"] is True for r in turns),
               "relay_keys_reported": sum(r["relay_key_present"] is not None for r in turns),
               "last_completed_input": success[-1]["input"] if success else None}
    summary["connections"] = {"new": connections.count(True), "reused": connections.count(False),
                              "unknown": connections.count(None)}
    summary["stream_tails"] = dict(tails)
    # Application payloads before compression, excluding framing and headers.
    # An interrupted write may have transferred only a fragment.
    summary["transfer"] = {
        "logical_bytes": sum(r["bytes"] for r in turns) if turns and all(
            type(r["bytes"]) is int for r in turns) else None,
        "recorded_payload_bytes": sum(p["bytes"] for p in payloads) if payloads else None,
        "requests_with_payload": sum("payload_bytes" in r for r in turns),
        "incremental_frames": sum(p["incremental"] for p in payloads),
        "protocols": dict(Counter(p["protocol"] for p in payloads)),
    }
    return turns, summary, spans


def wire_audit(directory, rows):
    """Count only top-level keys, never disclosing their values or hashes.

    Append coverage uses adjacent successful requests with measured counters.
    Cached tokens are raw provider counts and may include newly appended items.
    """
    last = previous = None
    keys = {"in": set(), "out": set(), "reply": set()}
    counts, readable = Counter(), Counter()
    coverage = Counter()
    for row in rows:
        pair = {}
        for side in keys:
            suffix = ".json" if side == "reply" else ".json.gz"
            path = directory / f"{row['turn']:02}-{side}{suffix}"
            try:
                raw = path.read_bytes()
                body = json.loads(raw if side == "reply" else gzip.decompress(raw))
            except (FileNotFoundError, gzip.BadGzipFile, EOFError, zlib.error,
                    UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(body, dict):
                continue
            readable[side] += 1
            key = body.get("prompt_cache_key")
            pair[side] = key if isinstance(key, str) and key.strip() else None
            if pair[side]:
                keys[side].add(pair[side])
                counts[side] += 1
            if side == "out":
                current = body.get("input")
                if isinstance(current, list) and last is not None:
                    append = current[:len(last)] == last
                    counts["append_only" if append else "rewritten"] += 1
                    row["append_only"] = append
                    if (append and previous["state"] == row["state"] == "response"
                            and previous["turn"] + 1 == row["turn"]):
                        before, cached = previous.get("input"), row.get("cached")
                        if type(before) is int and before > 0 and type(cached) is int and cached >= 0:
                            coverage["eligible"] += 1
                            coverage["zero"] += cached == 0
                            coverage["previous_input"] += before
                            coverage["cached"] += cached
                        else:
                            coverage["unmeasured"] += 1
                last = current if isinstance(current, list) else None
        previous = row
        if "out" not in pair:
            last = None
        if pair.get("in") and pair.get("in") == pair.get("out"):
            counts["preserved"] += 1
        row["out_key_present"] = bool(pair["out"]) if "out" in pair else None
    return {"readable": dict(readable),
            "key_present": {side: counts[side] for side in keys},
            "distinct_nonempty_keys": {side: len(values) for side, values in keys.items()},
            "append_coverage": {"eligible": coverage["eligible"], "zero": coverage["zero"],
                                "unmeasured": coverage["unmeasured"],
                                "previous_input": coverage["previous_input"] if coverage["eligible"] else None,
                                "cached": coverage["cached"] if coverage["eligible"] else None},
            "projection_digest_checked": sum(r["projection_matches_request"] is not None for r in rows),
            "projection_digest_mismatch": sum(r["projection_matches_request"] is False for r in rows),
            **{k: counts[k] for k in ("preserved", "append_only", "rewritten")}}


def workers(events, start, stop, spans):
    tasks, requests, durations, responses = {}, {}, [], []
    for event in events:
        data = event["payload"]
        when = event.get("occurred_at", {}).get("value")
        if not when:
            continue
        t = datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() - start
        task, kind = event["task_id"], data["event_type"]
        if kind == "run_lifecycle":
            reason = data.get("reason") or ""
            if task == "observer_pool" and reason.startswith("mesh worker scope admitted: "):
                task = reason.split(": ", 1)[1]
            if task != "observer_pool":
                row = tasks.setdefault(task, {"start": t})
                if data["action"] == "stop":
                    row["end"] = t
        if kind == "adapter_request":
            requests[event["event_id"]] = t
        if kind == "model_response":
            responses.append(usage((data.get("usage") or {}).get("raw_usage") or {}))
            if data.get("request_event_id") in requests:
                durations.append(t - requests[data["request_event_id"]])
    # Merge concurrent task intervals before measuring coordinator overlap.
    intervals = []
    for row in sorted(tasks.values(), key=lambda x: x["start"]):
        a, b = row["start"], row.get("end", stop - start)
        if intervals and a <= intervals[-1][1]:
            intervals[-1][1] = max(intervals[-1][1], b)
        else:
            intervals.append([a, b])
    return {"task_intervals": list(tasks.values()), "requests": len(requests), "responses": len(responses),
            "tokens": totals(responses), "longest_model_s": max(durations, default=None),
            "active_union_s": sum(b - a for a, b in intervals),
            "overlap_successful_coordinator_s": sum(max(0, min(b, y) - max(a, x))
                                                   for a, b in intervals for x, y in spans)}


def verify_files(bim, hashes):
    passed = 0
    for relative, expected in hashes.items():
        file = (bim / relative).resolve()
        if file.is_relative_to(bim.resolve()) and file.is_file():
            with file.open("rb") as stream:
                passed += hashlib.file_digest(stream, "sha256").hexdigest() == expected
    return {"recorded": len(hashes), "matched": passed, "all_match": bool(hashes) and len(hashes) == passed}


def delivery(bim, terminal, verify):
    proof = terminal.get("proof") or {}
    name = proof.get("candidate") or read(bim / "delivery_selection.json").get("candidate")
    result = {"delivered": terminal.get("delivered"), "architectural_quality": proof.get("architectural_quality"),
              "distinct_floor_elevations": proof.get("distinct_floor_elevations"),
              "mesh_fidelity": (proof.get("mesh_review") or {}).get("fidelity")}
    if name and re.fullmatch(r"candidate_\d+", name):
        report = read(bim / name / "report.json")
        validation = report.get("source_validation") or {}
        result.update(candidate=name, counts=report.get("counts"), validation=validation.get("status"),
                      findings=len(validation.get("findings", [])), not_evaluated=validation.get("not_evaluated"),
                      unresolved_count=len(report.get("unresolved", [])))
    if verify:
        result["artifacts"] = verify_files(bim, proof.get("artifact_sha256") or {})
    return result


def draft_metrics(bim, journal_entries, start):
    """Elapsed intervals include model and tool work. Count deltas are not quality scores."""
    prior, previous = start, None
    records = []
    for entry in journal_entries:
        data = entry['data']
        name = data.get('candidate')
        if not isinstance(name, str) or not re.fullmatch(r"candidate_\d+", name):
            name = None
        folder = bim / name if name else None
        report = read(folder / 'report.json') if folder and folder.resolve().is_relative_to(bim.resolve()) else {}
        counts = {key: n for key, n in (report.get('counts') or {}).items()
                  if key in {'spaces', 'boundaries', 'connections', 'openings', 'unbuilt_openings', 'unsupported'}
                  and type(n) is int}
        viewable = bool(folder and report and (folder / 'source_model.json').is_file() and (folder / 'viewer.html').is_file())
        validation = report.get('source_validation') or {}
        row = {'draft_number': len(records) + 1, 'candidate': name, 'time_s': entry['time'] - start,
               'since_prior_draft_s': entry['time'] - prior, 'viewable': viewable,
               'saved': data.get('status'), 'geometry_check': validation.get('status'), 'counts': counts}
        if viewable and counts:
            if previous is not None:
                row['delta_from_prior_viewable'] = {k: v - previous[k] for k, v in counts.items() if k in previous}
            previous = counts
        prior = entry['time']
        records.append(row)
    return records


def stage_costs(rows, drafts):
    """Read-only response accounting. Group by call batch, never attribute mixed tool time twice."""
    successful = [row for row in rows if row["state"] == "response"]
    seen = [d for d in drafts if d["viewable"]]
    first = seen[0] if seen else None
    first_open = next((d for d in seen if d["counts"].get("openings", 0) > 0), None)

    def account(batch):
        return {"responses": len(batch), "request_s": sum(r["seconds"] for r in batch),
                "output": totals(batch)["output"]}

    groups = {}
    for row in successful:
        names = set(row["tools"])
        if "read_worker" in names:
            key = "observer_read"
        elif names & {"build_parametric_bim", "patch_parametric_bim", "build_bim",
                      "revise_bim", "build_plan_bim", "revise_plan_bim", "assemble_plan_bim"}:
            key = "modelling"
        elif names & {"record_sim_inspection", "finish_bim"}:
            key = "inspection_or_finish"
        else:
            key = "other"
        groups.setdefault(key, []).append(row)
    return {
        "first_viewable_counts": first["counts"] if first else None,
        "first_viewable_with_openings_s": first_open["time_s"] if first_open else None,
        "after_first_viewable": account([row for row in successful if row["start"] >= first["time_s"]])
            if first else None,
        "by_response_batch": {key: account(batch) for key, batch in groups.items()},
        "after_observer_read_gap_s": sum(r["gap_s"] for r in groups.get("observer_read", [])),
        "note": "Gaps include other tool work and scheduling. An opening is not evidence of completeness.",
    }


def analyze(directory, *, wire=False, turns=False, verify=False):
    workbench = (directory / "production").is_dir() or (directory / "input.json").is_file()
    prod = directory / "production" if workbench else directory
    root, ctrl = prod.parent, prod / "control"
    bim = prod / "private/dsh/work/bim"
    status = read(root / "status.json").get("status")
    terminal = read(ctrl / "terminal.json")
    frozen = root / "input.json"
    start = frozen.stat().st_mtime if frozen.exists() else read(prod / "private/start.json").get("epoch")
    if not start:
        start = read(ctrl / "launch-001.json").get("started")
    if not start:
        raise ValueError("No workbench or DeepSeek Harness launch timestamp found")
    end = (root / "status.json").stat().st_mtime if status and status != "running" else terminal.get("ended")
    stop = end or time.time()
    events = journal(ctrl / "relay.jsonl")
    rows, coordinator, spans = relay(events, start, stop)
    worker = workers(journal(prod / "private/workers/events.jsonl"), start, stop, spans)
    activity, drafts, finished, saves = Counter(), {}, None, []
    for entry in journal(bim / "tools.jsonl"):
        action = entry["action"]
        activity[action] += 1
        if action == "parametric_draft_saved":
            saves.append(entry)
            name = entry["data"].get("candidate")
            if name and re.fullmatch(r"candidate_\d+", name):
                drafts[name] = entry["time"] - start
        elif action == "finish_bim":
            finished = entry["time"] - start
    # A saved draft can represent a rejected attempt. Only count a candidate
    # with both persisted geometry and the viewer. Never treat this as a quality score.
    viewable = {key: t for key, t in drafts.items()
                if (bim / key / "source_model.json").is_file() and (bim / key / "viewer.html").is_file()}
    result = {"status": status or terminal.get("status") or "in_progress_or_incomplete",
              "viewable_candidates_s": viewable, "first_viewable_s": min(viewable.values(), default=None),
              "started_utc": datetime.fromtimestamp(start, timezone.utc).isoformat(),
              "elapsed_s": stop - start, "coordinator": coordinator, "workers": worker,
              "domain_events": dict(activity), "draft_saved_s": drafts, "finish_bim_s": finished,
              "delivery": delivery(bim, terminal, verify)}
    if wire:
        result["wire"] = wire_audit(ctrl / "wire/dsh", rows)
    if turns:
        result["turns"] = rows
        result["drafts"] = draft_metrics(bim, saves, start)
        result["stage_costs"] = stage_costs(rows, result["drafts"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--wire", action="store_true", help="Read archived Responses bodies for prefix/key audit")
    parser.add_argument("--turns", action="store_true", help="Include per-request rows")
    parser.add_argument("--verify", action="store_true", help="Recompute hashes from the terminal delivery proof")
    args = parser.parse_args()
    print(json.dumps(analyze(args.run, wire=args.wire, turns=args.turns, verify=args.verify), indent=2))


if __name__ == "__main__":
    main()
