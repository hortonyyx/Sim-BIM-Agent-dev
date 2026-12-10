"""Load full, sanitized receipts for a selected event. No client-supplied paths."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from src.harness_contracts import HashedBlobRef
from src.run_trace.native import Attachments
from src.run_trace.privacy import public_value
from .runs import run_dir
from .storage import InputError, checked_name, inside, read_json
from .trace import _journals, _project_harness, _project_retry, _project_worker

_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'"}
_REF = re.compile(r"(worker|retry|[1-9]\d{0,5})\.(\d{1,18})")
_DATA = re.compile(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", re.I)
_PRIVATE = {"reasoning", "thinking", "analysis", "reasoning_text", "redacted_thinking"}
_GROUPS = {"image": ("images", ".png", "image/png"), "mesh": ("mesh", ".glb", "model/gltf-binary"),
           "declaration": ("declarations", ".json", "application/json")}


def _missing():
    return InputError("这条记录暂不可用。", "This record is unavailable.", 404)


def _inputs(directory):
    path = inside(directory, "input.json")
    if not path.is_file() or not inside(directory, "status.json").is_file():
        raise _missing()
    return read_json(path)


def _asset(directory, selector):
    inputs = _inputs(directory)
    if not re.fullmatch(r"\d{1,5}\.\d{1,5}", selector):
        raise _missing()
    group, item = map(int, selector.split("."))
    try:
        asset = inputs["blocks"][group]["assets"][item]
        folder, suffix, mime = _GROUPS[asset["kind"]]
        filename = checked_name(asset["file"])
        relative = f"inputs/{folder}/{filename}"
        if asset["path"] != relative or Path(filename).suffix.lower() != suffix:
            raise _missing()
        path = inside(directory, relative)
        if path != directory / relative or not path.is_file():
            raise _missing()
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != asset.get("sha256"):
                raise InputError("冻结素材已经改变。", "Frozen material has changed.", 409)
        return path, mime, checked_name(asset["name"])
    except (IndexError, KeyError, TypeError, OSError):
        raise _missing() from None


def _optional(directory, name):
    file = inside(directory, name)
    if file.is_file():
        try:
            return read_json(file)
        except (ValueError, OSError):
            pass
    return {}


def run_setup(directory):
    inputs = _inputs(directory)
    case = (_optional(directory, "case.json").get("cases") or [{}])[0]
    frozen = _optional(directory, "production/shared/freeze.json")
    config = {k: case[k] for k in (
        "mode", "runtime", "provider", "model", "reasoning_effort", "output_tokens", "context_tokens",
        "image_history_batches", "max_candidates", "limits", "workers", "worker", "locale",
        "thickness_candidates_mm", "scope", "revision", "materials", "connection_revisions"
    ) if k in case}
    config["versions"] = {k: (frozen.get(k) or {}).get("version_id") for k in ("domain", "runtime")}
    config["versions"]["source_commit"] = frozen.get("source_commit")
    return public_value({"input": inputs, "config": config,
                         "messages": _optional(directory, "production/shared/initial-messages.json"),
                         "limits": _optional(directory, "production/shared/limits.json"),
                         "terminal": _optional(directory, "production/control/terminal.json")})


def _worker_image(attachments, data, images):
    if not data:
        return
    try:
        ref = HashedBlobRef.model_validate(data)
        data = attachments.read(ref)
    except (ValueError, OSError, KeyError):
        return
    kind = "png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "jpeg" if data.startswith(b"\xff\xd8\xff") else None
    if kind:
        images.setdefault(f"data:image/{kind};base64," + base64.b64encode(data).decode(), None)


def _receipt(directory, journals, ref, images):
    match = _REF.fullmatch(ref)
    if not match or not (file := journals.get(match[1])) or not file.is_file():
        raise _missing()
    offset = int(match[2])
    with file.open("rb") as stream:
        if offset:
            stream.seek(offset - 1)
            if stream.read(1) != b"\n":
                raise _missing()
        line = stream.readline()
        if not line.endswith(b"\n"):
            raise _missing()
        row = json.loads(line)
    if not isinstance(row, dict):
        raise _missing()
    if match[1] == "worker":
        if not list(_project_worker(row)):
            raise _missing()
        attachments = Attachments(inside(directory, "production/private/workers"))
        row = row["payload"].copy()
        for key in ("final_request_body", "raw_response", "raw_result", "shown_result"):
            capture = row.get(key)
            if not isinstance(capture, dict):
                continue
            row[key] = attachments.capture(capture)
            for item in capture.get("images") or ():
                _worker_image(attachments, item.get("image"), images)
        for item in row.get("images") or ():
            _worker_image(attachments, item.get("original"), images)
    elif match[1] == "retry":
        if not _project_retry(row, offset):
            raise _missing()
        row = {k: v for k, v in row.items() if k not in ("upstream", "headers", "request_ids")}
    elif not _project_harness(row, int(match[1]), offset, [0, 0, 0, 0]):
        raise _missing()
    elif row.get("type") == "session":
        row = {"type": "session"}
    return row


def _wire(directory, turn, *types):
    for suffix in types:
        file = inside(directory, f"production/control/wire/dsh/{turn:02d}-{suffix}")
        if file.is_file():
            try:
                with (gzip.open(file, "rb") if file.suffix == ".gz" else file.open("rb")) as stream:
                    data = json.load(stream)
                if isinstance(data, dict):
                    return data
            except (ValueError, OSError, EOFError):
                continue  # Recorder may be in the middle of a write.
    return None


def _tool_result(directory, turn, call):
    # Harness shortens tool results. Prefer the exact presentation to the model
    # from the next request, joined by the originating tool's call ID.
    call = call.partition("|")[0]  # Harness appends the Responses item ID.
    body = _wire(directory, turn + 1, "out.json.gz", "full.json.gz", "in.json.gz") or {}
    for m in reversed(body.get("input") or body.get("messages") or []):
        if not isinstance(m, dict):
            continue
        if m.get("type") == "function_call_output" and m.get("call_id") == call:
            return m.get("output")
        if m.get("role") == "tool" and m.get("tool_call_id") == call:
            return m.get("content")
    return None


def _extract_images(item, images):
    if isinstance(item, dict):
        if isinstance(item.get("type"), str) and item["type"] in _PRIVATE:
            return {"type": "private_reasoning_omitted"}
        return {k: _extract_images(v, images) for k, v in item.items() if k not in _PRIVATE or (
            k == "reasoning" and isinstance(v, dict) and set(v) <= {"effort", "summary"})}
    if isinstance(item, list):
        return [_extract_images(v, images) for v in item]
    if isinstance(item, str) and item.startswith("data:image/") and _DATA.fullmatch(item):
        images.setdefault(item, None)
        return f"[image {list(images).index(item) + 1}]"
    return item


def event_detail(directory, refs, turn, part):
    _inputs(directory)
    if not re.fullmatch(r"\d{1,6}", turn) or part not in ("event", "input", "model"):
        raise _missing()
    turn = int(turn)
    keys = refs.split(",") if refs else []
    if len(keys) > 128 or (not keys and not turn):
        raise _missing()
    journals = dict(_journals(directory))
    images = {}
    records = [_receipt(directory, journals, key, images) for key in dict.fromkeys(keys)]
    result = {"records": records}
    if any(r.get("phase") == "turn_start" for r in records):
        result["messages"] = _optional(directory, "production/shared/initial-messages.json")
    if turn and part == "input":
        result["request"] = _wire(directory, turn, "out.json.gz", "in.json.gz")
    elif turn and part == "model":
        result["response"] = _wire(directory, turn, "assembled-reply.json", "reply.json")
    elif turn:
        call = next((row["callId"] for row in records if row.get("type") in ("tool_call", "tool_result")
                     and row.get("callId")), None)
        if call:
            result["presented"] = _tool_result(directory, turn, call)
            if result["presented"] is None:
                proof = _optional(directory, "production/control/dsh-relay-finish.json")
                if call.partition("|")[0] == proof.get("call_id"):
                    result["delivery"] = proof
    return {"data": public_value(_extract_images(result, images)), "images": list(images)}


def trace_routes(context):
    def current(request):
        return run_dir(context(request).root(), request.query_params.get("id"))

    return record_routes("/api/run/trace", current)


def record_routes(prefix, current):
    """Share the same sanitized, read-only inspector with registered runs."""
    async def setup(request):
        return JSONResponse(await run_in_threadpool(lambda: run_setup(current(request))), headers=_HEADERS)

    async def detail(request):
        query = request.query_params
        data = await run_in_threadpool(lambda: event_detail(current(request), query.get("refs", ""),
                                                           query.get("turn", "0"), query.get("part", "event")))
        return JSONResponse(data, headers=_HEADERS)

    async def material(request):
        path, mime, name = await run_in_threadpool(lambda: _asset(current(request), request.query_params.get("asset", "")))
        return FileResponse(path, media_type=mime, headers=_HEADERS,
                            filename=name if request.query_params.get("download") == "1" else None)

    return [Route(prefix + "/setup", setup), Route(prefix + "/detail", detail),
            Route(prefix + "/material", material)]
