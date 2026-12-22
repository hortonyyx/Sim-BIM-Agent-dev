"""Stateless upstream calls. Keep original assistant blocks (including reasoning)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from src.dsh_runtime.relay import assembled, collect_item, provider_events
from src.workbench.custom_connections import base_url

SUFFIX = {"responses": "/responses", "messages": "/messages", "chat": "/chat/completions"}


class TransientError(RuntimeError):
    """Retryable upstream failure, without request headers or body."""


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
    from src.workbench.custom_connections import custom_connection
    entry = custom_connection(provider)
    if entry["revision"] != config["connection_revision"]:
        raise ValueError("连接已变，请重新选择")
    return base_url(entry["base_url"]), entry["api_key"]


def request(config, header, history):
    protocol, effort = config["protocol"], config.get("effort")
    system, tools = header["system"], header["tools"]
    data = {"model": config["model"]}
    if protocol == "responses":
        functions = [dict(type="function", strict=False, **tool) for tool in tools]
        data.update(instructions=system, input=history, tools=functions, store=False,
                    stream=True, include=["reasoning.encrypted_content"])
        if config.get("provider") == "chatgpt-subscription":
            data["tools"] = [{"type": "namespace", "name": "runtime", "description": "Sim-BIM", "tools": functions}]
        if effort:
            data["reasoning"] = {"effort": effort}
    elif protocol == "messages":
        data.update(system=system, messages=history, max_tokens=config["max_tokens"],
                    tools=[{"name": f["name"], "description": f["description"],
                            "input_schema": f["parameters"]} for f in tools])
        if effort:
            data.update(thinking={"type": "adaptive"}, output_config={"effort": effort})
    else:
        data.update(messages=[{"role": "system", "content": system}, *history],
                    tools=[{"type": "function", "function": tool} for tool in tools])
        if effort:
            data["reasoning_effort"] = effort
    return data


def send(config, header, history):
    url, key = connection(config)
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
    with httpx.Client(timeout=httpx.Timeout(None, connect=30), trust_env=False, follow_redirects=False) as client:
        response = client.post(url, headers=headers, json=body)
    if response.status_code in (408, 429) or 500 <= response.status_code < 600:
        raise TransientError(f"模型接口 HTTP {response.status_code}")
    if not response.is_success:
        raise RuntimeError(f"模型接口 HTTP {response.status_code}")
    if key and key.encode() in response.content:
        raise RuntimeError("接口回显了凭据，已丢弃响应")
    if protocol == "responses" and "text/event-stream" in response.headers.get("content-type", ""):
        done = {}
        for _, data in provider_events(response.iter_lines()):
            if data == "[DONE]":
                break
            event = json.loads(data)
            if event["type"] == "response.output_item.done":
                collect_item(done, event)
            elif event["type"] == "response.completed":
                return assembled(event["response"], done)
            elif event["type"] == "response.incomplete":
                return event["response"]
        raise TransientError("Responses 流未完成，可 resume")
    return response.json()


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
