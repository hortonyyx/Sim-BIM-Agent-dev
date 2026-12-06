"""Lower explicit compact changes to the ordinary, audited parametric patch list.

No plan access or implicit geometry choices. The existing patch engine still
checks every target, applies changes in order on its private copy and records
expanded indices for any failed-operation retry.
"""
from __future__ import annotations

import json
import re

_MAX_OPERATIONS = 1000
_MAX_INPUT_BYTES = 1024 * 1024
_MAX_OUTPUT_BYTES = 4 * _MAX_INPUT_BYTES
_ARRAY = re.compile(
    r"/(?:instances|repeats|continuous_spaces|separated_spaces|connections|core_connections|"
    r"assumptions|unresolved|templates/[^/]+/(?:spaces|doors|window_rows|opening_rows))"
)


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _path(value):
    if not isinstance(value, str) or (value and not value.startswith("/")) or re.search(r"~(?![01])", value):
        raise ValueError("use JSON Pointer paths starting with /, or an empty path for the batch prefix")
    return value


def _changes(row, prefix):
    if not isinstance(row, list) or not 2 <= len(row) <= 4:
        raise ValueError("expected [op,path,...] change")
    op, target, *args = row
    path = prefix + _path(target)
    if not path:
        raise ValueError("batch cannot replace the root")
    if op in ("add", "replace") and len(args) == 2:
        interval = args[1]
        if (not isinstance(interval, list) or len(interval) != 2
                or any(type(n) is not int for n in interval)
                or not 0 <= interval[0] <= interval[1] or interval[1] - interval[0] >= _MAX_OPERATIONS
                or path.split("/").count("{i}") != 1 or path.count("{i}") != 1):
            raise ValueError("use one {i} path segment and inclusive nonnegative [first,last] indices")
        for index in range(interval[0], interval[1] + 1):
            yield {"op": op, "path": path.replace("{i}", str(index)), "value": args[0]}
        return
    if "{i}" in path:
        raise ValueError("a {i} path needs add or replace with an inclusive [first,last] range")
    if op in ("add", "replace") and len(args) == 1:
        yield {"op": op, "path": path, "value": args[0]}
    elif op == "copy" and len(args) == 1:
        yield {"op": op, "path": path, "from": _path(args[0])}
    elif op == "remove" and len(args) <= 1:
        if args:
            parent, _, key = path.rpartition("/")
            if (not _ARRAY.fullmatch(parent) or not re.fullmatch(r"0|[1-9][0-9]*", key)
                    or type(args[0]) is not int or not 1 <= args[0] <= _MAX_OPERATIONS):
                raise ValueError("counted remove needs an array index and a positive count up to 1000")
        for _ in range(args[0] if args else 1):
            yield {"op": op, "path": path}
    elif op == "append" and len(args) == 1:
        if not _ARRAY.fullmatch(path) or not isinstance(args[0], list) or not args[0]:
            raise ValueError("append needs a plan or template array path and a nonempty list")
        for value in args[0]:
            yield {"op": "add", "path": path + "/-", "value": value}
    else:
        raise ValueError("expected add/replace with value, remove [count], copy with absolute source, or append with list")


def _batch(group):
    if set(group) - {"op", "at", "changes", "reason", "source_refs"}:
        raise ValueError("unexpected batch member")
    prefix = _path(group.get("at", ""))
    reason, refs, changes = group.get("reason"), group.get("source_refs"), group.get("changes")
    if (not isinstance(reason, str) or not reason.strip() or not isinstance(refs, list) or not refs
            or any(not isinstance(ref, str) or not ref.strip() for ref in refs)):
        raise ValueError("batch needs a nonblank reason and nonempty source_refs")
    if not isinstance(changes, list) or not 1 <= len(changes) <= _MAX_OPERATIONS:
        raise ValueError("batch needs 1 to 1000 changes")
    for index, row in enumerate(changes):
        try:
            for change in _changes(row, prefix):
                yield {**change, "reason": reason, "source_refs": refs}
        except ValueError as error:
            raise ValueError(f"changes[{index}]: {error}") from error


def expand_batch_operations(operations):
    """Expand mixed lists before applying; leave legacy arrays and retry errors alone."""
    def grouped(item):
        return isinstance(item, dict) and item.get("op") == "batch"

    if not isinstance(operations, list) or not any(map(grouped, operations)):
        return operations
    if len(operations) > _MAX_OPERATIONS or _size(operations) > _MAX_INPUT_BYTES:
        raise ValueError("compact input exceeds 1000 operations or 1 MiB")
    result = []
    size = 2
    for index, item in enumerate(operations):
        try:
            for operation in (_batch(item) if grouped(item) else (item,)):
                if len(result) >= _MAX_OPERATIONS:
                    raise ValueError("expanded batch exceeds 1000 operations")
                size += _size(operation) + (2 if result else 0)
                if size > _MAX_OUTPUT_BYTES:
                    raise ValueError("expanded batch exceeds 4 MiB")
                result.append(operation)
        except ValueError as error:
            raise ValueError(f"operations[{index}]: {error}") from error
    return result
