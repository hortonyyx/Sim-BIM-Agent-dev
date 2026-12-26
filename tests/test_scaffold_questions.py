"""Real loopback streams and a fake next engine; no credentials or external services."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import socket
import threading
import time
from types import SimpleNamespace

import httpx
from PIL import Image
import portalocker
import pytest

from scripts.tool_scripts import scaffold_mcp as mcp
from src.agent import scaffold
from src.agent_runtime import hosts, scaffold_protocol as protocol
from src.agent_runtime.questions import Questions
from src.workbench import runs, scaffold_runs
from tests.test_scaffold import draft, ONE, END


SECRET = "fake-question-secret-123"


def question(ident, **fields):
    return dict(id=ident, text=ident, images=[], max_tokens=2000, **fields)


@pytest.fixture
def service(tmp_path):
    state = SimpleNamespace(seen=[], counts=Counter(), active=0, peak=0,
                            behavior=lambda name, n, body: {}, lock=threading.Lock())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content = (body.get("input") or body.get("messages"))[-1]["content"]
            name = content if isinstance(content, str) else content[0]["text"]
            with state.lock:
                state.active += 1
                state.peak = max(state.peak, state.active)
                state.counts[name] += 1
                state.seen.append(dict(name=name, body=body, time=time.monotonic(), active=state.active))
                number = state.counts[name]
            try:
                action = state.behavior(name, number, body)
                time.sleep(action.get("delay", 0))
                status = action.get("status", 200)
                self.send_response(status)
                if status != 200:
                    self.send_header("Retry-After", str(action.get("retry_after", .1)))
                    self.end_headers()
                    return
                if not action.get("untyped"):
                    self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if action.get("stream_error"):
                    self.frame("error", dict(type="error", error=dict(type="overloaded_error", retry_after=.1)))
                    return
                if action.get("drop"):
                    self.wfile.write(b": started\n\n")
                    self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                for _ in range(action.get("pings", 0)):
                    self.wfile.write(b": thinking\n\n")
                    self.wfile.flush()
                    time.sleep(.025)
                answer = action.get("text", '{"ok":true}')
                if action.get("echo"):
                    answer = SECRET
                usage = {} if action.get("missing_usage") else dict(input_tokens=12, output_tokens=4,
                                                                     input_tokens_details={"cached_tokens": 2})
                cut = action.get("truncated")
                if self.path.endswith("/responses"):
                    reply = dict(status="incomplete" if cut else "completed", output=action.get("output", [dict(type="message", role="assistant",
                                 content=[dict(type="output_text", text=answer)])]), usage=usage)
                    self.frame("response.completed", dict(type="response.completed", response=reply))
                elif self.path.endswith("/messages"):
                    self.frame("message_start", dict(type="message_start", message=dict(usage=usage)))
                    self.frame("content_block_start", dict(type="content_block_start", index=0,
                                                           content_block=dict(type="thinking", thinking="")))
                    self.frame("content_block_delta", dict(type="content_block_delta", index=0,
                                                           delta=dict(type="thinking_delta", thinking="考虑")))
                    self.frame("content_block_start", dict(type="content_block_start", index=1,
                                                           content_block=dict(type="text", text="")))
                    self.frame("content_block_delta", dict(type="content_block_delta", index=1,
                                                           delta=dict(type="text_delta", text=answer)))
                    self.frame("message_delta", dict(type="message_delta", delta=dict(stop_reason="max_tokens" if cut else "end_turn"), usage=usage))
                    self.frame("message_stop", dict(type="message_stop"))
                else:
                    for part in (answer[:2], answer[2:]):
                        self.frame("", dict(choices=[dict(index=0, delta=dict(content=part), finish_reason=None)]))
                    self.frame("", dict(choices=[dict(index=0, delta={}, finish_reason="length" if cut else "stop")]))
                    meter = {} if not usage else dict(prompt_tokens=12, completion_tokens=4,
                                                      prompt_tokens_details={"cached_tokens": 2})
                    self.frame("", dict(choices=[], usage=meter))
                    self.wfile.write(b"data: [DONE]\n\n")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                with state.lock:
                    state.active -= 1

        def frame(self, name, value):
            self.wfile.write(hosts.wire_frame(name, value))
            self.wfile.flush()

    key = tmp_path / "outside-run-key"
    key.write_text(SECRET)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        state.config = dict(model="local-test", protocol="responses", key_file=str(key),
                            url=f"http://127.0.0.1:{server.server_port}", question_retry_delays=[.01, .01],
                            question_hedge_after=.08, question_hedge_factor=2)
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


def reader(tmp_path, service, **config):
    return Questions(tmp_path / "run", dict(service.config, **config))


@pytest.mark.parametrize("wire", ["responses", "messages", "chat"])
def test_independent_streams_and_parallelism(tmp_path, service, wire):
    barrier = threading.Barrier(6)
    def behavior(name, n, body):
        barrier.wait(timeout=5)
        return dict(pings=5, missing_usage=name == "q0", untyped=name == "q1")
    service.behavior = behavior
    runner = reader(tmp_path, service, protocol=wire, question_concurrency=6, request_timeout=.1)
    image = runner.run / "read/assets/a.jpg"
    image.parent.mkdir()
    Image.new("RGB", (10, 10), "white").save(image)
    questions = [question("q" + str(i)) for i in range(6)]
    questions[0]["images"] = ["read/assets/a.jpg"]
    runner.ask(questions)
    assert service.peak == 6
    assert runner.counts()["answered"] == 6
    assert len(runner.rounds) == 6
    assert sum(r["input_tokens"] is None for r in runner.rounds) == 1
    assert all(mcp.load(runner.path(q))["text"] == '{"ok":true}' for q in questions)
    for row in service.seen:
        body = row["body"]
        assert body["stream"] and not body.get("tools")
        history = body.get("input") or body["messages"]
        assert sum(m["role"] == "user" for m in history) == 1
        assert sum(m["role"] == "assistant" for m in history) == 0
        assert body[{"responses": "max_output_tokens", "messages": "max_tokens", "chat": "max_tokens"}[wire]] == 2000
    assert sum("base64" in json.dumps(row["body"]) for row in service.seen) == 1
    assert all(SECRET.encode() not in p.read_bytes() for p in runner.run.rglob("*") if p.is_file())


@pytest.mark.parametrize("status", [429, 503])
def test_overload_decreases_waits_and_recovers(tmp_path, service, status):
    def behavior(name, n, body):
        if name == "q0" and n == 1:
            return dict(status=status, retry_after=.18)
        return dict(delay=.035)
    service.behavior = behavior
    runner = reader(tmp_path, service, question_concurrency=4)
    limits = []
    runner.progress = lambda: limits.append(runner.limit)
    runner.ask([question("q" + str(i)) for i in range(25)])
    assert min(limits) == 2 and runner.limit == 4
    assert runner.counts()["answered"] == 25 and runner.counts()["retries"] == 1
    start = service.seen[0]["time"]
    assert all(r["time"] - start >= .17 for r in service.seen[4:])
    assert not any(r.get("failed") for r in [mcp.load(p) for p in (runner.directory / "answers").glob("*.json")])


def test_tail_hedge_uses_one_answer_and_cancels_loser(tmp_path, service):
    service.behavior = lambda name, n, body: dict(delay=.9 if name == "slow" and n == 1 else .025,
                                                 text='{"copy":' + str(n) + '}')
    runner = reader(tmp_path, service, question_concurrency=6)
    runner.ask([question("slow"), *[question("q" + str(i)) for i in range(5)]])
    assert service.counts["slow"] == 2
    assert mcp.load(runner.path(question("slow")))["text"] == '{"copy":2}'
    assert runner.counts()["hedges"] == 1
    assert sum(bool(r.get("cancelled")) for r in runner.rounds) == 1
    assert len(list((runner.directory / "answers").glob("*.json"))) == 6
    assert runner.active == 0


@pytest.mark.parametrize("mode", ["drop", "empty", "timeout"])
def test_retries_bad_transport_and_empty_answers(tmp_path, service, mode):
    def behavior(name, n, body):
        if name == "bad" and n == 1:
            return {"drop": True} if mode == "drop" else {"text": ""} if mode == "empty" else {"delay": .15}
        return {}
    service.behavior = behavior
    runner = reader(tmp_path, service, request_timeout=.08)
    runner.ask([question("bad"), question("good")])
    assert service.counts == {"bad": 2, "good": 1}
    assert runner.counts()["answered"] == 2 and runner.counts()["retries"] == 1
    failed, = [r for r in runner.rounds if r.get("failed")]
    assert failed["input_tokens"] == (12 if mode == "empty" else None)


def test_failure_is_an_answer_and_does_not_stop_the_batch(tmp_path, service):
    service.behavior = lambda name, n, body: dict(drop=True) if name == "bad" else {}
    runner = reader(tmp_path, service)
    runner.ask([question("bad"), question("good")])
    assert mcp.load(runner.path(question("bad")))["error"] == "TransientError"
    assert mcp.load(runner.path(question("good")))["error"] is None
    assert service.counts == {"bad": 3, "good": 1}
    before = service.counts.copy()
    reader(tmp_path, service).ask([question("bad"), question("good")])
    assert service.counts == before


def test_interruption_resume_skips_persisted_answers(tmp_path, service):
    service.behavior = lambda name, n, body: dict(delay=.3 if name == "slow" else .01)
    runner = reader(tmp_path, service)
    interrupted = False
    def progress():
        nonlocal interrupted
        if runner.path(question("fast")).exists() and not interrupted:
            interrupted = True
            raise RuntimeError("simulated stop")
    runner.progress = progress
    with pytest.raises(RuntimeError, match="simulated stop"):
        runner.ask([question("fast"), question("slow")])
    assert mcp.load(runner.path(question("fast")))["error"] is None
    resumed = reader(tmp_path, service)
    resumed.ask([question("fast"), question("slow")])
    assert service.counts["fast"] == 1 and resumed.counts()["answered"] == 2
    assert any(r.get("cancelled") for r in resumed.rounds)
    # A hard process stop leaves a pending journal instead of a cancellation receipt.
    path = resumed.directory / "calls/interrupted.json"
    mcp.save(path, dict(resumed.rounds[0], pending=True))
    loaded = reader(tmp_path, service)
    assert mcp.load(path)["error"] == "Interrupted" and mcp.load(path)["seconds"] is None
    assert any(r.get("error") == "Interrupted" for r in loaded.rounds)


@pytest.mark.parametrize("wire", ["responses", "chat", "messages"])
def test_echoed_credentials_are_never_written(tmp_path, service, wire):
    service.behavior = lambda name, n, body: dict(echo=True)
    runner = reader(tmp_path, service, protocol=wire)
    runner.ask([question("q")])
    assert mcp.load(runner.path(question("q")))["error"] == "RuntimeError"
    assert all(SECRET.encode() not in p.read_bytes() for p in runner.run.rglob("*") if p.is_file())


def test_paths_and_duplicate_ids(tmp_path, service):
    runner = reader(tmp_path, service)
    with pytest.raises(ValueError, match="题号"):
        runner.ask([question("../escape")])
    with pytest.raises(ValueError, match="重复"):
        runner.ask([question("same"), question("same")])
    q = question("bad-image")
    q["images"] = ["../outside-run-key"]
    runner.ask([q, question("good")])
    assert mcp.load(runner.path(q))["error"] == "ValueError"
    assert service.counts == {"good": 1}


def test_retry_after_http_date():
    value = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10))
    assert 8 < protocol.retry_after(value) <= 10
    assert protocol.retry_after("invalid") == 0


def test_stream_overload_is_retried_with_lower_concurrency(tmp_path, service):
    service.behavior = lambda name, n, body: dict(stream_error=True) if n == 1 else {}
    runner = reader(tmp_path, service, question_concurrency=4)
    limits = []
    runner.progress = lambda: limits.append(runner.limit)
    runner.ask([question("q")])
    assert service.counts["q"] == 2 and min(limits) == 2
    assert mcp.load(runner.path(question("q")))["error"] is None


@pytest.mark.parametrize("wire", ["messages", "chat"])
def test_native_tool_streams_preserve_reasoning_and_arguments(wire):
    stream = protocol.Stream(wire)
    if wire == "messages":
        events = [dict(type="content_block_start", index=0, content_block=dict(type="thinking", thinking="考虑")),
                  dict(type="content_block_delta", index=0, delta=dict(type="signature_delta", signature="signed")),
                  dict(type="content_block_start", index=1, content_block=dict(type="tool_use", id="call1", name="read", input={})),
                  dict(type="content_block_delta", index=1, delta=dict(type="input_json_delta", partial_json='{"id":')),
                  dict(type="content_block_delta", index=1, delta=dict(type="input_json_delta", partial_json='"building.json"}')),
                  dict(type="message_delta", delta=dict(stop_reason="tool_use"), usage=dict(output_tokens=5)),
                  dict(type="message_stop")]
    else:
        events = [dict(choices=[dict(delta=dict(reasoning_content="考虑"))]),
                  dict(choices=[dict(delta=dict(tool_calls=[dict(index=0, id="call1", type="function",
                      function=dict(name="read", arguments='{"id":'), extra_content=dict(signature="signed"))]))]),
                  dict(choices=[dict(delta=dict(tool_calls=[dict(index=0, function=dict(arguments='"building.json"}'))]),
                                     finish_reason="tool_calls")]), dict(usage=dict(completion_tokens=5))]
    for event in events:
        stream.feed(json.dumps(event))
    reply = stream.result()
    _, calls, meter = protocol.unpack(wire, reply)
    assert calls == [["call1", "read", '{"id": "building.json"}' if wire == "messages" else '{"id":"building.json"}']]
    assert meter["output_tokens"] == 5 and "考虑" in json.dumps(reply, ensure_ascii=False)
    assert "signed" in json.dumps(reply)


def thinking(wire, body):
    return {"responses": lambda: body.get("reasoning", {}).get("effort"), "chat": lambda: body.get("reasoning_effort"),
            "messages": lambda: body.get("output_config", body.get("thinking"))}[wire]()


@pytest.mark.parametrize("wire", ["responses", "messages", "chat"])
def test_a_reply_cut_off_while_thinking_is_asked_again_without_thinking(tmp_path, service, wire):
    service.behavior = lambda name, n, body: dict(truncated=True) if n == 1 else {}
    runner = reader(tmp_path, service, protocol=wire, effort="low", max_tokens=2000)
    runner.ask([question("q")])
    assert mcp.load(runner.path(question("q")))["error"] is None and service.counts["q"] == 2
    first, second = (thinking(wire, seen["body"]) for seen in service.seen)
    assert first == (dict(effort="low") if wire == "messages" else "low")
    assert second == (dict(type="disabled") if wire == "messages" else "none")
    assert [r.get("thinking") for r in runner.rounds] == [None, False]
    assert runner.limit == runner.target


def test_a_reply_cut_off_twice_is_not_asked_a_third_time(tmp_path, service):
    service.behavior = lambda name, n, body: dict(truncated=True)
    runner = reader(tmp_path, service, effort="low", question_retry_delays=[.01, .01, .01])
    runner.ask([question("q")])
    assert service.counts["q"] == 2 and mcp.load(runner.path(question("q")))["error"] == "TransientError"


def test_an_endpoint_that_always_thinks_gets_its_own_setting_back(tmp_path, service):
    def behavior(name, n, body):
        if thinking("chat", body) == "none":
            return dict(status=400)
        return dict(truncated=True) if n == 1 else {}
    service.behavior = behavior
    runner = reader(tmp_path, service, protocol="chat", effort="low")
    runner.ask([question("q")])
    assert mcp.load(runner.path(question("q")))["error"] is None
    assert [thinking("chat", seen["body"]) for seen in service.seen] == ["low", "none", "low"]


def test_chat_stream_accepts_unused_fields_sent_as_null():
    stream = protocol.Stream("chat")
    unused = dict(role=None, content=None, reasoning_content=None, tool_calls=None)
    for event in [dict(choices=[dict(index=0, delta=dict(unused, role="assistant", content=""), finish_reason=None)]),
                  dict(choices=[dict(index=0, delta=dict(unused, content="[1,"), finish_reason=None)]),
                  dict(choices=[dict(index=0, delta=dict(unused, content="2]"), finish_reason=None)]),
                  dict(choices=[dict(index=0, delta=dict(unused, tool_calls=[dict(index=0, id="c", type="function",
                      function=dict(name="read", arguments=None))]))]),
                  dict(choices=[dict(index=0, delta=dict(unused, tool_calls=[dict(index=0, id=None, type=None,
                      function=dict(name=None, arguments="{}"))]))]),
                  dict(choices=[dict(index=0, delta=None, finish_reason="stop")]),
                  dict(choices=None, usage=dict(prompt_tokens=3, completion_tokens=2))]:
        stream.feed(json.dumps(event))
    reply = stream.result()
    _, calls, meter = protocol.unpack("chat", reply)
    assert reply["choices"][0]["message"]["content"] == "[1,2]" and calls == [["c", "read", "{}"]]
    assert meter["output_tokens"] == 2


def fake_engine(monkeypatch, *, passed):
    original = scaffold.engine
    calls = []
    def engine(run, *args, **kwargs):
        if args[0] != "next":
            return original(run, *args, **kwargs)
        assert args == ("next", str(run))
        calls.append(str(run))
        for beat in (1, 2):
            ident = "beat" + str(beat)
            if not (run / f"read/answers/{ident}.json").exists():
                reply = dict(done=False, beat=beat, questions=[question(ident)])
                break
        else:
            data = draft()
            if passed:
                data["levels"][0]["id"] = "G"
            receipt, _ = mcp.invoke(run, "write", dict(rev=0, key="engine", draft=data))
            assert receipt["通过"] == passed
            reply = dict(done=True, passed=passed, errors=[] if passed else ["只需改层数"], review=["可选建议不必修"])
        return SimpleNamespace(returncode=0, stdout="engine log\n" + json.dumps(reply, ensure_ascii=False))
    monkeypatch.setattr(scaffold, "engine", engine)
    return calls


@pytest.mark.parametrize("passed", [True, False])
def test_execute_next_delivery_or_scoped_conversation(tmp_path, service, monkeypatch, passed):
    calls = fake_engine(monkeypatch, passed=passed)
    run = tmp_path / "product"
    config = dict(service.config, read_profile={"core_reads": 3})
    snapshots = []
    save = scaffold.save
    def record(path, value):
        if path.name == "metrics.json":
            snapshots.append(json.loads(json.dumps(value)))
        save(path, value)
    monkeypatch.setattr(scaffold, "save", record)
    turns = []
    def conversation(session):
        turns.append(session)
        task = session.header["task"]
        assert "只需改层数" in task and "可选建议不必修" not in task
        assert "G-F1" in task and "不重写整栋" in task
        assert "# 备料" not in task and "Q1 一层" not in task
        assert "rev=1" in task
        assert mcp.invoke(run, "patch", dict(rev=1, key="fix", ops=[ONE]))[0]["通过"]
        session.append([END], done=True, meter=dict(input_tokens=5, output_tokens=2, cached_tokens=None, seconds=.1))
    monkeypatch.setattr(hosts, "start", conversation)
    stats = scaffold.execute(run, dict(config=config, text=["一层"], inputs=[], parent=None, flow_version=1))
    assert len(calls) == 3 and len(turns) == (0 if passed else 1)
    assert scaffold.verified(run)
    assert mcp.load(run / "read/profile.json") == config["read_profile"]
    assert stats["phase"] == "完成" and stats["questions"]["answered"] == 2
    assert stats["calls"] == (2 if passed else 3)
    assert stats["input_tokens"] == (24 if passed else 29)
    assert any(s["phase"] == "读图" and s["questions"]["total"] == 2 for s in snapshots)
    assert stats["model_seconds"] == round(sum(r["seconds"] for r in stats["rounds"]), 3)
    assert all(SECRET.encode() not in p.read_bytes() for p in run.rglob("*") if p.is_file())


def test_resume_repair_does_not_restart_reading(tmp_path, service, monkeypatch):
    calls = fake_engine(monkeypatch, passed=False)
    run = tmp_path / "product"
    def stop(session):
        raise protocol.TransientError("simulated")
    monkeypatch.setattr(hosts, "start", stop)
    with pytest.raises(protocol.TransientError):
        scaffold.execute(run, dict(config=service.config, text=["一层"], inputs=[], parent=None, flow_version=1))
    assert mcp.load(run / "metrics.json")["resumable"]
    assert not (run / "read/profile.json").exists()
    def finish(session):
        assert mcp.invoke(run, "patch", dict(rev=1, key="fixed", ops=[ONE]))[0]["通过"]
        session.append([END], done=True)
    monkeypatch.setattr(hosts, "start", finish)
    stats = scaffold.execute(run)
    assert len(calls) == 3 and service.counts == {"beat1": 1, "beat2": 1}
    assert stats["calls"] == 2 and scaffold.verified(run)


def test_workbench_stop_then_cli_resume_keeps_answers_and_publishes(tmp_path, service, monkeypatch):
    fake_engine(monkeypatch, passed=True)
    directory = tmp_path / "runs/run-20261223-100000-12345678"
    run = directory / "scaffold"
    run.mkdir(parents=True)
    job = dict(config=service.config, text=["一层"], inputs=[], parent=None)
    mcp.save(run / "job.json", job)
    scaffold.prepare(run, job)
    runner = Questions(run, service.config)
    runner.ask([question("beat1")])
    mcp.save(run / "metrics.json", dict(phase="读图", resumable=False, seconds=0, rounds=runner.rounds))
    mcp.save(directory / "input.json", dict(mode="declaration", locale="zh-CN"))
    mcp.save(directory / "status.json", dict(id=directory.name, mode="declaration", status="running"))
    def stopped(path):
        scaffold_runs.stop(path)
        raise InterruptedError
    monkeypatch.setattr(scaffold_runs, "supervise", stopped)
    assert runs.execute(directory) == 1
    assert runs.status_at(directory)["resumable"]
    assert mcp.load(run / "metrics.json")["phase"] == "可续跑"
    def finish(path):
        assert not (path / "stop.request").exists()
        scaffold.execute(path / "scaffold")
        shutil.copyfile(path / "scaffold/out/Sim-BIM.html", path / "Sim-BIM.html")
    monkeypatch.setattr(scaffold_runs, "supervise", finish)
    assert scaffold.main(["resume", "--run", str(directory)]) == 0
    assert service.counts == {"beat1": 1, "beat2": 1}
    assert runs.status_at(directory)["status"] == "completed"
    assert (directory / "Sim-BIM.html").read_bytes() == (run / "out/Sim-BIM.html").read_bytes()


def test_workbench_crashed_supervisor_is_resumable(tmp_path):
    directory = tmp_path / "run-20261223-100000-12345678"
    (directory / "scaffold").mkdir(parents=True)
    mcp.save(directory / "scaffold/job.json", {})
    mcp.save(directory / "input.json", dict(locale="zh-CN", mode="declaration"))
    mcp.save(directory / "status.json", dict(id=directory.name, mode="declaration", status="running"))
    os.utime(directory / "status.json", (time.time() - 60, time.time() - 60))
    status = runs.status_at(directory)
    assert status["status"] == "interrupted" and status["resumable"]


def test_resume_can_retry_after_surviving_child_releases_lock(tmp_path, monkeypatch):
    directory = tmp_path / "runs/run-20261223-100000-12345678"
    run = directory / "scaffold"
    run.mkdir(parents=True)
    mcp.save(run / "job.json", {})
    mcp.save(directory / "input.json", dict(mode="declaration", locale="zh-CN"))
    mcp.save(directory / "status.json", dict(id=directory.name, mode="declaration", status="interrupted", resumable=True))
    def supervise(path):
        with portalocker.Lock(run / ".session", timeout=0):
            # The old child has completed; the supervisor can adopt its viewer.
            (path / "Sim-BIM.html").write_text("completed child viewer")
    monkeypatch.setattr(scaffold_runs, "supervise", supervise)
    with portalocker.Lock(run / ".session", timeout=0):
        assert scaffold.main(["resume", "--run", str(directory)]) == 1
    assert runs.status_at(directory)["status"] == "failed"
    assert scaffold.main(["resume", "--run", str(directory)]) == 0
    assert runs.status_at(directory)["status"] == "completed"


def test_subscription_uses_existing_connection_and_omits_unsupported_limit(tmp_path, monkeypatch):
    seen = []
    def respond(request):
        seen.append(request)
        return httpx.Response(200, json=dict(output=[END]))
    monkeypatch.setattr(protocol, "connection", lambda config: ("http://127.0.0.1/responses", SECRET))
    runner = Questions(tmp_path / "run", dict(provider="chatgpt-subscription", protocol="responses", model="subscription"))
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)))
    runner.ask([question("q1"), question("q2")])
    bodies = [json.loads(r.content) for r in seen]
    assert all(not b.get("tools") and "max_output_tokens" not in b for b in bodies)
    assert all(r.headers["authorization"] == "Bearer " + SECRET for r in seen)
    assert seen[0].headers["session_id"] != seen[1].headers["session_id"]
    assert all(SECRET.encode() not in p.read_bytes() for p in runner.run.rglob("*") if p.is_file())


@pytest.mark.parametrize("parameter", ["auto", "max_tokens", "max_completion_tokens"])
def test_workbench_freezes_reading_config(tmp_path, monkeypatch, parameter):
    prepared, directory = tmp_path / "prepared", tmp_path / "final"
    prepared.mkdir()
    mcp.save(prepared / "input.json", dict(coordinator=dict(provider="custom", model="a"), locale="zh-CN",
                                         blocks=[], taskBrief="一层"))
    catalog = {"custom": dict(revision="r1", questionConcurrency=7, readProfile={"reads": 5},
                              baseUrl="https://api.openai.com/v1", outputTokenParameter=parameter)}
    frozen = []
    def freeze(provider, *, expected_revision):
        frozen.append((provider, expected_revision))
        return expected_revision
    monkeypatch.setattr(scaffold_runs, "freeze_custom_connection", freeze)
    scaffold_runs.configure(prepared, directory, tmp_path / "host", catalog)
    config = mcp.load(prepared / "scaffold/job.json")["config"]
    assert config["question_concurrency"] == 7 and config["read_profile"] == {"reads": 5}
    assert frozen == [("custom", "r1")]
    assert config["output_token_parameter"] == ("max_tokens" if parameter == "max_tokens" else "max_completion_tokens")


def test_custom_connection_pin_survives_updates(tmp_path, monkeypatch):
    from src.workbench import custom_connections as custom
    monkeypatch.setenv("SIM_BIM_WORKBENCH_HOME", str(tmp_path / "settings"))
    provider, revision = custom.save_custom(dict(label="Test", baseUrl="http://localhost:8000", apiKey=SECRET,
                                                questionConcurrency=5, readProfile={"votes": 2}))
    catalog, = custom.custom_catalog("en", ())
    assert catalog["questionConcurrency"] == 5 and catalog["readProfile"] == {"votes": 2}
    custom.freeze_custom_connection(provider, expected_revision=revision)
    custom.save_custom(dict(label="Changed", baseUrl="http://localhost:8001", apiKey="different-test-key"), provider=provider)
    assert protocol.connection(dict(provider=provider, connection_revision=revision)) == ("http://localhost:8000", SECRET)
    assert SECRET not in json.dumps(custom.custom_catalog("en", ()))


def test_legacy_connection_revision_can_be_frozen_only_if_unchanged(tmp_path, monkeypatch):
    from src.workbench import custom_connections as custom
    monkeypatch.setenv("SIM_BIM_WORKBENCH_HOME", str(tmp_path / "settings"))
    provider, revision = custom.save_custom(dict(label="Old", baseUrl="http://localhost:8000", apiKey=SECRET))
    config = dict(provider=provider, connection_revision=revision)
    assert protocol.connection(config) == ("http://localhost:8000", SECRET)
    provider2, old = custom.save_custom(dict(label="Other", baseUrl="http://localhost:8001", apiKey=SECRET))
    custom.save_custom(dict(label="Changed"), provider=provider2)
    with pytest.raises(custom.InputError, match="connection changed"):
        protocol.connection(dict(provider=provider2, connection_revision=old))
