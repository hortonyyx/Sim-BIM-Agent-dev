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
_INDEX = r"(?:0|[1-9][0-9]*)"
# Keep counted removal and append on known variable-length collections. In
# particular, footprint can be an object, and endpoints/rect/z have fixed arity.
_ARRAY = re.compile(
    r"/(?:instances|repeats|continuous_spaces|separated_spaces|connections|core_connections|"
    r"assumptions|unresolved|enclosure_declaration/(?:spaces|boundaries)|"
    rf"instances/{_INDEX}/spanning_space_ids|repeats/{_INDEX}/(?:spanning_space_ids|exclude_ids)|"
    rf"(?:continuous_spaces|core_connections)/{_INDEX}/(?:instance_ids|repeat_ids)|"
    rf"templates/[^/]+/(?:spaces(?:/{_INDEX}/holes)?|doors|(?:window_rows|opening_rows)(?:/{_INDEX}/spans)?))"
)


class BatchExpansionError(ValueError):
    """Identify a malformed row in the compact input before any expansion is applied."""

    def __init__(self, error, operation_index, change_index=None):
        at = f"operations[{operation_index}]"
        if change_index is not None:
            at += f": changes[{change_index}]"
        super().__init__(f"{at}: {error}")
        self.operation_index, self.change_index = operation_index, change_index
        self.details = {"kind": "parametric_batch_expansion", "operation_index": operation_index,
                        "change_index": change_index, "index_base": 0, "applied": False}


class _LimitError(ValueError):
    """An over-limit batch must be split, never saved for local replay."""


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
                or not 0 <= interval[0] <= interval[1]):
            raise ValueError("use one {i} path segment and inclusive nonnegative [first,last] indices")
        if interval[1] - interval[0] >= _MAX_OPERATIONS:
            raise _LimitError("range exceeds 1000 operations")
        if path.split("/").count("{i}") != 1 or path.count("{i}") != 1:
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
            if type(args[0]) is int and args[0] > _MAX_OPERATIONS:
                raise _LimitError("counted remove exceeds 1000 operations")
            if (not _ARRAY.fullmatch(parent) or not re.fullmatch(_INDEX, key)
                    or type(args[0]) is not int or args[0] < 1):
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


def _batch(group, operation_index):
    if set(group) - {"op", "at", "changes", "reason", "source_refs"}:
        raise ValueError("unexpected batch member")
    prefix = _path(group.get("at", ""))
    reason, refs, changes = group.get("reason"), group.get("source_refs"), group.get("changes")
    if (not isinstance(reason, str) or not reason.strip() or not isinstance(refs, list) or not refs
            or any(not isinstance(ref, str) or not ref.strip() for ref in refs)):
        raise ValueError("batch needs a nonblank reason and nonempty source_refs")
    if isinstance(changes, list) and len(changes) > _MAX_OPERATIONS:
        raise _LimitError("batch exceeds 1000 changes")
    if not isinstance(changes, list) or not changes:
        raise ValueError("batch needs 1 to 1000 changes")
    for index, row in enumerate(changes):
        try:
            for change in _changes(row, prefix):
                yield {**change, "reason": reason, "source_refs": refs}
        except _LimitError as error:
            raise _LimitError(f"changes[{index}]: {error}") from error
        except ValueError as error:
            raise BatchExpansionError(error, operation_index, index) from error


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
            for operation in (_batch(item, index) if grouped(item) else (item,)):
                if len(result) >= _MAX_OPERATIONS:
                    raise _LimitError("expanded batch exceeds 1000 operations")
                size += _size(operation) + (2 if result else 0)
                if size > _MAX_OUTPUT_BYTES:
                    raise _LimitError("expanded batch exceeds 4 MiB")
                result.append(operation)
        except _LimitError as error:
            raise ValueError(f"operations[{index}]: {error}") from error
        except BatchExpansionError:
            raise
        except ValueError as error:
            raise BatchExpansionError(error, index) from error
    return result


def copy_collision_hints(value, operations, index):
    """Preview name collisions only. Do not execute later edits or assume replacement."""
    names = set(value["templates"])
    conflicts = []
    for i in range(index, len(operations)):
        item = operations[i]
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            break
        path = item["path"]
        if path == "/templates":
            break  # The rest of the namespace depends on a whole-collection edit.
        if not re.fullmatch(r"/templates/[^/]+", path):
            continue
        key = path.split("/")[-1].replace("~1", "/").replace("~0", "~")
        op = item.get("op")
        if op == "copy" and key in names:
            conflicts.append({"index": i, "path": path, "from": item.get("from")})
            if len(conflicts) == 12:
                break
        if op == "remove":
            names.discard(key)
        elif op in ("add", "copy", "replace"):
            names.add(key)
    return {"copy_target_conflicts": conflicts, "suggestion":
            "Copy creates a NEW template. Check the listed targets together. Use new names or edit "
            "existing templates directly. Only if full replacement is intended, insert an explicit "
            "remove before each conflicting copy in one retry. Check source and instance references. "
            "Indices refer to expanded operations. This name preview does not validate later edits."}
