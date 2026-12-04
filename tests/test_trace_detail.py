"""The list stays compact, while the selected event can recover complete receipts."""
import gzip
import hashlib
import json

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from src.workbench.storage import InputError
from src.workbench.trace import trace_page
from src.workbench.trace_detail import _asset, event_detail, trace_routes


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "runs/run-20261204-080000-abcdef00"
    (folder / "production/private/dsh/session").mkdir(parents=True)
    (folder / "production/control/wire/dsh").mkdir(parents=True)
    (folder / "inputs/declarations").mkdir(parents=True)
    frozen = folder / "inputs/declarations/original.json"
    frozen.write_bytes(b'{"name":"Test"}')
    (folder / "input.json").write_text(json.dumps({
        "locale": "en", "domainVersion": "domain-v209",
        "blocks": [{"assets": [{"name": frozen.name, "file": frozen.name, "kind": "declaration",
                                 "path": "inputs/declarations/original.json",
                                 "sha256": hashlib.sha256(frozen.read_bytes()).hexdigest()}]}]}))
    (folder / "status.json").write_text(json.dumps({"id": folder.name, "status": "completed"}))
    return folder


def test_trace_pairs_tool_receipt_and_image_by_call_id_and_excludes_private_data(run):
    log = run / "production/private/dsh/session/events.jsonl"
    long = "x" * 5000 + "-tail"
    entries = [{"type": "thinking", "text": "PRIVATE"},
               {"type": "tool_call", "callId": "f1|fc_1", "tool": "view_image",
                "input": {"unlisted": long, "api_key": "PRIVATE"}},
               {"type": "tool_result", "callId": "f1|fc_1", "status": "completed", "truncated": True,
                "result": '{"message":"short"}'},
               {"type": "text", "text": long}]
    log.write_bytes(b"".join(json.dumps(x).encode() + b"\n" for x in entries))
    data = {"input": [{"type": "function_call_output", "call_id": "another", "output": "UNRELATED"},
                      {"type": "function_call_output", "call_id": "f1", "output": [
                          {"text": long}, {"image_url": "data:image/png;base64,iVBORw0KGgo="}]}]}
    wire = run / "production/control/wire/dsh"
    (wire / "02-out.json.gz").write_bytes(gzip.compress(json.dumps(data).encode()))
    (wire / "01-assembled-reply.json").write_text(json.dumps(
        {"output": [{"type": "reasoning", "text": "PRIVATE"}, {"type": "message", "text": long}]}))
    first, second, message = trace_page(run)["events"]
    assert first["id"] == second["id"]
    detail = event_detail(run, first["ref"] + "," + second["ref"], "1", "event")
    assert detail["data"]["presented"][0]["text"] == long
    assert detail["data"]["records"][0]["input"]["unlisted"] == long
    assert detail["images"] == ["data:image/png;base64,iVBORw0KGgo="]
    assert all(x not in json.dumps(detail) for x in ["UNRELATED", "PRIVATE"])
    raw = event_detail(run, message["ref"], "0", "event")
    assert raw["data"]["records"][0]["text"] == long
    model = event_detail(run, "", "1", "model")
    assert "PRIVATE" not in json.dumps(model) and long in json.dumps(model)
    for bad in ("1.0", "1.1", "../other", "1.-1"):
        with pytest.raises(InputError):
            event_detail(run, bad, "0", "event")


def test_trace_material_is_run_scoped_and_requires_frozen_hash(run):
    class Scope:
        def root(self):
            return run.parent.parent

    app = Starlette(routes=trace_routes(lambda req: Scope()))
    with TestClient(app) as client:
        params = {"id": run.name}
        setup = client.get("/api/run/trace/setup", params=params)
        assert setup.json()["input"]["domainVersion"] == "domain-v209"
        file = client.get("/api/run/trace/material", params={**params, "asset": "0.0"})
        assert file.json()["name"] == "Test" and "no-store" in file.headers["cache-control"]
    for invalid in ["-1.0", "0.5", "inputs/declarations/original.json", "../case.json"]:
        with pytest.raises(InputError):
            _asset(run, invalid)
    (run / "inputs/declarations/original.json").write_bytes(b"{}")
    with pytest.raises(InputError) as changed:
        _asset(run, "0.0")
    assert changed.value.status == 409
