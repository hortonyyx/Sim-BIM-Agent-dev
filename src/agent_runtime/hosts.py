"""Headless DeepSeek Harness and a portable stdio runner for the same four tools."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import uuid

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import yaml

from src.dsh_runtime.chat_protocol import chat_events
from src.dsh_runtime.launcher import host_environment
from src.dsh_runtime.product import installed_executable
from src.dsh_runtime.profile import make_patch
from src.dsh_runtime.relay import PREFIX, wire_frame
from . import scaffold_protocol as protocol
from src.utils.save_file import save_json as save

ROOT = Path(__file__).resolve().parents[2]
RETRY_DELAYS = (1, 2, 4)
TRANSIENT = (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError,
             protocol.TransientError, ConnectionError, TimeoutError)


def arguments(run):
    return ["-B", "-X", "utf8", "-m", "scripts.tool_scripts.scaffold_mcp", "serve", "--run", str(run)]


class Conversation:
    """The journal owns the upstream history, including unmodified image data."""
    def __init__(self, run, config, system, task, tools, delivery, review=None):
        self.run, self.config = run, config
        self.tools, self.delivery = tools, delivery
        self.directory = run / "history"
        self.directory.mkdir(exist_ok=True)
        path = self.directory / "header.json"
        tools = [dict(name=t.name, description=t.description, parameters=t.inputSchema) for t in self.tools]
        if not path.exists():
            save(path, dict(system=system, tools=tools, task=task, session=str(uuid.uuid4())))
        self.header = json.loads(path.read_bytes())
        if self.header["tools"] != tools:
            raise ValueError("工具合同已更改，不能原会话续跑")
        self.history = [{"role": "user", "content": self.header["task"]}]
        self.sequence = 0
        self.pending = []
        self.usage = []
        self.done = False
        self.progress = None
        # 成稿检查属于上层，由调用方传入；运行层不引用建筑层。
        self.review = review if review and review.enabled(run) else None
        for event in sorted(self.directory.glob("turn-*.json")):
            self.apply(json.loads(event.read_bytes()))

    def apply(self, entry):
        self.history.extend(entry["items"])
        self.sequence += 1
        self.pending = entry.get("calls", [])
        self.done = entry.get("done", False)
        if "meter" in entry:
            self.usage.append(entry["meter"])

    def append(self, items, **fields):
        record = dict(items=items, time=time.time(), **fields)
        save(self.directory / f"turn-{self.sequence:012d}.json", record)
        self.apply(record)
        if "meter" in record:
            summary = dict(step=len(self.usage), time=record["time"], meter=record["meter"],
                           tools=[call[1] for call in self.pending])
            with (self.directory / "progress.jsonl").open("a", encoding="utf8") as stream:
                stream.write(json.dumps(summary) + "\n")
        if self.progress:
            self.progress()

    def model_turn(self):
        for attempt in range(len(RETRY_DELAYS) + 1):
            start = time.monotonic()
            try:
                reply = protocol.send(self.config, self.header, self.history)
                items, calls, usage = protocol.unpack(self.config["protocol"], reply)
            except Exception as exc:
                self.append([], meter=dict(input_tokens=None, output_tokens=None, cached_tokens=None,
                                           failed=True, error=type(exc).__name__, attempt=attempt + 1,
                                           seconds=round(time.monotonic() - start, 3)))
                if not isinstance(exc, TRANSIENT) or attempt == len(RETRY_DELAYS):
                    raise
                time.sleep(RETRY_DELAYS[attempt])
                continue
            usage["attempt"] = attempt + 1
            usage["seconds"] = round(time.monotonic() - start, 3)
            return items, calls, usage

    def next_calls(self):
        while not self.pending and not self.done:
            items, calls, usage = self.model_turn()
            if self.review:
                self.review.record_decisions(self.run, items)
            if any(c[1] not in {tool.name for tool in self.tools} for c in calls):
                raise ValueError("模型请求了未开放工具")
            try:
                valid = all(isinstance(json.loads(c[2]), dict) for c in calls)
            except (TypeError, ValueError):
                valid = False
            if not valid:
                errors = [(c[0], "本批未执行。参数必须是完整 JSON 对象，请修正后重试。") for c in calls]
                self.append(items + protocol.results(self.config["protocol"], errors), meter=usage)
                continue
            done = False
            if not calls and (not items or items[-1].get("role") != "user"):
                revision = self.delivery(self.run)
                done = revision["passed"] and any(i.get("role") == "assistant" and i.get("content") for i in items)
                if self.review:
                    job=self.review.load(self.run/'job.json',{})
                    if revision['passed'] and not job.get('fast') and not (self.run/'inspection/batches'/f"{revision['rev']:08d}"/'result.json').exists():
                        self.review.inspect(self.run,self.config,revision,self.progress)
                    done = done and not self.review.pending(self.run)
                    incomplete=[r for r in revision.get('patch_notices',[]) if '已跳过' not in r.get('原因','')]
                    if incomplete:done=False
                if not done:
                    reason = revision.get("feedback", {}).get("必须改") or [
                        "请复核并用文字交稿" if revision["passed"] else "尚未提交本次声明"]
                    if self.review and revision["passed"]:
                        reason = incomplete or self.review.pending(self.run) or reason
                    if self.review and revision['passed'] and self.review.pending(self.run):
                        rows=self.review.pending(self.run)
                        content=protocol.content_blocks(self.config['protocol'],self.review.review_content(self.run,dict(issues=rows,unclear=[])))
                        items.append({'role':'user','content':content})
                    else:items.append({"role": "user", "content": "未交付，继续处理后再交稿。" + json.dumps(reason, ensure_ascii=False)})
            self.append(items, calls=calls, meter=usage, done=done)
        return self.pending

    def finish_tools(self, outputs):
        if len(outputs) != len(self.pending):
            raise ValueError("工具回执不完整")
        done = False
        if self.review:
            outputs, done = self.review.finish_tools(self, outputs)
        pairs = [(c[0], result) for c, result in zip(self.pending, outputs, strict=True)]
        self.append(protocol.results(self.config["protocol"], pairs), done=done)


def dsh_profile(url, model, run):
    overlay = yaml.safe_load(make_patch(url, model, display_name="Custom model API"))
    overlay.append({"insert": [{"id": "sim-bim-domain", "name": "@deepseek-ai/dsh-mcp-client",
        "config": {"serverName": "sim_bim", "transport": "stdio", "command": sys.executable,
                   "cwd": str(ROOT), "args": arguments(run), "failOnStartupError": True,
                   "toolCallTimeoutMs": 2147483647}}]})
    return yaml.safe_dump(overlay, allow_unicode=True, sort_keys=False)


class Relay(BaseHTTPRequestHandler):
    """DSH executes tools only. No provider credentials or native system prompts cross this boundary."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/responses" or not secrets.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + self.server.nonce):
            self.send_error(403)
            return
        if self.server.error:
            self.send_error(502)
            return
        try:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            packet = self.exchange(data)
        except Exception as exc:
            self.server.error = exc
            self.send_error(502)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(packet)))
        self.end_headers()
        self.wfile.write(packet)

    def exchange(self, data):
        server = self.server
        session = server.conversation
        expected = sorted(PREFIX + t.name for t in session.tools)
        if sorted(t["name"] for t in data["tools"]) != expected:
            raise ValueError("DSH 工具清单不匹配")
        if server.waiting:
            outputs = {i["call_id"]: i["output"] for i in data["input"]
                       if i.get("type") == "function_call_output"}
            session.finish_tools([outputs[i] for i in server.waiting])
            server.waiting = []
        calls = session.next_calls()
        functions = []
        for _, name, args in calls:
            ident = "call_" + uuid.uuid4().hex
            server.waiting.append(ident)
            functions.append({"id": ident, "type": "function", "function": {"name": PREFIX + name, "arguments": args}})
        msg = {"role": "assistant", "tool_calls": functions, "content": None if calls else "已完成"}
        reply = {"choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}]}
        return b"".join(wire_frame(name, json.loads(body)) for name, body in
                        chat_events(reply, session.config["model"], session.sequence))


def dsh(session):
    run = session.run
    exe = installed_executable(session.config.get("dsh_executable"))
    cli = exe.parent / "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
    directory = run / "dsh" / uuid.uuid4().hex
    with HTTPServer(("127.0.0.1", 0), Relay) as server:
        server.nonce = secrets.token_urlsafe()
        server.conversation, server.waiting, server.error = session, [], None
        url = f"http://127.0.0.1:{server.server_port}"
        env, cwd = host_environment(run, directory, server.nonce, url)
        env["SIM_BIM_RUN"] = str(run)
        profile = directory / "profile.yml"
        profile.write_text(dsh_profile(url, session.config["model"], run), encoding="utf8")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run([exe, "--expose-internals", cli, "--profile", "headless",
                                     "--patch", profile, "--json", "-"], cwd=cwd, env=env,
                                    input=b"Sim-BIM", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        finally:
            server.shutdown()
            thread.join()
        if server.error:
            raise server.error
        if result.returncode or not session.done:
            raise RuntimeError("DSH 中断，请检查安装或 resume")


async def stdio(session):
    params = StdioServerParameters(command=sys.executable, args=arguments(session.run), cwd=ROOT,
                                   env={"PYTHONUTF8": "1", "PYTHONPATH": os.environ.get('PYTHONPATH',str(ROOT))})
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        if (await client.list_tools()).tools != session.tools:
            raise ValueError("MCP 工具清单不匹配")
        while calls := await asyncio.to_thread(session.next_calls):
            outputs = []
            for _, name, args in calls:
                response = await client.call_tool(name, json.loads(args))
                outputs.append([{"type": "input_text", "text": p.text} if p.type == "text" else
                                {"type": "input_image", "image_url": f"data:{p.mimeType};base64,{p.data}"}
                                for p in response.content])
            await asyncio.to_thread(session.finish_tools, outputs)


def start(session):
    if session.done:
        return
    if session.config.get("host", "dsh") == "dsh":
        dsh(session)
    else:
        asyncio.run(stdio(session))
