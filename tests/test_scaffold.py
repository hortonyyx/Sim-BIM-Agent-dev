"""Scripted model, real stdio and engine, no external services."""
import base64
import copy
import gzip
import io
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
import uuid

import httpx
import pytest
from PIL import Image
import yaml

from scripts.tool_scripts import scaffold_mcp as mcp
from src.agent import scaffold
from src.agent.decl.review import generate
from src.agent_runtime import hosts, scaffold_protocol
from src.workbench import runs, revisions, storage, parcel_catalog


def draft():
    return {
        "levels": [{"id": "G-F1", "h": 3, "plan": "a"}],
        "plans": {"a": {"outline": [0, 0, 9, 7], "rooms": "office.general"}},
        "facades": {"S": [{"door": [3, 4]}]},
        "facts": [{"say": "一层", "want": True, "from": "Q1", "check": {"floors": 1}}],
    }


def call(name, **args):
    return {"type": "function_call", "name": name, "arguments": json.dumps(args),
            "call_id": "call_" + uuid.uuid4().hex}


# The user asked for one storey; the draft has two until this is applied.
ONE = {"op": "replace", "path": ["levels", 0, "id"], "value": "G"}


def height(value):
    return {"op": "replace", "path": ["levels", 0, "h"], "value": value}


def edit():
    item = {"say": "层高四米", "want": True, "from": "Q2", "check": {"floor_height": 4}}
    return call("patch", key="edit", rev=0, ops=[
        height(4), {"op": "add", "path": ["facts", "-"], "value": item}])


END = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "交稿"}]}


@pytest.fixture(autouse=True)
def legacy_transcripts(monkeypatch):
    """These frozen pre-v2 transcripts exercise old jobs; v2 lives in test_inspection."""
    original = scaffold.execute
    def execute(run, job=None):
        return original(run, dict(job, flow_version=1) if job is not None else None)
    monkeypatch.setattr(scaffold, 'execute', execute)


@pytest.fixture
def model():
    steps, seen = [], []

    class Script(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            step = steps.pop(0) if steps else None
            if step is None or self.headers.get("Authorization") != "Bearer fake-test-secret":
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            reply = dict(status="completed", output=[step], usage=dict(
                input_tokens=10, output_tokens=3, input_tokens_details={"cached_tokens": 5}))
            self.wfile.write(hosts.wire_frame("response.completed", {"type": "response.completed", "response": reply}))

    with HTTPServer(("127.0.0.1", 0), Script) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", steps, seen
        finally:
            server.shutdown()
            thread.join()


def test_run_resume_edit(tmp_path, model, monkeypatch):
    monkeypatch.setattr(hosts, "RETRY_DELAYS", (0, 0, 0))
    url, script, seen = model
    parent, child = tmp_path / "p", tmp_path / "c"
    source = tmp_path / "资料"
    source.mkdir()
    Image.new("RGB", (120, 90), "white").save(source / "草图.png")
    key = tmp_path / "key"
    key.write_text("fake-test-secret")
    script.extend([call("write", key="first", rev=0, draft=draft()),
                   call("view", id="pack/raw/images/input-1-1.webp", box=[1, 2, 20, 30]), END, None])
    assert scaffold.main(["run", "--single-session", "--run", str(parent), "--input", str(source), "--text", "一层",
                          "--host", "stdio", "--url", url, "--protocol", "responses",
                          "--model", "test", "--effort", "high", "--key-file", str(key)]) == 1
    assert not (parent / "completed.json").exists()
    state = mcp.state(parent)
    assert state["rev"] == 1 and state["feedback"]["必须改"]
    assert "未交付" in seen[-1]["input"][-1]["content"]
    assert seen[2]["input"][-1]["output"][1]["type"] == "input_image"
    assert len(seen[1]["input"][-1]["output"]) == 1 + len(state['feedback']['叠图'])
    first = seen[0]["input"][0]["content"]
    assert "# 备料" in first[0]["text"] and "Q1 一层" in first[0]["text"]
    assert "## 四工具" in first[0]["text"] and "powershell" not in first[0]["text"]
    assert "syntax.md" not in str(seen[0])
    attachments = mcp.load(parent / "pack/attach.json")
    assert attachments and [base64.b64decode(p["image_url"].split(",")[1])
                            for p in first if p["type"] == "input_image"] == [
                                (parent / a["path"]).read_bytes() for a in attachments]
    assert mcp.load(parent / "metrics.json")["resumable"]
    script.extend([call("patch", rev=1, key="fix", ops=[ONE]), END])
    assert scaffold.main(["resume", "--run", str(parent)]) == 0
    assert len(seen) == 9 and all(row == seen[3] for row in seen[4:8])
    for old, new in zip(seen, seen[1:]):
        assert new["input"][:len(old["input"])] == old["input"]
        assert old["instructions"] == new["instructions"] and old["tools"] == new["tools"]
    assert [t["name"] for t in seen[0]["tools"]] == ["read", "view", "write", "patch"]
    assert seen[0]["reasoning"]["effort"] == "high"
    stats = mcp.load(parent / "metrics.json")
    assert stats["calls"] == 9 and stats["missing_usage"] == 4 and not stats["resumable"]
    assert (stats["builds"], stats["input_tokens"], stats["cached_tokens"]) == (2, 50, 25)
    assert len(stats["rounds"]) == stats["calls"]
    assert stats["model_seconds"] == round(sum(r["seconds"] for r in stats["rounds"]), 3)
    assert stats["build_seconds"] > 0 and stats["prepare_seconds"] > 0
    for block in seen[-1]["input"][-1]["output"][1:]:
        with Image.open(io.BytesIO(base64.b64decode(block["image_url"].split(",")[1]))) as im:
            assert max(im.size) <= 1600
    assert all(b"fake-test-secret" not in file.read_bytes() for file in parent.rglob("*") if file.is_file())
    assert "fake-test-secret" not in json.dumps(seen)
    before = mcp.load(parent / "building.json")
    with pytest.raises(ValueError):
        mcp.invoke(parent, "read", {"id": "../key"})
    with pytest.raises(ValueError):
        mcp.invoke(parent, "patch", {"rev": 0, "key": "late", "ops": [height(5)]})
    assert mcp.invoke(parent, "patch", {"rev": 1, "key": "fix", "ops": [ONE]})[0]["rev"] == 2
    script.extend([call("write", key="replace", rev=0, draft=draft()), edit(), END])
    assert scaffold.main(["edit", "--parent", str(parent), "--run", str(child), "--text", "层高四米"]) == 0
    assert "只允许 patch" in seen[-2]["input"][-1]["output"][0]["text"]
    assert before == mcp.load(parent / "building.json")
    after = mcp.load(child / "building.json")
    assert after["levels"][0]["h"] == 4
    assert after["delivery"]["revision"] == "1.1"
    assert after["plans"] == before["plans"] and after["facts"][:-1] == before["facts"]
    message = seen[-3]["input"][0]["content"]
    assert "Q2 层高四米" in message[0]["text"] and "office.general" in message[0]["text"]
    assert "# 备料" not in message[0]["text"] and len(message[0]["text"]) < len(first[0]["text"])
    assert len([p for p in message if p["type"] == "input_image"]) == 1
    assert mcp.load(child / "out/building.json")["floors"][0]["height"] == 4
    assert scaffold.verified(child) and scaffold.verified(parent)
    (child / "out/materials.json").unlink()
    assert not scaffold.verified(child)


def test_review_images(tmp_path):
    run, out = tmp_path / "run", tmp_path / "images"
    pack = run / "pack"
    pack.mkdir(parents=True)
    (run / "audit").mkdir()
    (run / "out").mkdir()
    data = draft()
    data["levels"][0]["id"] = "G"
    data["plans"]["a"].update(image="page1", up="N")
    mcp.save(run / "building.json", data)
    mcp.save(run / "audit/result.json", {})
    ring = [[0, 0], [9, 0], [9, 7], [0, 7]]
    mcp.save(run / "out/building.json", dict(
        floors=[dict(label="G", level="L1", height=3)], levels=[dict(id="L1", z=0)],
        spaces=[dict(function="office.general", sections=[dict(z=0, height=3, outline=dict(outer=ring))])],
        openings=[], faces=[], facades=[]))
    drawing = dict(id="page1", image="page1", file="page1.webp", bbox_px=[0, 0, 90, 70],
                   candidates=[dict(rotation=0, fit=1, affine=[[.1, 0, 0], [0, -.1, 7]], walls=[])])
    mcp.save(pack / "pack.json", dict(bounds=[[0, 0, 0], [9, 7, 3]], drawings=[drawing],
             outlines=[dict(id=1, z=[0, 3], polygons=[dict(outer=ring, holes=[])])]))
    for name in ["page1", "South", "North", "West", "East"]:
        Image.new("RGB", (180, 140), "white").save(pack / (name + ".webp"))
    texture = base64.b64encode((pack / "South.webp").read_bytes()).decode()
    part = dict(indices=[0, 1, 2], positions=[0, 0, 0, 9, 0, 0, 0, 7, 3], texture=0, uv=[0, 0, 1, 0, 0, 1])
    with gzip.open(pack / "texture.json.gz", "wt") as stream:
        json.dump(dict(parts=[part], textures=["data:image/webp;base64," + texture]), stream)
    images = generate(run, out)
    assert [p.stem for _, p in images] == ["plan-01", *["ground-"+s for s in "SNEW"],
                                          *["facade-"+s for s in "SNEW"], "iso", "shape", "floor-01"]
    assert "page1" in images[0][0] and "取 G" in images[0][0]
    for caption, path in images:
        assert caption and path.parent == out
        with Image.open(path) as im:
            im.verify()
    assert "办公室 1/63.0" in (out / "facts.md").read_text(encoding="utf8")


def run_check(tmp_path, model):
    url, script, _ = model
    key = tmp_path / "key"
    key.write_text("fake-test-secret")
    data = draft()
    data["levels"][0]["id"] = "G"
    script[:0] = [call("write", rev=0, key="first", draft=data), END]
    return scaffold.main(["run", "--single-session", "--check", "--run", str(tmp_path / "p"), "--text", "一层",
                          "--host", "stdio", "--url", url, "--protocol", "responses",
                          "--model", "test", "--key-file", str(key)])


def test_run_check_then_edit_and_check(tmp_path, model, capsys):
    _, script, seen = model
    parent, child = tmp_path / "p", tmp_path / "p-check"
    script.extend([call("patch", key="fix", rev=0, ops=[height(5)]), END])
    assert run_check(tmp_path, model) == 0
    paths = capsys.readouterr().out.splitlines()
    assert paths[:2] == [str(p / "out/Sim-BIM.html") for p in (parent, child)]
    assert scaffold.verified(parent) and scaffold.verified(child)
    assert mcp.load(parent / "out/building.json")["floors"][0]["height"] == 3
    assert mcp.load(child / "out/building.json")["floors"][0]["height"] == 5
    assert mcp.load(child / "out/datapackage.json")["title"].endswith("复核版")
    first, = seen[2]["input"]
    task, caption, image = first["content"]
    assert "分层平面" in caption["text"]
    assert base64.b64decode(image["image_url"].split(",")[1]) == (child / "check/floor-01.jpg").read_bytes()
    text = task["text"]
    assert all(s in text for s in ["Q1 一层", "写声明", scaffold.PATCH_GUIDE, "office.general",
               mcp.state(parent)["feedback"]["请看一眼"][0], (child / "check/facts.md").read_text(encoding="utf8")])
    assert "go.py" not in text and "powershell" not in text

    edited, same = tmp_path / "edited", tmp_path / "same"
    script.extend([edit(), END, END])
    assert scaffold.main(["edit", "--parent", str(child), "--run", str(edited), "--text", "层高四米"]) == 0
    assert scaffold.main(["check", "--parent", str(edited), "--run", str(same), "--model", "other"]) == 0
    text = seen[-1]["input"][0]["content"][0]["text"]
    assert seen[-1]["model"] == "other" and "Q1 一层" in text and "Q2 层高四米" in text
    before, after = [mcp.load(p / "building.json") for p in (edited, same)]
    assert after["delivery"] == dict(revision="1.1.1.1", title="复核版")
    assert after == dict(before, delivery=after["delivery"])
    assert mcp.state(same)["rev"] == 0 and scaffold.verified(same)
    # A user's edit keeps its numbers; a check may still move what it rewrote onto the drawing.
    assert [mcp.load(p / "audit/settled.json")["mode"] for p in (child, edited, same)] == ["check", "edit", "check"]
    assert mcp.load(same / "out/building.json")["floors"][0]["height"] == 4


def test_looking_without_a_draft_is_answered_with_a_nudge(tmp_path, model):
    url, script, seen = model
    key = tmp_path / "key"
    key.write_text("fake-test-secret")
    data = draft()
    data["levels"][0]["id"] = "G"
    script[:0] = [call("read"), call("read"), call("read"), call("write", rev=0, key="first", draft=data),
                  call("read"), END]
    assert scaffold.main(["run", "--single-session", "--run", str(tmp_path / "p"), "--text", "一层", "--host", "stdio", "--url", url,
                          "--protocol", "responses", "--model", "test", "--key-file", str(key)]) == 0
    answers = [json.dumps(item, ensure_ascii=False) for item in seen[-1]["input"]
               if item.get("type") == "function_call_output"]
    assert ["还没有底稿" in text for text in answers] == [False, False, True, False, False]


def test_run_check_failure_and_resume(tmp_path, model, monkeypatch, capsys):
    monkeypatch.setattr(hosts, "RETRY_DELAYS", ())
    _, script, seen = model
    parent, child = tmp_path / "p", tmp_path / "p-check"
    assert run_check(tmp_path, model) == 1
    output = capsys.readouterr()
    assert str(parent / "out/Sim-BIM.html") in output.out and str(child) in output.err
    assert scaffold.verified(parent) and not (child / "completed.json").exists()
    assert mcp.load(child / "metrics.json")["resumable"]
    script.append(END)
    assert scaffold.main(["resume", "--run", str(child)]) == 0
    assert seen[-1] == seen[-2] and scaffold.verified(child) and scaffold.verified(parent)


@pytest.mark.parametrize("protocol", ["chat", "messages", "responses"])
def test_protocol_and_dsh(tmp_path, protocol, monkeypatch):
    config = {"model": "test", "protocol": protocol, "max_tokens": 2048, "effort": "high"}
    img = SimpleNamespace(mimeType="image/jpeg", data="YWJj")
    task = scaffold_protocol.user_content(protocol, "任务", [("附件", img)])
    session = hosts.Conversation(tmp_path, config, "system", task, mcp.TOOLS, mcp.state)
    body = scaffold_protocol.request(config, session.header, session.history)
    blocks = (body.get("messages") or body.get("input"))[-1]["content"]
    assert blocks[0]["text"] == "任务" and blocks[1]["text"] == "附件"
    if protocol == "chat":
        assert blocks[-1] == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,YWJj"}}
    elif protocol == "messages":
        assert blocks[-1] == {"type": "image", "source": {
            "type": "base64", "media_type": "image/jpeg", "data": "YWJj"}}
    else:
        assert blocks[-1] == {"type": "input_image", "image_url": "data:image/jpeg;base64,YWJj"}
    overlay = yaml.safe_load(hosts.dsh_profile("http://127.0.0.1", "test", tmp_path))
    assert {r["id"] for r in overlay if r.get("disabled")} >= {"tool-fs", "tool-bash", "tool-web", "compaction-basic"}
    inserted = [r for row in overlay for r in row.get("insert", [])]
    assert len(inserted) == 1 and "scripts.tool_scripts.scaffold_mcp" in inserted[0]["config"]["args"]
    event = call("read")
    if protocol == "messages":
        reply = {"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "abc", "name": "read", "input": {}}]}
    elif protocol == "chat":
        reply = {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant",
                 "tool_calls": [{"type": "function", "id": "abc", "function": {"name": "read", "arguments": "{}"}}]}}]}
    else:
        reply = {"output": [event]}
    monkeypatch.setattr(scaffold_protocol, "send", lambda *a: reply)
    relay = object.__new__(hosts.Relay)
    relay.server = SimpleNamespace(conversation=session, waiting=[])
    packet = {"tools": [{"name": hosts.PREFIX + t.name} for t in mcp.TOOLS], "input": []}
    assert b"mcp__sim_bim__read" in relay.exchange(packet)
    restored = hosts.Conversation(tmp_path, config, "ignored", "changed", mcp.TOOLS, mcp.state)
    assert restored.pending == session.pending
    assert restored.history[0]["content"] == task
    url = "data:image/png;base64,QUJD"
    packet["input"].append({"type": "function_call_output", "call_id": relay.server.waiting[0],
                            "output": [{"type": "input_text", "text": "ok"}, {"type": "input_image", "image_url": url}]})
    relay.exchange(packet)
    outgoing = scaffold_protocol.request(config, session.header, session.history)
    assert "QUJD" in json.dumps(outgoing) and len(outgoing["tools"]) == 4
    packet["tools"].append({"name": "shell"})
    with pytest.raises(ValueError):
        relay.exchange(packet)


def test_dsh_headless_loopback(tmp_path, monkeypatch, model):
    """Substitute only the desktop binary. Use real local relay, SSE and auth."""
    url, script, seen = model
    key = tmp_path / "private"
    key.write_text("fake-test-secret")
    config = dict(model="local", url=url, protocol="responses", key_file=str(key))
    session = hosts.Conversation(tmp_path, config, "system", "task", mcp.TOOLS, lambda run: {"passed": True})
    script.extend([call("view", id="plan.png"), END])
    exe = tmp_path / "host.exe"
    monkeypatch.setattr(hosts, "installed_executable", lambda path: exe)

    def desktop(command, *, env, **kwargs):
        assert command[0] == exe and "headless" in command
        assert "fake-test-secret" not in str(env)
        endpoint = env["SIM_BIM_LOCAL_ENDPOINT"]
        tools = [{"name": hosts.PREFIX + t.name} for t in mcp.TOOLS]
        with httpx.Client(trust_env=False) as client:
            assert client.post(endpoint, json={}).status_code == 403
            headers = {"Authorization": "Bearer " + env["SIM_BIM_RELAY_TOKEN"]}
            response = client.post(endpoint, headers=headers, json=dict(tools=tools, input=[]))
            response.raise_for_status()
            events = [json.loads(v) for _, v in scaffold_protocol.provider_events(response.iter_lines())]
            action, = events[-1]["response"]["output"]
            assert action["name"] == "mcp__sim_bim__view"
            receipt = dict(type="function_call_output", call_id=action["call_id"],
                           output=[{"type": "input_image", "image_url": "data:image/png;base64,QUJD"}])
            result = client.post(endpoint, headers=headers, json=dict(tools=tools, input=[receipt]))
            result.raise_for_status()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(hosts.subprocess, "run", desktop)
    hosts.start(session)
    assert session.done and seen[0]["tools"] == seen[1]["tools"]
    assert seen[1]["input"][-1]["output"][0]["image_url"].endswith("QUJD")


def test_workbench_tree(tmp_path, monkeypatch, model):
    from src.workbench.trace import trace_page
    from src.workbench.scaffold_runs import stop, supervise
    url, script, _ = model
    project = storage.open_project(tmp_path, "zh-CN")
    route = {"provider": "chatgpt-subscription", "model": "test"}
    project.update(coordinator=route, taskBrief="一层")
    storage.persist(tmp_path, project)
    catalog = [dict(provider=route["provider"], models=[dict(id="test")], connected=True)]
    monkeypatch.setattr(runs, "workbench_executable", lambda: tmp_path / "host")
    monkeypatch.setattr(runs, "launch_prepared", lambda directory, locale, started: started)
    result = runs.begin(tmp_path, project["revision"], catalog, {}, True)
    parent = runs.run_dir(tmp_path, result["id"])
    job = mcp.load(parent / "scaffold/job.json")
    assert job["text"] == ["一层"] and "limits" not in job["config"]
    secret = tmp_path / "secret"
    secret.write_text("fake-test-secret")
    def finish(directory, action, *, interrupt=False):
        path = directory / "scaffold/job.json"
        private = mcp.load(path)
        private["single_session"] = True
        private['flow_version'] = 1
        private["config"] = dict(host="stdio", model="test", url=url, protocol="responses", key_file=str(secret))
        mcp.save(path, private)
        if interrupt:
            script.append(action)
            assert runs.execute(directory) == 1
            assert runs.status_at(directory)["resumable"]
            assert not script
            script.append(END)
            assert scaffold.main(["resume", "--run", str(directory)]) == 0
            assert runs.status_at(directory)["status"] == "completed"
        else:
            script.extend([action, END])
            assert runs.execute(directory) == 0
        page = trace_page(directory)
        assert page["run"]["viewer"].endswith("/Sim-BIM.html")
        assert page["run"]["progress"]["builds"] == 1
        assert page["events"][0]["text"] == action["name"]
        assert trace_page(directory, page["cursor"])["events"] == []
        assert (directory / "Sim-BIM.html").read_bytes() == (directory / "scaffold/out/Sim-BIM.html").read_bytes()

    first = draft()
    first["levels"][0]["id"] = "G"
    finish(parent, call("write", rev=0, key="x", draft=first), interrupt=True)
    data = mcp.load(parent / "scaffold/out/building.json")
    body = dict(workspaceTag=runs.workspace_tag(tmp_path), parentRunId=parent.name,
                parentModelId=hashlib.sha256((data["model"] + "/" + data["revision"]).encode()).hexdigest(),
                requestId=str(uuid.uuid4()), draft=dict(instructions="层高四米", notes=[], northAngle=None))
    child = revisions.begin_revision(tmp_path, body, lambda locale: catalog)
    assert revisions.begin_revision(tmp_path, copy.deepcopy(body), lambda locale: catalog) == child
    path = runs.run_dir(tmp_path, child["id"])
    assert mcp.load(path / "scaffold/job.json")["parent"] == str(parent / "scaffold")
    finish(path, edit())
    node = parcel_catalog._read_run(path, True)
    assert node["parentId"] == parent.name and node["config"]["edits"]["instructions"] == "层高四米"
    tree, = parcel_catalog._trees({parent.name: parcel_catalog._read_run(parent, True), path.name: node},
                                  {"order": [], "adopted": {}})
    assert tree["nodes"][1]["id"] == path.name
    another = revisions.begin_revision(tmp_path, dict(body, requestId=str(uuid.uuid4())), lambda locale: catalog)
    cancelled = runs.run_dir(tmp_path, another["id"])
    stop(cancelled)
    with pytest.raises(InterruptedError):
        supervise(cancelled)


@pytest.mark.parametrize("ident", ["W", "S", "E", "N", "plan", "page1+1:1"])
def test_engine_look(tmp_path, ident):
    pack = tmp_path / "pack"
    pack.mkdir()
    Image.new("RGB", (100, 100), "white").save(pack / "page.webp")
    mcp.save(pack / "pack.json", {"bounds": [[0, 0, 0], [8, 6, 4]], "drawings": [{
        "id": "page1+1", "file": "page.webp", "bbox_px": [0, 0, 100, 100], "candidates": [{"affine": [[1, 0, 0], [0, 1, 0]]}]}]})
    args = {"id": ident, "area": [-1, 0, 3.5, 4]}
    result, images = mcp.invoke(tmp_path, "view", args)
    assert result["area"] == args["area"] and result["id"] == ident
    assert base64.b64decode(images[0].data) == (tmp_path / "look.png").read_bytes()
    with pytest.raises(ValueError):
        mcp.invoke(tmp_path, "view", dict(args, box=[0, 0, 1, 1]))


def test_repeated_error_then_recover(tmp_path):
    for i in range(4):
        args = dict(rev=i, key=str(i), draft=draft())
        receipt, _ = mcp.invoke(tmp_path, "write", args)
        assert not receipt["通过"] and list(receipt)[:3] == ["通过", "必须改", "请看一眼"]
        assert ("改写示例" in receipt["必须改"][0]) == (i >= 2)
        assert mcp.invoke(tmp_path, "write", args)[0] == receipt
    assert '"say":"一层"' in receipt["必须改"][0] and "可先删掉" in receipt["必须改"][0]
    value, _ = mcp.invoke(tmp_path, "patch", dict(rev=4, key="fix", ops=[ONE]))
    assert value["通过"] and not mcp.state(tmp_path)["streaks"]


def test_review_summary_and_streak_reset(tmp_path, monkeypatch):
    (tmp_path / "audit").mkdir()
    def fake(run, *args, **kwargs):
        mcp.save(run / "audit/result.json", dict(ok=True, published=True, summary=list(range(16)),
                                                review=["详细"] * 50, fit=["详情"]))
        return SimpleNamespace(returncode=0, stdout="")
    monkeypatch.setattr(mcp, "engine", fake)
    revision = {"pending": draft(), "streaks": {"旧": 3}}
    mcp.build(tmp_path, revision)
    assert revision["feedback"] == {"必须改": [], "请看一眼": list(range(12)), "叠图": []}
    assert not revision["streaks"]


@pytest.mark.parametrize("failure", [httpx.ReadError("lost"), httpx.ConnectError("offline"),
                                    httpx.ReadTimeout("timeout"), 429, 503])
def test_model_retry_and_meter(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(scaffold_protocol, "connection", lambda c: ("https://invalid.test", "secret"))
    seen, waits = [], []
    def post(request):
        seen.append(json.loads(request.content))
        if len(seen) < 3:
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure)
        return httpx.Response(200, json={"output": [END], "usage": {
            "input_tokens": 9, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 2}}})
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(post)))
    monkeypatch.setattr(hosts.time, "sleep", waits.append)
    session = hosts.Conversation(tmp_path, {"protocol": "responses", "model": "test"},
                                 "system", "task", mcp.TOOLS, lambda run: {"passed": True})
    assert session.next_calls() == [] and session.done
    assert seen[0] == seen[1] == seen[2] and waits == [1, 2]
    assert session.usage[-1]["attempt"] == 3 and session.usage[-1]["cached_tokens"] == 2


def test_edit_reuses_only_matching_geometry(tmp_path):
    parent, child = tmp_path / "p", tmp_path / "c"
    parent.mkdir()
    job = dict(inputs=[], text=["一层"], config={})
    scaffold.prepare(parent, job)
    data = draft()
    data["levels"][0]["id"] = "G"
    value, _ = mcp.invoke(parent, "write", dict(rev=0, key="x", draft=data))
    assert value["通过"]
    mcp.save(parent / "completed.json", dict(draft=scaffold.digest(parent / "building.json"),
                                             package=scaffold.package_files(parent)))
    child.mkdir()
    scaffold.prepare(child, dict(parent=str(parent), text=["补充外墙材质"]))
    ops = [{"op": "add", "path": ["materials"], "value": {"wall": "石材"}}]
    assert mcp.invoke(child, "patch", dict(rev=0, key="m", ops=ops))[0]["通过"]
    assert mcp.load(child / "audit/result.json")["compiler"]["reused"]
    assert mcp.invoke(child, "patch", dict(rev=1, key="g", ops=[height(5)]))[0]["通过"]
    assert not mcp.load(child / "audit/result.json")["compiler"].get("reused")
    assert mcp.load(child / "out/building.json")["floors"][0]["height"] == 5


def test_facts_can_be_corrected_without_losing_history(tmp_path):
    job = dict(inputs=[], text=["一层"], config={})
    scaffold.prepare(tmp_path, job)
    data = draft()
    data["levels"][0]["id"] = "G"
    data["facts"][0]["check"]["floors"] = 2
    assert not mcp.invoke(tmp_path, "write", dict(rev=0, key="first", draft=data))[0]["通过"]
    ops = [{"op": "replace", "path": ["facts", 0, "check", "floors"], "value": 1}]
    assert mcp.invoke(tmp_path, "patch", dict(rev=1, key="second", ops=ops))[0]["通过"]
    rows = (tmp_path / "audit/reading.jsonl").read_text(encoding="utf8").splitlines()
    assert [json.loads(s)["declaration"]["facts"][0]["check"]["floors"] for s in rows] == [2, 1]


def test_repeated_errors_use_the_actual_field():
    row = draft()
    row["levels"][0]["heigth"] = 3.6
    error = "levels[0].heigth：未识别。改法：核对是否应为 height"
    rev = {"pending": row}
    for errors in ([error], [error, "另一个"], ["另一个"], [error], [error]):
        assert mcp.explain_repeats(rev, errors) == errors
    message, = mcp.explain_repeats(rev, [error])
    assert '{"height":3.6}' in message and "可先删掉" in message


def test_non_retryable_request(monkeypatch, tmp_path):
    monkeypatch.setattr(scaffold_protocol, "connection", lambda c: ("https://invalid.test", "secret"))
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    session = hosts.Conversation(tmp_path, {"protocol": "chat", "model": "test"},
                                 "system", "task", mcp.TOOLS, mcp.state)
    with pytest.raises(RuntimeError, match="401"):
        session.next_calls()
    assert len(session.usage) == 1


@pytest.mark.parametrize("words,expected", [
    ("4到19楼把6号和7号办公打通", (4, 19, 16)), ("F5-F9 加一间会议室", (5, 9, 5)), ("12层改成机房", (12, 12, 1)),
    ("3/F 走廊加宽", (3, 3, 1)), ("6号和7号办公打通", None), ("窗高改成 1.5 米", None), ("首层层高改成 4.5 米", None)])
def test_edit_understands_storeys(words, expected):
    found = scaffold.storeys(words)
    assert (min(found), max(found), len(found)) == expected if expected else not found


def test_edit_attaches_the_drawing_of_named_storeys(tmp_path):
    (tmp_path / "pack").mkdir()
    for name in ("plan.png", "facades.jpg", "pack/std-1.jpg", "pack/shop-1.jpg"):
        Image.new("RGB", (20, 20), "white").save(tmp_path / name)
    mcp.save(tmp_path / "pack/pack.json", {"drawings": [{"id": "std"}, {"id": "shop"}]})
    mcp.save(tmp_path / "building.json", {"levels": [{"id": "G", "plan": "a"}, {"id": "F3-F19", "plan": "b"}],
                                          "plans": {"a": {"image": "shop"}, "b": {"image": "std"}}})

    def names(words):
        return [name for name, _ in scaffold.edit_images(tmp_path, words)]

    assert names("4到19楼把6号和7号办公打通") == ["父版 plan.png", "父版 pack/std-1.jpg"]
    assert names("标准层的走廊加宽") == ["父版 plan.png", "父版 pack/std-1.jpg"]
    assert names("首层大堂改小一点") == ["父版 plan.png", "父版 pack/shop-1.jpg"]


def test_doors_on_a_higher_street_and_plain_wording():
    engine = Path(scaffold.__file__).parent / "decl/engine"
    code = """
import cladding, syntax
levels = [dict(id="G", z=.345, height=3.6), dict(id="F1", z=3.945, height=4)]
door = dict(kind="opening", x=[18, 28], z=[1.42, 5])
land = lambda **k: [l["id"] for l, *_ in cladding.floors(door, levels, **k)]
assert land() == [] and land(street=1.38) == ["G"] and land(asked=True) == ["G"]
rows = [{"as": "door", "from": 18, "to": 28, "height": 3.5}, {"door": [18, 28], "height": 3.5}, {"use": "W1", "as": "open"}]
assert syntax.facade_row(rows, 0) == rows[1] == syntax.facade_row(rows, 1) and syntax.facade_row(rows, 2) == rows[2]
"""
    subprocess.run([sys.executable, "-B", "-c", code], cwd=engine, check=True)


@pytest.fixture
def frame_engine(monkeypatch):
    import importlib
    monkeypatch.syspath_prepend(str(Path(scaffold.__file__).parent / "decl/engine"))
    return importlib.import_module("prepare")


def frame_section(engine, width=70, height=60):
    return engine.templates([dict(id=0, z=[0, 12], polygons=[dict(
        outer=[[0, 0], [width, 0], [width, height], [0, height]], holes=[])])])


def column_sheet():
    from PIL import ImageDraw
    im = Image.new("L", (1100, 850), 255)
    pen = ImageDraw.Draw(im)
    pen.rectangle([100, 100, 800, 700], outline=70)
    for x in (100, 250, 400, 550, 700, 800):
        for y in (100, 700):
            pen.rectangle([x-5, y-6, x+5, y+6], fill=40)
    for x in (100, 800):
        for y in (300, 500):
            pen.rectangle([x-5, y-6, x+5, y+6], fill=40)
    pen.rectangle([350, 300, 520, 470], outline=40, width=4)
    # A longer dimension line beyond the column row must stay outside.
    pen.line([840, 75, 840, 725], fill=50)
    return im


@pytest.mark.parametrize("turn", range(4))
def test_frame_recovers_sparse_column_perimeter(frame_engine, turn):
    import numpy as np
    engine = frame_engine
    im = column_sheet()
    box, expected = [100, 100, 600, 700], [100, 100, 800, 700]
    for _ in range(turn):
        width = im.width
        box = [box[1], width-box[2]-1, box[3], width-box[0]-1]
        expected = [expected[1], width-expected[2]-1, expected[3], width-expected[0]-1]
        im = im.transpose(Image.Transpose.ROTATE_90)
    gray = np.asarray(im)
    parts = frame_section(engine)
    old, trials = engine.register(gray, box, parts)
    corrected, choices, _, review = engine.verify_frame(gray, box, parts, old, trials)
    assert max(abs(np.array(corrected)-expected)) <= 1
    assert review is None
    scales = np.linalg.norm(engine.paper.matrix(choices[0])[:2, :2], axis=0)
    assert max(scales) / min(scales) < 1.01


@pytest.mark.parametrize("tint", [False, True])
def test_frame_removes_gray_margin_with_watermark(frame_engine, tint):
    import numpy as np
    from PIL import ImageDraw
    engine = frame_engine
    im = Image.new("RGB", (1100, 850), (132, 132, 132))
    pen = ImageDraw.Draw(im)
    # Repeated pale marks spoil standard deviation but not the background majority.
    for y in range(15, 850, 50):
        for x in range(10, 1100, 110):
            pen.text((x, y), "sample", fill=(190, 190, 190))
    pen.rectangle([100, 200, 900, 600], fill=(220, 207, 239) if tint else "white")
    pen.rectangle([100, 200, 900, 600], outline=(60, 60, 60), width=4)
    pen.rectangle([350, 350, 650, 450], outline=(60, 60, 60), width=4)
    gray = np.asarray(im.convert("L"))
    box = [90, 190, 935, 610]
    parts = frame_section(engine, 80, 40)
    old, trials = engine.register(gray, box, parts)
    corrected, _, _, review = engine.verify_frame(gray, box, parts, old, trials)
    assert max(abs(np.array(corrected)-[100, 200, 900, 600])) <= 3
    assert review is None


def test_frame_keeps_correct_box_and_dimension_line(frame_engine):
    import numpy as np
    engine = frame_engine
    gray = np.asarray(column_sheet())
    box = [100, 100, 800, 700]
    parts = frame_section(engine)
    choices, trials = engine.register(gray, box, parts)
    result = engine.verify_frame(gray, box, parts, choices, trials)
    assert result[:3] == (box, choices, trials)
    assert result[3] is None


def test_frame_ambiguous_neighbor_keeps_exact_registration(frame_engine):
    import numpy as np
    from PIL import ImageDraw
    engine = frame_engine
    im = column_sheet()
    pen = ImageDraw.Draw(im)
    # Another complete column row could be a neighboring plan or external colonnade.
    pen.line([880, 100, 880, 700], fill=50)
    for y in (100, 300, 500, 700):
        pen.rectangle([875, y-6, 885, y+6], fill=40)
    gray = np.asarray(im)
    box = [100, 100, 600, 700]
    parts = frame_section(engine)
    choices, trials = engine.register(gray, box, parts)
    result = engine.verify_frame(gray, box, parts, choices, trials)
    assert result[:3] == (box, choices, trials)
    assert "范围不唯一" in result[3]


@pytest.mark.parametrize("manual,mesh", [(True, True), (False, False)])
def test_frame_preserves_manual_and_unmeshed_inputs(frame_engine, monkeypatch, tmp_path, manual, mesh):
    import blocks
    engine = frame_engine
    def unexpected(*args, **kwargs):
        raise AssertionError("explicit or unmeshed frame must bypass automatic verification")
    monkeypatch.setattr(engine, "verify_frame", unexpected)
    monkeypatch.setattr(blocks, "room_text", lambda *args: [])
    monkeypatch.setattr(blocks, "survey", lambda *args: None)
    parts = frame_section(engine) if mesh else []
    pack = dict(drawings=[], outlines=[dict(id=0, polygons=[dict(
        outer=[[0, 0], [70, 0], [70, 60], [0, 60]], holes=[])])])
    d = engine.emit(tmp_path, pack, "synthetic.png", "plan", column_sheet().convert("RGB"),
                    [100, 100, 600, 700], 0, parts, manual=manual, unit=.1)
    assert d is not None
    if manual:
        assert d["bbox_px"] == [100, 100, 600, 700]
    else:
        assert d["m_per_px"] == .1 and not d["provisional"]


@pytest.mark.parametrize('extra', ['stairs', 'ruler'])
def test_frame_search_preserves_projections_and_excludes_annotations(frame_engine, extra):
    import numpy as np
    from PIL import ImageDraw
    e=frame_engine
    im=Image.new('L',(1000,850),255); pen=ImageDraw.Draw(im)
    ring=[[100,200],[240,200],[240,140],[300,140],[300,200],
          [600,200],[600,140],[660,140],[660,200],[800,200],[800,650],[100,650]]
    if extra=='ruler':ring=[[100,200],[800,200],[800,650],[100,650]]
    pen.line([tuple(p) for p in ring+[ring[0]]],fill=30,width=6)
    pen.rectangle([370,350,520,500],outline=30,width=5)
    if extra=='ruler':
        for x in range(100,800,70):pen.rectangle([x,708,x+35,718],fill=30)
    box=[100,200,800,650 if extra=='stairs' else 720]
    poly=[[x/10,(650-y)/10] for x,y in ring]
    parts=e.templates([dict(id=0,z=[0,15],polygons=[dict(outer=poly,holes=[])])])
    gray=np.asarray(im);choices,trials=e.register(gray,box,parts)
    b,c,_,review=e.verify_frame(gray,box,parts,choices,trials)
    assert abs(b[1]-(140 if extra=='stairs' else 200))<8
    assert abs(b[3]-650)<8
    assert c[0]['fit']>choices[0]['fit']+.04
    assert review is None
