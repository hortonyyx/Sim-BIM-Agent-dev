"""Independent streamed questions, durable answers and a shared adaptive window."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import re
from statistics import median
import time
from types import SimpleNamespace
import uuid

import httpx

from . import scaffold_protocol as protocol
from .hosts import TRANSIENT, save


class Questions:
    def load_answers(self):
        answers = {}
        for path in (self.directory / "answers").glob("*.json"):
            try:
                row = json.loads(path.read_bytes())
                if not isinstance(row, dict):
                    raise ValueError
            except (OSError, ValueError):
                # Keep the original bytes for next to reject and re-ask. A bad
                # receipt must not prevent the product from reaching next.
                row = dict(error="InvalidAnswer", seconds=None)
            answers[path.stem] = row
        return answers

    def __init__(self, run, config, progress=None, *, directory=None):
        self.run, self.config, self.progress = Path(run).resolve(), config, progress
        self.directory = (self.run / directory).resolve() if directory else self.run / "read"
        if not self.directory.is_relative_to(self.run):
            raise ValueError("答卷目录越界")
        for name in ("answers", "calls"):
            (self.directory / name).mkdir(parents=True, exist_ok=True)
        self.rounds = []
        for path in sorted((self.directory / "calls").glob("*.json")):
            row = json.loads(path.read_bytes())
            if row.pop("pending", False):
                row.update(failed=True, error="Interrupted", seconds=None)
                save(path, row)
            self.rounds.append(row)
        self.target = config.get("question_concurrency", 48)
        if type(self.target) is not int or self.target < 1:
            raise ValueError("读图并发数须为正整数")
        self.limit, self.active, self.successes, self.cooldown = self.target, 0, 0, 0
        self.answers = self.load_answers()
        self.answered = self.total = len(self.answers)
        self.failed = sum(r.get("error") is not None for r in self.answers.values())

    def report(self):
        if self.progress:
            self.progress()

    def counts(self):
        items = {ident: dict(seconds=a.get("seconds"), error=a.get("error"), retries=0, hedges=0)
                 for ident, a in self.answers.items()}
        for row in self.rounds:
            item = items.setdefault(row["question"], dict(seconds=None, retries=0, hedges=0))
            item["retries"] += bool(row["retry"])
            item["hedges"] += row["replica"] == 1 and row["attempt"] == 1
        return dict(answered=self.answered, total=self.total, failed=self.failed,
                    concurrency=self.limit, retries=sum(bool(r["retry"]) for r in self.rounds),
                    hedges=sum(r["replica"] == 1 and r["attempt"] == 1 for r in self.rounds), items=items)

    def path(self, question):
        ident = question["id"]
        if (not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", ident)
                or Path(ident).is_reserved()):
            raise ValueError("读图题号无效")
        path = self.directory / "answers" / (ident + ".json")
        if not path.resolve().is_relative_to(self.directory):
            raise ValueError("答卷路径越界")
        return path

    def content(self, question):
        images = []
        for name in question.get("images", []):
            path = (self.run / name).resolve(strict=True)
            if Path(name).is_absolute() or not path.is_relative_to(self.run):
                raise ValueError("读图图片越界")
            mime = {".jpg":"image/jpeg", ".jpeg":"image/jpeg", ".png":"image/png", ".webp":"image/webp"}.get(path.suffix.lower())
            if mime is None:
                raise ValueError("读图图片格式无效")
            images.append((name, SimpleNamespace(mimeType=mime, data=base64.b64encode(path.read_bytes()).decode())))
        return protocol.user_content(self.config["protocol"], question["text"], images)

    async def acquire(self):
        async with self.condition:
            while True:
                delay = self.cooldown - time.monotonic()
                if delay <= 0 and self.active < self.limit:
                    self.active += 1
                    return
                try:
                    await asyncio.wait_for(self.condition.wait(), max(.001, delay) if delay > 0 else None)
                except TimeoutError:
                    pass

    async def release(self, error):
        async with self.condition:
            self.active -= 1
            now = time.monotonic()
            if (isinstance(error, protocol.TransientError) and error.status is not None
                    and (error.status == 429 or 500 <= error.status < 600)):
                # One multiplicative decrease per overload wave, including replies already in flight.
                if now >= self.cooldown:
                    self.limit = max(1, self.limit // 2)
                self.cooldown = max(self.cooldown, now + max(error.retry_after, .1))
                self.successes = 0
            elif error is None and now >= self.cooldown:
                self.successes += 1
                if self.successes >= self.limit:
                    self.limit = min(self.target, self.limit + 1)
                    self.successes = 0
            self.condition.notify_all()

    async def request(self, question, content, replica, started):
        delays = self.config.get("question_retry_delays", (1, 2, 4))
        config = dict(self.config)
        if question.get("max_tokens") is not None:
            config["max_tokens"] = question["max_tokens"]
        header = dict(system="按题目回答，只输出答卷。", tools=[], session=str(uuid.uuid4()))
        original, truncated, light = config, 0, False
        for attempt in range(len(delays) + 1):
            await self.acquire()
            begin = time.monotonic()
            started[replica] = begin
            row = dict(source="questions", question=question["id"], replica=replica, attempt=attempt + 1,
                       retry=attempt > 0, input_tokens=None, output_tokens=None, cached_tokens=None,
                       seconds=0, pending=True, time=time.time())
            if light:
                row["thinking"] = False
            path = self.directory / "calls" / (uuid.uuid4().hex + ".json")
            self.rounds.append(row)
            error, result = None, None
            try:
                save(path, row)
                self.report()
                reply = await protocol.async_send(config, header, [{"role": "user", "content": content}],
                                                  client=self.client, credentials=self.credentials)
                text, meter = protocol.answer(config["protocol"], reply)
                row.update(meter)
                result = dict(text=text, usage=meter, error=None)
            except asyncio.CancelledError as exc:
                error = exc
                row.update(cancelled=True)
                raise
            except Exception as exc:
                error = exc
                row.update(getattr(exc, "usage", {}))
                # Never persist upstream text, URLs, headers or exception messages.
                row.update(failed=True, error=type(exc).__name__)
            finally:
                row.pop("pending", None)
                row["seconds"] = round(time.monotonic() - begin, 3)
                await self.release(error)
                save(path, row)
                self.report()
            if result is not None:
                return result, row["seconds"]
            retryable = isinstance(error, (*TRANSIENT, json.JSONDecodeError))
            if getattr(error, "truncated", False):
                # Asked the same way again, the model would think its way to the same limit.
                truncated += 1
                if truncated == 1 and attempt < len(delays):
                    config, light = dict(original, effort="none"), True
                    continue
                retryable = False
            elif light and not retryable and attempt < len(delays):
                # This endpoint cannot switch thinking off.
                config, light = original, False
                continue
            if not retryable or attempt == len(delays):
                return dict(text="", usage={k: None for k in ("input_tokens", "output_tokens", "cached_tokens")},
                            error=type(error).__name__), None
            await asyncio.sleep(max(delays[attempt], getattr(error, "retry_after", 0)))

    async def question(self, question):
        path = self.path(question)
        if path.exists():
            return
        begin, started, tasks = time.monotonic(), {}, []
        signature = (len(question.get("images", [])), question.get("max_tokens"))
        try:
            try:
                content = self.content(question)
            except (ValueError, OSError) as exc:
                result = dict(text="", usage={}, seconds=round(time.monotonic() - begin, 3), error=type(exc).__name__)
                save(path, result)
                self.answers[question["id"]] = result
                self.answered += 1
                self.failed += 1
                self.batch_answered += 1
                self.report()
                return
            tasks.append(asyncio.create_task(self.request(question, content, 0, started)))
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(pending, timeout=.1, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    result, seconds = task.result()
                    if result["error"] is None:
                        result["seconds"] = round(time.monotonic() - begin, 3)
                        save(path, result)
                        self.answers[question["id"]] = result
                        self.samples.setdefault(signature, []).append(seconds)
                        self.answered += 1
                        self.batch_answered += 1
                        self.report()
                        return
                samples = self.samples.get(signature, [])
                elapsed = time.monotonic() - started.get(0, time.monotonic())
                if (pending and len(tasks) == 1 and self.batch_answered >= self.batch_total * .6 and samples
                        and elapsed > max(self.config.get("question_hedge_after", 30),
                                          median(samples) * self.config.get("question_hedge_factor", 3))):
                    tasks.append(asyncio.create_task(self.request(question, content, 1, started)))
                    pending.add(tasks[-1])
            result["seconds"] = round(time.monotonic() - begin, 3)
            save(path, result)
            self.answers[question["id"]] = result
            self.failed += 1
            self.answered += 1
            self.batch_answered += 1
            self.report()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def batch(self, questions):
        paths = [self.path(q) for q in questions]
        if len(set(paths)) != len(paths):
            raise ValueError("读图题号重复")
        # Existing error records are also answers: only the engine decides to re-ask, with a new ID.
        self.answers = self.load_answers()
        saved = list(self.answers.values())
        self.answered = len(saved)
        self.failed = sum(r.get("error") is not None for r in saved)
        missing = [q for q, p in zip(questions, paths) if not p.exists()]
        self.total = len(saved) + len(missing)
        self.batch_total, self.batch_answered = len(missing), 0
        self.samples, self.condition = {}, asyncio.Condition()
        self.report()
        if not missing:
            return
        self.credentials = await asyncio.to_thread(protocol.connection, self.config)
        timeout = httpx.Timeout(self.config.get("request_timeout", 180), connect=30)
        limits = httpx.Limits(max_connections=self.target, max_keepalive_connections=self.target)
        try:
            async with httpx.AsyncClient(timeout=timeout, limits=limits, trust_env=False, follow_redirects=False) as client:
                self.client = client
                tasks = [asyncio.create_task(self.question(q)) for q in missing]
                try:
                    await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self.credentials = None

    def ask(self, questions):
        asyncio.run(self.batch(questions))
