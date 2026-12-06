"""Bound old tool text without changing canonical run history or call identities."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from src.agent_runtime.estimation import approximate_text_tokens

NAME = 'read_context_result'
REVISION = 'dsh-context-results-v1'
MARKER = '{"archived_tool_text":'
# One checkpoint removes a group of *old* receipts together. Avoid changing
# an earlier prefix for every new call. The newest two replies stay exact.
TRIGGER = 60000
RETAIN = 12000
MIN_LENGTH = 3000
PAGE = 12000
PROTECTED = {'inputs', 'delegate_workers', 'read_worker', 'worker_state'}


def spec():
    return {
        'name': NAME,
        'description': 'Reopen a saved earlier tool text by its exact sha256. '
                       'Offsets are characters. This reads prior evidence only, not current state.',
        'inputSchema': {
            'type': 'object', 'additionalProperties': False, 'required': ['sha256'],
            'properties': {
                'sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
                'offset': {'type': 'integer', 'minimum': 0},
            },
        },
    }


def chat_tool():
    s = spec()
    return {'type': 'function', 'function': {
        'name': NAME, 'description': s['description'], 'parameters': s['inputSchema'],
    }}


def _blocks(item):
    value = item.get('output')
    if isinstance(value, str):
        yield 0, item, 'output'
    elif isinstance(value, list):
        for index, block in enumerate(value):
            if block.get('type') == 'input_text' and isinstance(block.get('text'), str):
                yield index, block, 'text'


def _identity(text):
    return sha256(text.encode()).hexdigest()


def _reference(name, call, index, text, key):
    return json.dumps({'archived_tool_text': {
        'tool': name, 'call_id': call, 'part': index, 'characters': len(text),
        'error_receipt': text.lstrip().startswith('Error:'),
        'sha256': key, 'read': {'tool': NAME, 'arguments': {'sha256': key}},
        'notice': 'Partial excerpt only. Reopen for exact facts. Older state may have changed.',
        'start': text[:420], 'end': text[-160:],
    }}, ensure_ascii=False, separators=(',', ':'))


class ResultHistory:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._estimates = {}

    def _load(self, key):
        if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key):
            raise ValueError('Invalid archived text digest')
        path = self.directory / key
        if not path.is_file() or path.is_symlink():
            raise ValueError('Unknown archived text digest')
        data = path.read_bytes()
        if sha256(data).hexdigest() != key:
            raise ValueError('Archived text digest mismatch')
        return data.decode()

    def read(self, arguments):
        import jsonschema
        jsonschema.validate(arguments, spec()['inputSchema'])
        text = self._load(arguments['sha256'])
        offset = arguments.get('offset', 0)
        if offset >= len(text):
            raise ValueError('Offset outside saved text')
        stop = min(offset + PAGE, len(text))
        return {'sha256': arguments['sha256'], 'offset': offset, 'characters': len(text),
                'text': text[offset:stop], 'next_offset': stop if stop < len(text) else None}

    def project(self, items, *, image_evictions=()):
        """Mutate the outgoing copy only. Checkpoints are deterministic on replay."""
        calls = {}
        groups = []
        in_reply = False
        for item in items:
            if item.get('type') == 'function_call':
                calls[item['call_id']] = item['name']
                in_reply = False
            if item.get('type') != 'function_call_output':
                continue
            if not in_reply:
                groups.append([])
                in_reply = True
            call = item['call_id']
            name = calls.get(call)
            if not name or name in PROTECTED:
                continue
            for index, obj, field in _blocks(item):
                text = obj[field]
                if len(text) < MIN_LENGTH or text.lstrip().startswith(MARKER):
                    continue
                key = _identity(text)
                if key not in self._estimates:
                    self._estimates[key] = approximate_text_tokens(text)
                groups[-1].append((obj, field, name, call, index, key, self._estimates[key]))
        active = cutoff = 0
        costs = [sum(r[-1] for r in group) for group in groups]
        for i, cost in enumerate(costs):
            active += cost
            # Prefer a point where image eviction has already changed the
            # prefix. Text-only sessions also have a high-water mark.
            if active > TRIGGER or i in image_evictions:
                while cutoff < i - 1 and active > RETAIN:
                    active -= costs[cutoff]
                    cutoff += 1
        count = removed = 0
        for group in groups[:cutoff]:
            for obj, field, name, call, index, key, _ in group:
                text = obj[field]
                self.directory.mkdir(parents=True, exist_ok=True)
                path = self.directory / key
                if not path.exists():
                    tmp = path.with_suffix('.tmp')
                    tmp.write_bytes(text.encode())
                    tmp.replace(path)
                elif self._load(key) != text:
                    raise ValueError('Earlier tool text changed')
                obj[field] = _reference(name, call, index, text, key)
                count += 1
                removed += len(text) - len(obj[field])
        return {'archived_parts': count, 'characters_saved': removed, 'cutoff_batches': cutoff}

    def restore(self, items):
        calls = {}
        for item in items:
            if item.get('type') == 'function_call':
                calls[item['call_id']] = item['name']
            elif item.get('type') == 'function_call_output':
                call = item['call_id']
                for index, obj, field in _blocks(item):
                    current = obj[field]
                    if not current.startswith(MARKER):
                        continue
                    try:
                        info = json.loads(current)['archived_tool_text']
                    except (ValueError, KeyError):
                        continue
                    if not isinstance(info, dict) or (info.get('call_id'), info.get('part'), info.get('tool')) != (
                            call, index, calls.get(call)):
                        continue
                    key = info.get('sha256')
                    text = self._load(key)
                    if current != _reference(calls[call], call, index, text, key):
                        raise ValueError('Archived tool reference changed')
                    obj[field] = text
