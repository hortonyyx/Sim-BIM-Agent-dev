"""A DSH client uses the same evidence-bound observers for drawings and mixed input."""

import asyncio
import json
import math
import os
from pathlib import Path
import sys
import time

import pytest

from src.agent import observer_mcp, runtime_entry
from src.agent.runtime_mesh_workers import observer_tool_specs
from src.agent_runtime.mcp_tools import McpToolClient
from src.agent_runtime.store import EventStore
from tests.test_mesh_input_admission import _case
from tests.test_mesh_worker_entry import _response


def test_worker_http_client_accepts_dsh_ipv6_proxy_bypass(monkeypatch):
    import httpx
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1,[::1],.example.org")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8123")
    observer_mcp.prepare_worker_network(os.environ)
    assert os.environ["NO_PROXY"] == "127.0.0.1,localhost,::1,.example.org"
    assert "HTTP_PROXY" not in os.environ
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:8123"
    with httpx.Client():
        pass


def test_image_box_must_fit_a_crop_the_observer_actually_saw(tmp_path):
    from scripts.tool_scripts.run_bim_agent import Toolkit
    from src.agent.runtime_mesh_evidence import prepare_mesh_worker_packet, hydrate_mesh_worker_answer
    from tests.test_mesh_worker_evidence import _answer, _record, _store

    inputs = Path(_case(tmp_path)["input_root"])
    parent, _, _ = runtime_entry.prepare_inputs(tmp_path / "parent", images=inputs / "sketches",
        mesh=None, building_input=None, scope="Inspect a crop", image_kind="drawings", max_candidates=1,
        orchestrator=True)
    child = tmp_path / "child"
    packet = prepare_mesh_worker_packet(parent, child, task_id="worker-a", question="Locate a mark.", multimodal=True)
    args = {"name": "1f.png", "box": [2, 2, 8, 7]}
    image, metadata = Toolkit(child, readonly=True).view(**args)
    raw = {"content": [image.to_image_content().model_dump(mode="json"), {"type": "text", "text": metadata}]}
    with _store(child) as store:
        _record(store, packet, child, "view_image", args, raw)
        good = _answer(kind="image", identity="1f.png", box_pixels=[3, 3, 7, 7])
        assert hydrate_mesh_worker_answer(good, packet, store, child)["directly_seen"][0]["box_pixels"] == [3, 3, 7, 7]
        outside = _answer(kind="image", identity="1f.png", box_pixels=[0, 0, 1, 1])
        with pytest.raises(ValueError, match="inside a supplied image view"):
            hydrate_mesh_worker_answer(outside, packet, store, child)


@pytest.mark.parametrize("with_mesh", [False, True])
def test_external_observer_evidence_accounting_and_restart(tmp_path, with_mesh):
    case = _case(tmp_path)
    inputs = Path(case["input_root"])
    run, _, _ = runtime_entry.prepare_inputs(tmp_path / "parent", images=inputs / "sketches",
        mesh=inputs / "building.glb" if with_mesh else None, building_input=inputs / "declaration.json",
        image_kind="drawings", scope="Read 1f.png as a schematic drawing.", max_candidates=2,
        started_epoch=time.time(), seconds=300, orchestrator=True)
    answer = {"directly_seen": [{"observation_id": "region", "statement": "This region appears blank.",
        "evidence_kind": "image", "evidence_id": "1f.png", "box_pixels": [1, 1, 6, 6]}],
        "drawing_readings": [{"image": "1f.png", "based_on_observation_ids": ["region"],
            "coordinate_frame": "original image pixels", "data": {"labels": [], "origin_x": -0.0}}]}
    fixture = tmp_path / "observers.json"
    fixture.write_text(json.dumps({"observer": [_response("view", "view_image", {"name": "1f.png"}),
                                               _response("answer", answer=json.dumps(answer))]}))
    store = tmp_path / "pool"
    argv = ["--run", str(run), "--store", str(store), "--provider", "scripted", "--model", "scripted-model",
            "--script", str(fixture), "--max-concurrent", "2", "--model-calls", "4", "--tool-calls", "3"]
    args = observer_mcp.parser().parse_args(argv)
    task = {"tasks": [{"task_id": "observer", "question": "Check the marked region.",
                       "budget": {"model_calls": 3, "tool_calls": 1}}]}

    async def query():
        async with McpToolClient(command=sys.executable, args=["-m", "src.agent.observer_mcp", *argv],
                                 cwd=runtime_entry.ROOT, run_directory=run) as client:
            assert await client.list_tools() == observer_tool_specs(dsh=True)
            result = await client.call_tool("delegate_workers", task)
            assert not result["isError"], result
            worker = result["structuredContent"]["results"][0]
            assert worker["status"] == "completed", worker
            assert worker["result"]["drawing_readings"] == answer["drawing_readings"]
            assert math.copysign(1, worker["result"]["drawing_readings"][0]["data"]["origin_x"]) == 1
            assert worker["result_reference"]["read"]["tool"] == "read_worker"
            view = await client.call_tool("read_worker", {"task_id": "observer", "view_ids": ["1f.png"]})
            assert any(block["type"] == "image" for block in view["content"])

    asyncio.run(query())
    before = (store / "events.jsonl").read_bytes()
    asyncio.run(query())
    assert (store / "events.jsonl").read_bytes() == before
    events = EventStore.read_events(store / "events.jsonl")
    assert sum(event.payload.event_type == "adapter_request" for event in events) == 2
    packet_path, = store.glob("tasks/*/bim/mesh_worker_packet.json")
    packet = json.loads(packet_path.read_bytes())
    assert packet["building_scope"] == "Read 1f.png as a schematic drawing."
    assert packet["user_declaration"]["use"] == "user suspects hotel"
    assert bool(packet["mesh_sha256"]) == with_mesh
    args.model = "changed-scripted-alias"
    with pytest.raises(ValueError, match="changed on resume"), observer_mcp.open_observers(args):
        pass


def test_selected_worker_models_are_dispatched_and_reused_across_restart(tmp_path):
    inputs = Path(_case(tmp_path)["input_root"])
    run, _, _ = runtime_entry.prepare_inputs(tmp_path / "parent", images=inputs / "sketches",
        mesh=None, building_input=None, image_kind="drawings", scope="Read the drawings.",
        max_candidates=2, started_epoch=time.time(), seconds=180, orchestrator=True, locale="en")
    answer = {"uncertain": [{"uncertainty_id": "scale", "statement": "Scale is unverified.",
                              "related_observation_ids": []}]}
    tasks = [{"task_id": name, "question": "Check the scale.", "budget": {"model_calls": 1, "tool_calls": 0}}
             for name in ("first", "second", "selected")]
    tasks[-1]["worker"] = "offline-scripted/second-model"
    fixture = tmp_path / "replies.json"
    fixture.write_text(json.dumps({t["task_id"]: [_response("answer", answer=json.dumps(answer))] for t in tasks}))
    routes = [{"provider": "scripted", "model": name} for name in ("first-model", "second-model")]
    store = tmp_path / "pool"
    args = observer_mcp.parser().parse_args(["--run", str(run), "--store", str(store),
        "--provider", "scripted", "--model", "first-model", "--routes", json.dumps(routes),
        "--script", str(fixture), "--max-concurrent", "2", "--model-calls", "5", "--tool-calls", "2"])

    def execute():
        with observer_mcp.open_observers(args) as workers:
            response = asyncio.run(workers.call_tool("delegate_workers", {"tasks": tasks}))
            results = response["structuredContent"]["results"]
            assert all(r["status"] == "completed" for r in results), results
            assert [r["worker"] for r in results] == ["offline-scripted/first-model",
                                                       "offline-scripted/second-model",
                                                       "offline-scripted/second-model"]
            assert [t["worker"] for t in workers.state()["tasks"]] == [r["worker"] for r in results]
    execute()
    events = (store / "events.jsonl").read_bytes()
    execute()
    assert (store / "events.jsonl").read_bytes() == events
    records = [json.loads(p.read_bytes()) for p in store.glob("tasks/*/mesh_worker.json")]
    assert len(records) == 3 and all(r["packet"]["locale"] == "en" for r in records)
    requests = {e.task_id: e.payload.versions.remote_model.remote_alias for e in EventStore.read_events(store / "events.jsonl")
                if e.payload.event_type == "adapter_request"}
    assert requests == {"first": "first-model", "second": "second-model", "selected": "second-model"}


def test_scheduling_notice_only_for_opted_in_coordinator_and_current_run(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from scripts.tool_scripts.bim_agent_feedback import _observer_notice

    run = tmp_path / "private/dsh/work/bim"
    path = tmp_path / "private/workers/worker_state.json"
    path.parent.mkdir(parents=True)
    toolkit = SimpleNamespace(run=run, readonly=False, manifest={"orchestrator": True, "started_epoch": 10})
    seen = {}
    record = {"started_epoch": 10, "tasks": [{"task_id": "roof", "status": "completed",
                                            "question": "private", "result": "private"}]}
    path.write_text(json.dumps(record))
    monkeypatch.setenv("SIM_BIM_RUN", str(run))
    monkeypatch.delenv("SIM_BIM_BACKGROUND_OBSERVERS", raising=False)
    assert _observer_notice(toolkit, seen) is None
    monkeypatch.setenv("SIM_BIM_BACKGROUND_OBSERVERS", "1")
    toolkit.readonly = True
    assert _observer_notice(toolkit, seen) is None
    toolkit.readonly = False
    toolkit.manifest["started_epoch"] = 9
    assert _observer_notice(toolkit, seen) is None
    toolkit.manifest["started_epoch"] = 10
    path.write_text("{")
    assert _observer_notice(toolkit, seen) is None
    path.write_text(json.dumps({**record, "tasks": [{"task_id": "bad id", "status": "completed"}]}))
    assert _observer_notice(toolkit, seen) is None
    path.write_text(json.dumps(record))
    notice = _observer_notice(toolkit, seen)
    assert "roof=ready" in notice and "private" not in notice
    assert _observer_notice(toolkit, seen) is None
    record["tasks"] = [{"task_id": f"task_{i}", "status": "completed"} for i in range(10)]
    record["tasks"][8]["status"] = "in_flight"
    path.write_text(json.dumps(record))
    first = _observer_notice(toolkit, seen)
    assert "more in worker_state" in first
    assert {key for key in seen if key.startswith("task_")} == {f"task_{i}" for i in range(8)}
    assert all(f"task_{i}=ready" in first for i in range(8))
    assert "task_8=" not in first and "task_9=" not in first

    # A deferred task can finish before the next BIM reply. Only show its current state.
    record["tasks"][8]["status"] = "completed"
    path.write_text(json.dumps(record))
    second = _observer_notice(toolkit, seen)
    assert "task_8=ready" in second and "task_9=ready" in second
    assert "task_8=pending" not in second
    assert "more in worker_state" not in second
    assert all(f"task_{i}=" not in second for i in range(8))
    assert _observer_notice(toolkit, seen) is None


def test_background_observer_allows_independent_bim_work_and_joins_on_read(tmp_path):
    from src.agent.runtime_tools import frozen_bim_client
    from src.dsh_runtime.observer_closeout import observer_closeout

    inputs = Path(_case(tmp_path)["input_root"])
    run, _, _ = runtime_entry.prepare_inputs(tmp_path / "private/dsh/work", images=inputs / "sketches",
        mesh=None, building_input=None, image_kind="drawings", scope="Read the drawings.",
        max_candidates=2, started_epoch=time.time(), seconds=120, orchestrator=True)
    answer = {"uncertain": [{"uncertainty_id": "scale", "statement": "Scale is unverified.",
                              "related_observation_ids": []}]}
    fixture = tmp_path / "replies.json"
    fixture.write_text(json.dumps({"scale": [_response("answer", answer=json.dumps(answer))]}))
    store = tmp_path / "private/workers"
    argv = ["--run", str(run), "--store", str(store), "--provider", "scripted", "--model", "scripted-model",
            "--script", str(fixture), "--max-concurrent", "1", "--model-calls", "1", "--tool-calls", "1",
            "--background"]
    # The real MCP transport and observer runtime run in a separate process.
    # Keep its offline model response outstanding until the parent finishes a BIM tool.
    script = """
import asyncio, os
from pathlib import Path
from src.agent import observer_mcp as m
original = m.ScriptedAdapter.send
async def delayed(self, request, *, timeout):
    async with asyncio.timeout(45):
        while not Path(os.environ['OBSERVER_TEST_RELEASE']).exists():
            await asyncio.sleep(0.05)
    return await original(self, request, timeout=timeout)
m.ScriptedAdapter.send = delayed
asyncio.run(m.serve(m.parser().parse_args()))
"""
    gate = tmp_path / "release"
    task = {"task_id": "scale", "question": "Can the scale be established from available evidence?",
            "budget": {"model_calls": 1, "tool_calls": 0}}
    async def query():
        async with McpToolClient(command=sys.executable, args=["-c", script, *argv], cwd=runtime_entry.ROOT,
                                 run_directory=run, env={"OBSERVER_TEST_RELEASE": str(gate)}) as obs:
            specs = await obs.list_tools()
            assert specs == observer_tool_specs(dsh=True, background=True)
            assert specs[0]["inputSchema"]["properties"]["wait"]["default"] is False
            dispatch = {"wait": False, "tasks": [task]}
            try:
                # A desktop coordinator omitting wait must get control while its reader is still blocked.
                submitted = await obs.call_tool("delegate_workers", {"tasks": [task]})
                row = submitted["structuredContent"]["results"][0]
                assert row["status"] == "in_flight"
                read = row["result_reference"]["read"]
                assert read == {"tool": "read_worker", "arguments": {"task_id": "scale"}}
                again = await obs.call_tool("delegate_workers", dispatch)
                assert again["structuredContent"]["results"][0]["status"] == "in_flight"
                conflict = await obs.call_tool("delegate_workers", {**dispatch, "tasks": [{**task, "question": "changed"}]})
                assert conflict["structuredContent"]["results"][0]["status"] == "rejected"
                wait_at_finish = asyncio.create_task(asyncio.to_thread(observer_closeout, tmp_path, time.time()+45))
                parent = frozen_bim_client(run)
                parent.env.update(SIM_BIM_RUN=str(run), SIM_BIM_BACKGROUND_OBSERVERS="1")
                async with parent:
                    result = await parent.call_tool("inputs", {})
                    assert not result.get("isError")
                    assert "scale=pending" in result["content"][-1]["text"]
                    again = await parent.call_tool("inputs", {})
                    assert "scale=pending" not in str(again)
                    pending = await obs.call_tool(read["tool"], read["arguments"])
                    assert pending["structuredContent"]["status"] == "in_flight"
                    assert pending["structuredContent"]["waited_seconds"] == 0
                    bad = await obs.call_tool("read_worker", {"task_id": "scale", "wait_seconds": 1})
                    assert bad["isError"]
                    join = {"task_id": "scale", "wait": True, "wait_seconds": 1}
                    timeout = (await obs.call_tool("read_worker", join))["structuredContent"]
                    assert timeout["status"] == "in_flight" and timeout["result"] is None
                    assert .9 <= timeout["waited_seconds"] < 5
                    assert timeout["progress"]["elapsed_seconds"] >= 1
                    state = (await obs.call_tool("worker_state", {}))["structuredContent"]
                    assert state["background_in_flight"] == ["scale"] and not wait_at_finish.done()
                    gate.touch()
                    result = await obs.call_tool("read_worker", {**join, "wait_seconds": 20})
                    assert result["structuredContent"]["result"]["uncertain"] == answer["uncertain"]
                    ready = await parent.call_tool("inputs", {})
                    assert "scale=ready" in ready["content"][-1]["text"]
                    assert answer["uncertain"][0]["statement"] not in str(ready)
            finally:
                gate.touch()
            assert (await wait_at_finish)["tasks"] == {"scale": "completed"}
        async with McpToolClient(command=sys.executable, args=["-m", "src.agent.observer_mcp", *argv],
                                 cwd=runtime_entry.ROOT, run_directory=run) as restarted:
            reused = await restarted.call_tool("delegate_workers", dispatch)
            assert reused["structuredContent"]["results"][0]["status"] == "completed"
    asyncio.run(query())
    assert sum(e.payload.event_type == "adapter_request" for e in EventStore.read_events(store / "events.jsonl")) == 1


def test_admitted_background_task_reports_interruption_without_silent_resubmission(tmp_path):
    import subprocess
    from src.dsh_runtime.observer_closeout import observer_closeout

    inputs = Path(_case(tmp_path)["input_root"])
    run, _, _ = runtime_entry.prepare_inputs(tmp_path / "parent", images=inputs / "sketches",
        mesh=None, building_input=None, image_kind="drawings", scope="Inspect original evidence.",
        max_candidates=2, started_epoch=time.time(), seconds=120, orchestrator=True)
    store = tmp_path / "private/workers"
    fixture = tmp_path / "replies.json"
    fixture.write_text(json.dumps({"scope": [_response("answer", answer=json.dumps({
        "uncertain": [{"uncertainty_id": "u", "statement": "Dimensions are unknown."}]}))]}))
    task = {"tasks": [{"task_id": "scope", "question": "Inspect dimensions.",
                       "budget": {"model_calls": 1, "tool_calls": 0}}], "wait": False}
    argv = ["--run", str(run), "--store", str(store), "--provider", "scripted", "--model", "scripted-model",
            "--script", str(fixture), "--max-concurrent", "1", "--model-calls", "1", "--tool-calls", "1",
            "--background"]
    # Exit after the durable admission and acknowledgment but before the first provider send.
    crash = """
import asyncio, json, os, sys
from src.agent import observer_mcp as m
from src.agent.background_observers import BackgroundObservers
async def crash():
    args = m.parser().parse_args(sys.argv[2:])
    with m.open_observers(args) as workers:
        pending = await BackgroundObservers(workers).call_tool('delegate_workers', json.loads(sys.argv[1]))
        assert pending['structuredContent']['results'][0]['status'] == 'in_flight'
        os._exit(17)
asyncio.run(crash())
"""
    assert subprocess.run([sys.executable, "-c", crash, json.dumps(task), *argv],
                          cwd=runtime_entry.ROOT, timeout=35).returncode == 17
    assert observer_closeout(tmp_path, None) == {"status": "interrupted", "in_flight": ["scope"]}
    async def resume():
        async with McpToolClient(command=sys.executable, args=["-m", "src.agent.observer_mcp", *argv],
                                 cwd=runtime_entry.ROOT, run_directory=run) as client:
            existing = (await client.call_tool("read_worker", {"task_id": "scope"}))["structuredContent"]
            assert existing["status"] == "incomplete" and existing["result"] is None
            assert not any(e.payload.event_type == "adapter_request" for e in EventStore.read_events(store/"events.jsonl"))
            resumed = await client.call_tool("delegate_workers", {**task, "wait": True})
            assert resumed["structuredContent"]["results"][0]["status"] == "completed"
    asyncio.run(resume())

    # A worker setup exception has no validated answer. Expose its class and
    # stable ID, while preserving the normal explicit retry/recovery contract.
    from src.agent.background_observers import BackgroundObservers
    async def setup_failure():
        args = observer_mcp.parser().parse_args(argv)
        with observer_mcp.open_observers(args) as workers:
            async def fail(*_):
                raise RuntimeError("offline setup failure")
            workers._execute_child = fail
            background = BackgroundObservers(workers)
            damaged = {**task["tasks"][0], "task_id": "setup"}
            await background.call_tool("delegate_workers", {"tasks": [damaged], "wait": False})
            result = await background.call_tool("read_worker", {"task_id": "setup", "wait": True})
            value = result["structuredContent"]
            assert value["status"] == "incomplete" and value["result"] is None
            assert value["last_background_attempt"]["error_type"] == "RuntimeError"
            assert not background.snapshot()["background_in_flight"]
    asyncio.run(setup_failure())


def test_native_coordinator_carries_observer_route_and_rejects_changed_resumption(tmp_path):
    inputs = Path(_case(tmp_path)["input_root"])
    parent_script, worker_script = tmp_path / "parent.json", tmp_path / "child.json"
    parent_script.write_text(json.dumps([
        _response("ask", "delegate_workers", {"tasks": [{"task_id": "inspect", "question": "What is unknown?",
                                                        "budget": {"model_calls": 1, "tool_calls": 0}}]}),
        _response("stop", answer="The source is incomplete.")]))
    worker_script.write_text(json.dumps({"inspect": [_response("reply", answer=json.dumps(
        {"uncertain": [{"uncertainty_id": "scale", "statement": "The scale is unresolved."}]}))]}))
    out = tmp_path / "native"
    args = runtime_entry.parser().parse_args(["--out", str(out), "--run-root", str(tmp_path),
        "--images", str(inputs / "sketches"), "--provider", "scripted", "--script", str(parent_script),
        "--orchestrator", "--worker-concurrency", "2", "--worker-model", "observer-fixture",
        "--worker-output-tokens", "32768", "--mesh-worker-script", str(worker_script),
        "--model-calls", "6", "--tool-calls", "4", "--seconds", "180"])
    result = asyncio.run(runtime_entry.execute(args))
    assert result["workers"]["model"] == "observer-fixture"
    assert result["workers"]["tasks"][0]["status"] == "completed"
    events = EventStore.read_events(out / "events.jsonl")
    request, = [e.payload for e in events if e.task_id == "inspect" and e.payload.event_type == "adapter_request"]
    assert request.versions.remote_model.remote_alias == "observer-fixture"
    assert result["workers"]["token_budget"]["output_token_limit"] == 32768
    assert result["whole_run_counts"]["by_task"]["inspect"]["model_requests"] == 1
    assert result["whole_run_counts"]["model_requests"] == sum(
        event.payload.event_type == "adapter_request" for event in events)
    before = (out / "events.jsonl").read_bytes()
    args.resume = True
    args.worker_model = "different-worker"
    with pytest.raises(ValueError, match="configuration changed"):
        asyncio.run(runtime_entry.execute(args))
    assert (out / "events.jsonl").read_bytes() == before
