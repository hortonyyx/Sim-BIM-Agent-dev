"""Stateless upstream calls. Keep original assistant blocks (including reasoning)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
from pathlib import Path

import httpx

from src.dsh_runtime.relay import assembled, collect_item, provider_events
from src.workbench.custom_connections import base_url

SUFFIX = {"responses": "/responses", "messages": "/messages", "chat": "/chat/completions"}


class TransientError(RuntimeError):
    """Retryable upstream failure, without request headers or body."""

    truncated = False

    def __init__(self, message, *, status=None, retry_after=0):
        super().__init__(message)
        self.status, self.retry_after = status, retry_after


def user_content(protocol, text, images):
    if not images:
        return text
    parts = [{"type": "input_text", "text": text}]
    for label, image in images:
        parts.extend([{"type": "input_text", "text": label},
                      {"type": "input_image", "image_url": f"data:{image.mimeType};base64,{image.data}"}])
    return content_blocks(protocol, parts)


def content_blocks(protocol, parts):
    if protocol == "responses":
        return parts
    blocks = []
    for part in parts:
        if part["type"] == "input_text":
            blocks.append({"type": "text", "text": part["text"]})
        elif protocol == "chat":
            blocks.append({"type": "image_url", "image_url": {"url": part["image_url"]}})
        else:
            mime, data = part["image_url"].split(";base64,", 1)
            blocks.append({"type": "image", "source": {"type": "base64",
                           "media_type": mime.removeprefix("data:"), "data": data}})
    return blocks


def connection(config):
    provider = config.get("provider")
    if not provider:
        key = Path(config["key_file"]).read_text(encoding="utf-8-sig").strip()
        if not key or not key.isascii() or not key.isprintable():
            raise ValueError("密钥文件应为一行密钥")
        return base_url(config["url"]), key
    if provider == "chatgpt-subscription":
        from .openai_subscription import SubscriptionCredentials
        from .responses import ENDPOINT
        return ENDPOINT, asyncio.run(SubscriptionCredentials().get_access_token())
    if provider == "deepseek":
        from src.workbench.connections import official_deepseek_key
        key = official_deepseek_key()
        if not key:
            raise ValueError("连接缺少凭据")
        return "https://api.deepseek.com", key
    from src.workbench.custom_connections import custom_connection, freeze_custom_connection
    try:
        entry = custom_connection(provider, revision=config["connection_revision"])
    except FileNotFoundError:
        # Older scaffold jobs pinned a revision but did not freeze its credentials.
        freeze_custom_connection(provider, expected_revision=config["connection_revision"])
        entry = custom_connection(provider, revision=config["connection_revision"])
    return base_url(entry["base_url"]), entry["api_key"]


def request(config, header, history):
    protocol, effort = config["protocol"], config.get("effort")
    system, tools = header["system"], header["tools"]
    data = {"model": config["model"]}
    if protocol == "responses":
        functions = [dict(type="function", strict=False, **tool) for tool in tools]
        data.update(instructions=system, input=history, tools=functions, store=False,
                    stream=True, include=["reasoning.encrypted_content"])
        if tools and config.get("provider") == "chatgpt-subscription":
            data["tools"] = [{"type": "namespace", "name": "runtime", "description": "Sim-BIM", "tools": functions}]
        if effort:
            data["reasoning"] = {"effort": effort}
    elif protocol == "messages":
        data.update(system=system, messages=history, max_tokens=config["max_tokens"],
                    tools=[{"name": f["name"], "description": f["description"],
                            "input_schema": f["parameters"]} for f in tools])
        if effort == "none":
            data["thinking"] = {"type": "disabled"}
        elif effort:
            data.update(thinking={"type": "adaptive"}, output_config={"effort": effort})
    else:
        data.update(messages=[{"role": "system", "content": system}, *history],
                    tools=[{"type": "function", "function": tool} for tool in tools])
        if effort:
            data["reasoning_effort"] = effort
    if not tools:
        data.pop("tools", None)
    data["stream"] = True
    if protocol == "chat":
        data["stream_options"] = {"include_usage": True}
    allowance = config.get("max_tokens")
    if allowance and config.get("provider") != "chatgpt-subscription":
        field = {"responses": "max_output_tokens", "messages": "max_tokens", "chat": "max_tokens"}[protocol]
        data[config.get("output_token_parameter", field) if protocol == "chat" else field] = allowance
    return data


def send(config, header, history):
    return asyncio.run(async_send(config, header, history))


def retry_after(value):
    try:
        return max(0, float(value))
    except (TypeError, ValueError):
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


class Stream:
    """Assemble native replies, retaining reasoning and tool blocks for Conversation."""
    def __init__(self, protocol):
        self.protocol = protocol
        self.done, self.blocks, self.arguments = {}, {}, {}
        self.message = {"role": "assistant", "content": ""}
        self.usage, self.finish, self.reply = {}, None, None

    def feed(self, data):
        if data == "[DONE]":
            return
        event = json.loads(data)
        kind = event.get("type")
        if kind in {"error", "response.failed"} or event.get("error"):
            error = event.get("error") or event.get("response", {}).get("error") or {}
            status = {"rate_limit_error": 429, "rate_limit_exceeded": 429,
                      "overloaded_error": 529}.get(error.get("type") or error.get("code"))
            raise TransientError("模型流返回错误", status=status,
                                 retry_after=retry_after(error.get("retry_after")))
        if self.protocol == "responses":
            if kind == "response.output_item.done":
                collect_item(self.done, event)
            elif kind in {"response.completed", "response.incomplete"}:
                self.reply = assembled(event["response"], self.done)
        elif self.protocol == "messages":
            if kind == "message_start":
                self.usage.update(event["message"].get("usage") or {})
            elif kind == "content_block_start":
                self.blocks[event["index"]] = event["content_block"]
            elif kind == "content_block_delta":
                index, delta = event["index"], event["delta"]
                if delta["type"] == "input_json_delta":
                    self.arguments[index] = self.arguments.get(index, "") + delta["partial_json"]
                else:
                    field = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}.get(delta["type"])
                    if field:
                        self.blocks[index][field] = self.blocks[index].get(field, "") + delta[field]
            elif kind == "message_delta":
                self.usage.update(event.get("usage") or {})
                self.finish = event["delta"].get("stop_reason", self.finish)
            elif kind == "message_stop":
                for index, args in self.arguments.items():
                    self.blocks[index]["input"] = json.loads(args)
                if self.finish:
                    self.reply = dict(content=[b for _, b in sorted(self.blocks.items())],
                                      usage=self.usage, stop_reason=self.finish)
        else:
            self.usage.update(event.get("usage") or {})
            for choice in event.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                for key, value in (choice.get("delta") or {}).items():
                    if value is None:
                        # Some endpoints send every field in every chunk, null when unused.
                        continue
                    if key == "tool_calls":
                        for part in value:
                            block = self.blocks.setdefault(part["index"], {"type": "function", "function": {}})
                            for k in ("id", "type"):
                                if part.get(k) is not None:
                                    block[k] = part[k]
                            for k, v in part.items():
                                if k not in {"index", "id", "type", "function"}:
                                    block[k] = v
                            for k, v in (part.get("function") or {}).items():
                                block["function"][k] = block["function"].get(k, "") + (v or "")
                    elif isinstance(value, str):
                        self.message[key] = value if key == "role" else self.message.get(key, "") + value
                    else:
                        self.message[key] = value
                self.finish = choice.get("finish_reason") or self.finish

    def result(self):
        if self.protocol == "chat" and self.finish:
            if self.blocks:
                self.message["tool_calls"] = [b for _, b in sorted(self.blocks.items())]
            return dict(choices=[dict(message=self.message, finish_reason=self.finish)], usage=self.usage)
        if self.reply is None:
            raise TransientError("模型流未完成，可 resume")
        return self.reply


async def async_send(config, header, history, *, client=None, credentials=None):
    if client is None:
        # A long session step may stream nothing while the model thinks.
        async with httpx.AsyncClient(timeout=httpx.Timeout(config.get("request_timeout", 600), connect=30),
                                     trust_env=False, follow_redirects=False) as owned:
            return await async_send(config, header, history, client=owned, credentials=credentials)
    url, key = credentials if credentials is not None else await asyncio.to_thread(connection, config)
    protocol = config["protocol"]
    suffix = SUFFIX[protocol]
    if not url.endswith(suffix):
        url += suffix
    headers = {"Authorization": "Bearer " + key} if key else {}
    if protocol == "messages":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if config.get("provider") == "chatgpt-subscription":
        headers["session_id"] = header["session"]
    body = request(config, header, history)
    async with client.stream("POST", url, headers=headers, json=body) as response:
        status = response.status_code
        if status in (408, 429) or 500 <= status < 600:
            raise TransientError(f"模型接口 HTTP {status}", status=status,
                                 retry_after=retry_after(response.headers.get("retry-after")))
        if not response.is_success:
            raise RuntimeError(f"模型接口 HTTP {status}")
        # The subscription endpoint streams without a Content-Type header.
        if "json" not in response.headers.get("content-type", "").lower():
            stream, lines = Stream(protocol), []
            async for line in response.aiter_lines():
                if line:
                    lines.append(line)
                elif lines:
                    ended = False
                    for _, data in provider_events([*lines, ""]):
                        stream.feed(data)
                        ended = data == "[DONE]"
                    lines.clear()
                    if stream.reply is not None or ended:
                        break
            for _, data in provider_events(lines):
                stream.feed(data)
            reply = stream.result()
        else:
            await response.aread()
            reply = response.json()
    if key and key in json.dumps(reply, ensure_ascii=False):
        raise RuntimeError("接口回显了凭据，已丢弃响应")
    return reply


def answer(protocol, reply):
    items, calls, meter = unpack(protocol, reply)
    error = TransientError("读图答卷不完整")
    error.usage = meter
    error.truncated = any(i.get("role") == "user" for i in items)
    if calls or error.truncated:
        raise error
    text = []
    for item in items:
        if item.get("role") != "assistant" and item.get("type") != "message":
            continue
        content = item.get("content") or []
        if isinstance(content, str):
            text.append(content)
        else:
            text.extend(p["text"] for p in content if p["type"] in {"text", "output_text"})
    result = "\n".join(text).strip()
    if not result:
        raise error
    return result, meter


def unpack(protocol, reply):
    usage = reply.get("usage") or {}
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    cached = usage.get("cache_read_input_tokens", usage.get("prompt_cache_hit_tokens", details.get("cached_tokens")))
    inputs = usage.get("input_tokens", usage.get("prompt_tokens"))
    if protocol == "messages" and inputs is not None:
        inputs += (cached or 0) + (usage.get("cache_creation_input_tokens") or 0)
    meter = dict(input_tokens=inputs, output_tokens=usage.get("output_tokens", usage.get("completion_tokens")),
                 cached_tokens=cached)
    calls = []
    if protocol == "responses":
        truncated = reply.get("status") == "incomplete"
        if not truncated and reply.get("status", "completed") != "completed":
            raise ValueError("Responses 未成功")
        items = reply.get("output", [])
        for block in items:
            if block["type"] == "function_call":
                calls.append([block["call_id"], block["name"], block["arguments"]])
    elif protocol == "messages":
        truncated = reply["stop_reason"] == "max_tokens"
        items = [{"role": "assistant", "content": reply["content"]}]
        for block in reply["content"]:
            if block["type"] == "tool_use":
                calls.append([block["id"], block["name"], json.dumps(block["input"], ensure_ascii=False)])
    else:
        choice = reply["choices"][0]
        truncated = choice["finish_reason"] == "length"
        msg = choice["message"]
        items = [msg]
        for c in msg.get("tool_calls") or []:
            calls.append([c["id"], c["function"]["name"], c["function"]["arguments"]])
    if truncated:
        return [{"role": "user", "content": "上次输出截断，未执行。请拆成较小的工具操作。"}], [], meter
    return items, calls, meter


def results(protocol, pairs):
    """Each pair contains a provider call ID and the exact MCP text/image blocks."""
    items, blocks, attachments = [], [], []
    for ident, parts in pairs:
        if isinstance(parts, str):
            parts = [{"type": "input_text", "text": parts}]
        if protocol == "responses":
            items.append({"type": "function_call_output", "call_id": ident, "output": parts})
        elif protocol == "messages":
            content = content_blocks(protocol, parts)
            blocks.append({"type": "tool_result", "tool_use_id": ident, "content": content})
        else:
            text = "\n".join(p["text"] for p in parts if p["type"] == "input_text")
            items.append({"role": "tool", "tool_call_id": ident, "content": text})
            # Standard Chat only permits text on tool messages.
            images = [p for p in parts if p["type"] == "input_image"]
            if images:
                attachments.append({"type": "text", "text": "工具图片 " + ident})
                attachments.extend(content_blocks(protocol, images))
    if blocks or attachments:
        items.append({"role": "user", "content": blocks or attachments})
    return items
