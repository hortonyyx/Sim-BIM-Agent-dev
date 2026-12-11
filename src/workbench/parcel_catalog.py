"""A parcel's reviewed GLBs, unit workspaces, and ranking of independent BIM runs."""
from __future__ import annotations

from collections import defaultdict
import csv
import hashlib
from pathlib import Path
import re
import tempfile
import time

from src.agent.viewer_publication import VIEWER_FILENAME
from src.run_trace.privacy import public_value
from . import runs, storage
from .parcel_history import RegisteredHistory
from .storage import InputError, inside, locked, read_json, resolved_path, save_json


def _fields(record, names):
    return {k: record[k] for k in names if k in record}


def _building_names(root, units):
    table = inside(root, "样本资料/单元总表.csv")
    if not table.is_file():
        return {}
    names = {}
    with table.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            identity = row.get("编号")
            if identity in units:
                names[identity] = {lang: row[column].strip() for lang, column in
                                   (("zh-CN", "中文名称"), ("en", "英文名称")) if row.get(column)}
    return names


def _configuration(draft, case):
    blocks = []
    inputs = []
    for block in draft.get("blocks", []):
        assets = [_fields(a, ("id", "name", "kind", "sha256")) for a in block["assets"]]
        blocks.append({"id": block["id"], "caption": block.get("caption", ""), "assets": assets})
        inputs.extend({**a, "blockId": block["id"], "caption": block.get("caption", "")} for a in assets)
    route_keys = ("provider", "model")
    coordinator = _fields(case, route_keys) or _fields(draft.get("coordinator") or {}, route_keys)
    parameters = _fields(case, ("reasoning_effort", "output_tokens", "context_tokens",
                                "image_history_batches", "max_candidates", "mode", "runtime"))
    if "limits" in case:
        parameters["limits"] = _fields(case["limits"], ("model_calls", "tool_calls", "seconds",
                                                        "tokens", "time_budget_mode"))
    if "worker" in case:
        parameters["worker"] = _fields(case["worker"], ("reasoning_effort", "output_tokens", "context_tokens"))
    edits = draft.get("edits")
    if edits:
        edits = {"instructions": edits.get("instructions", ""), "northAngle": edits.get("northAngle"),
                 "notes": [{"text": n["text"], "targets": [_fields(t, ("kind", "id", "label"))
                            for t in n.get("targets", [])]} for n in edits.get("notes", [])]}
    return {"coordinator": coordinator, "workers": [_fields(w, route_keys) for w in
            case.get("workers", draft.get("workers", []))], "locale": draft.get("locale", "en"),
            "taskBrief": draft.get("taskBrief", ""), "inputs": inputs, "blocks": blocks,
            "thicknessCandidatesMm": draft.get("thicknessCandidatesMm", {}),
            "parameters": parameters, "edits": edits}


def _failure_reason(directory):
    terminal = inside(directory, "production/control/terminal.json")
    if not terminal.is_file():
        return None
    try:
        result = read_json(terminal)
    except (OSError, ValueError):
        return None
    failure = result.get("failure") or {}
    code = failure.get("code", "")
    if code == "wall_budget_reached":
        pair = ("超过运行时限，未交付模型。", "Time limit reached before delivery.")
    elif failure.get("category") == "budget_exhausted":
        pair = ("已达到运行预算，未交付模型。", "Run budget exhausted before delivery.")
    elif "auth" in code:
        pair = ("模型连接验证失败。", "Model authentication failed.")
    elif failure.get("external") or failure.get("category") in ("provider", "provider_error"):
        pair = ("模型服务请求失败。", "The model request failed.")
    elif result.get("status") == "cancelled":
        pair = ("运行已取消。", "Run cancelled.")
    elif failure.get("message"):
        pair = ("建模中断，请查看运行轨迹。", "Modelling stopped. See run activity.")
    else:
        return None
    return dict(zip(("zh-CN", "en"), pair))


def _read_run(directory, details, *, observe_only=False):
    frozen = inside(directory, "input.json")
    status_file = inside(directory, "status.json")
    if not frozen.is_file() or not status_file.is_file():
        return None
    draft = read_json(frozen)
    result = read_json(status_file) if observe_only else runs.status_at(directory)
    status = result["status"]
    viewer = inside(directory, VIEWER_FILENAME)
    parent = draft.get("parentRunId")
    started = frozen.stat().st_mtime_ns
    ended = status_file.stat().st_mtime_ns if status != "running" else None
    node = {"id": directory.name, "parentId": parent, "kind": "edit" if parent else "run",
            "status": status, "startedAt": started / 1e9, "endedAt": ended / 1e9 if ended is not None else None,
            "elapsedSeconds": max(0, ((ended if ended is not None else time.time_ns()) - started) / 1e9),
            "_finishedNs": ended,
            "modelReady": status == "completed" and viewer.is_file() and viewer.stat().st_size > 0}
    if details:
        if result.get("message"):
            node["message"] = public_value(result["message"])
        if status == "failed" and (reason := _failure_reason(directory)):
            node["messageTranslations"] = reason
        case_path = inside(directory, "case.json")
        cases = read_json(case_path)["cases"] if case_path.is_file() else []
        case = next((row for row in cases if row.get("case_id") == directory.name), {})
        node["config"] = public_value(_configuration(draft, case))
        node["domainVersion"] = draft.get("domainVersion", "")
    return node


def _trees(nodes, state):
    """Keep damaged/incomplete lineages visible without adopting an unrelated model."""
    groups = defaultdict(list)
    for node in nodes.values():
        ancestor = node["id"]
        visited = set()
        while nodes[ancestor]["parentId"] in nodes and ancestor not in visited:
            visited.add(ancestor)
            ancestor = nodes[ancestor]["parentId"]
        if ancestor in visited:
            cycle = [ancestor]
            next_id = nodes[ancestor]["parentId"]
            while next_id != ancestor:
                cycle.append(next_id)
                next_id = nodes[next_id]["parentId"]
            ancestor = min(cycle)
        groups[ancestor].append(node)
    order = {identity: i for i, identity in enumerate(state["order"])}
    roots = []
    for identity, branch in groups.items():
        root = nodes[identity]
        eligible = root["modelReady"] and root["parentId"] is None
        chosen = state["adopted"].get(identity, identity)
        usable = {n["id"] for n in branch if n["modelReady"]}
        adopted = (chosen if chosen in usable else identity) if eligible else None
        # Selection is explicit. A newly finished child must never move an existing choice.
        parents = {n["parentId"] for n in branch if n["modelReady"]}
        for n in branch:
            n["representativeEligible"] = bool(eligible and n["modelReady"] and n["kind"] == "edit"
                                               and n["id"] not in parents)
        roots.append({"id": identity, "representativeId": adopted if adopted != identity else None,
                      "nodes": sorted(branch, key=lambda n: (n["id"] != identity, n["id"])),
                      "adoptedId": adopted, "rankable": eligible})
    roots.sort(key=lambda r: (not r["rankable"], order.get(r["id"], len(order)),
                              nodes[r["id"]]["_finishedNs"] if r["rankable"] else 0, r["id"]))
    for node in nodes.values():
        del node["_finishedNs"]
    return roots


class ParcelCatalog:
    def __init__(self, root, *, official=False):
        self.root = resolved_path(Path(root))
        self.official = official
        metadata = inside(self.root, "样本资料/高清建筑清单.json")
        manifest = read_json(metadata)
        selection = read_json(inside(self.root, "筛选清单.json"))
        self._units = {unit["id"]: unit for unit in manifest["models"]}
        retained = selection["retained"]
        if (selection.get("schema") != "sim-bim.kowloon-sample.v1" or
                selection.get("revision") != manifest.get("revision") or
                len(self._units) != len(manifest["models"]) or len(retained) != len(self._units) or
                set(retained) != self._units.keys() or set(retained).intersection(selection["excluded"]) or
                not all(re.fullmatch(r"KB-[0-9]{3}", i) for i in self._units)):
            raise InputError("地块范围与高清建筑清单不一致。", "Parcel selection and model manifest disagree.")
        self._names = _building_names(self.root, self._units)

    def units(self):
        return list(self._units.values())

    def workspace(self, identity):
        if not isinstance(identity, str) or identity not in self._units:
            raise InputError("未找到该建筑单元。", "Building unit not found.", 404)
        relative = Path("工作区", identity)
        path = inside(self.root, str(relative))
        if path != self.root / relative:
            raise InputError("建筑工作区路径无效。", "Invalid unit workspace.")
        return path

    def history(self, identity):
        self.workspace(identity)
        if self.official:
            raise InputError("正式地块使用本机成品跑测登记。", "This project uses registered product runs.", 404)
        return RegisteredHistory(self.root, self._units[identity])

    def _release_record(self, identity, directory):
        """Only the local product handoff writes receipts, outside imported workspaces."""
        receipt = inside(self.root, f"正式跑测登记/{identity}/{directory.name}.json")
        if not receipt.is_file():
            return None
        frozen = inside(directory, "input.json")
        try:
            row = read_json(receipt)
            if (row.get("unitId") == identity and row.get("runId") == directory.name
                    and isinstance(row.get("tag"), str) and row["tag"].strip()
                    and re.fullmatch("[a-f0-9]{40}", row.get("productCommit", ""))
                    and re.fullmatch("[a-f0-9]{64}", row.get("manifestSha256", ""))
                    and hashlib.sha256(frozen.read_bytes()).hexdigest() == row.get("inputSha256")):
                return row
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return None

    def run(self, identity, run_id):
        workspace = self.workspace(identity)
        path = runs.run_dir(workspace, run_id)
        if (path != workspace / "runs" / run_id or not inside(path, "input.json").is_file()
                or self.official and not self._release_record(identity, path)):
            raise InputError("未找到该单元的运行。", "Run not found in this unit.", 404)
        return path

    def prepare(self, identity, locale="en"):
        workspace = self.workspace(identity)
        if locale not in storage.LOCALES:
            raise InputError("语言无效。", "Unsupported language.")
        with locked(workspace):
            project = inside(workspace, "project.json")
            if project.is_file():
                draft = storage.read_project(workspace)
                if draft["locale"] != locale:
                    draft["locale"] = locale
                    storage.persist(workspace, draft)
                return workspace
            # Build the material with the same validation and layout as an ordinary workbench upload.
            with tempfile.TemporaryDirectory(dir=workspace, prefix=".preparing-unit-") as temporary:
                staging = Path(temporary)
                storage.open_project(staging, locale)
                source = inside(self.root, "高清建筑/" + identity + ".glb")
                with source.open("rb") as stream:
                    draft = storage.add_block(staging, 0, identity, [(source.name, stream)])
                asset = draft["blocks"][0]["assets"][0]
                with inside(staging, asset["path"]).open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != self._units[identity]["sha256_full_resolution"]:
                        raise InputError("高清模型与地块清单不匹配。", "The GLB checksum differs from the parcel manifest.")
                folder = "materials/" + draft["blocks"][0]["id"]
                target = inside(workspace, folder)
                target.parent.mkdir(exist_ok=True)
                inside(staging, folder).rename(target)
                try:
                    save_json(project, draft)
                except BaseException:
                    target.rename(staging / folder)
                    raise
        return workspace

    def _read(self, identity, details):
        workspace = self.workspace(identity)
        state_path = inside(workspace, "parcel-selection.json")
        state = read_json(state_path) if state_path.is_file() else {"revision": 0, "order": [], "adopted": {}}
        nodes = {}
        for directory in sorted(inside(workspace, "runs").glob("run-*")):
            if not runs.RUN_ID.fullmatch(directory.name) or resolved_path(directory) != directory or not directory.is_dir():
                continue
            release = self._release_record(identity, directory) if self.official else None
            if self.official and not release:
                continue
            node = _read_run(directory, details, observe_only=self.official)
            if node:
                if release and details:
                    node["releaseTag"] = release["tag"]
                nodes[node["id"]] = node
        history = None if self.official else self.history(identity)
        if history:
            hidden = set(state.get("hiddenHistoryIds", ()))
            nodes.update({row["id"]: row for row in history.nodes(details) if row["id"] not in hidden})
        order = state["order"]
        # The registered showcase is the initial selection. Saved manual order always comes first.
        if history and history.preferred in nodes and history.preferred not in order:
            order = [*order, history.preferred]
        roots = _trees(nodes, {**state, "order": order})
        best = next((r for r in roots if r["rankable"]), None)
        result = {"id": identity, "revision": state["revision"], "runCount": len(nodes),
                  "rootId": best["id"] if best else None, "nodeId": best["adoptedId"] if best else None}
        names = self._names.get(identity) or (history.names if history else {})
        if names:
            result["names"] = names
        if details:
            result["roots"] = roots
        return result, state

    def case(self, identity):
        return self._read(identity, True)[0]

    def overview(self):
        return {"cases": [self._read(identity, False)[0] for identity in self._units]}

    def update(self, identity, body):
        workspace = self.workspace(identity)
        with locked(workspace):
            current, state = self._read(identity, True)
            if not isinstance(body, dict) or type(body.get("revision")) is not int or body["revision"] != state["revision"]:
                raise InputError("版本选择已更新，请刷新后重试。", "The selection changed. Refresh and try again.", 409)
            eligible = {r["id"]: r for r in current["roots"] if r["rankable"]}
            if set(body) == {"revision", "order"}:
                order = body["order"]
                if (not isinstance(order, list) or not all(isinstance(i, str) for i in order)
                        or len(order) != len(eligible) or set(order) != eligible.keys()):
                    raise InputError("请按顺序提交全部已交付首建。", "Rank every delivered independent run.", 409)
                state["order"] = order
            elif set(body) == {"revision", "mapRootId"}:
                key = body["mapRootId"]
                if not isinstance(key, str) or key not in eligible:
                    raise InputError("请选择有模型的跑测。", "Choose a run with a model.", 409)
                state["order"] = [key] + [rid for rid in state["order"] if rid != key]
            elif set(body) == {"revision", "rootId", "nodeId"}:
                key, selected = body["rootId"], body["nodeId"]
                if not isinstance(key, str) or key not in eligible:
                    raise InputError("请选择已交付的跑测。", "Choose a completed run.", 409)
                if selected is None or selected == key:
                    state["adopted"].pop(key, None)
                elif any(n["id"] == selected and n["representativeEligible"] for n in eligible[key]["nodes"]):
                    state["adopted"][key] = selected
                else:
                    raise InputError("请选择本次跑测中已完成的末端修订。", "Choose a completed leaf of this run.", 409)
            else:
                raise InputError("排名更新无效。", "Invalid ranking update.")
            state["revision"] += 1
            save_json(inside(workspace, "parcel-selection.json"), state)
            return self.case(identity)
