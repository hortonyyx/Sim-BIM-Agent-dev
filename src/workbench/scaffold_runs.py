"""Declaration jobs share the workbench's frozen inputs, viewer and version tree."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from src.agent.viewer_publication import VIEWER_FILENAME
from . import runs
from .custom_connections import _output_parameter, freeze_custom_connection
from .storage import ROOT, InputError, inside, read_json, save_json


def configure(prepared, directory, executable, catalog, parent=None, *, submitted_at=None):
    frozen = read_json(prepared / "input.json")
    frozen.update(mode="declaration")
    save_json(prepared / "input.json", frozen)
    route = frozen["coordinator"]
    provider = route["provider"]
    config = {"host": "dsh", "dsh_executable": str(executable), "provider": provider,
              "model": route["model"], "protocol": "responses" if provider == "chatgpt-subscription" else "chat"}
    if catalog[provider].get("revision"):
        config["connection_revision"] = freeze_custom_connection(provider, expected_revision=catalog[provider]["revision"])
    for public, field in (("questionConcurrency", "question_concurrency"), ("readProfile", "read_profile")):
        if public in catalog[provider]:
            config[field] = catalog[provider][public]
    parameter = catalog[provider].get("outputTokenParameter")
    if parameter is not None:
        config["output_token_parameter"] = _output_parameter(catalog[provider]["baseUrl"], parameter)
    if provider == "chatgpt-subscription":
        config["effort"] = "medium"
    case = {"case_id": directory.name, "mode": "declaration", "runtime": "dsh", **route,
            "workers": [], "locale": frozen["locale"], "reasoning_effort": config.get("effort")}
    save_json(prepared / "case.json", {"cases": [case]})
    if parent:
        edits = frozen["edits"]
        text = [edits["instructions"]]
        if edits["northAngle"] is not None:
            text.append(f"北向角设为 {edits['northAngle']}°")
        text.extend(n["text"] + "\n" + json.dumps(n["targets"], ensure_ascii=False) for n in edits["notes"])
    else:
        text = [b["caption"] for b in frozen["blocks"]]
        text.append(frozen["taskBrief"])
    assets = [str(directory / a["path"]) for b in frozen["blocks"] for a in b["assets"]]
    branch = None
    if parent:
        branch = 1 + sum(read_json(p).get("parentRunId") == parent.name
                         for p in directory.parent.glob("run-*/input.json"))
    save_json(prepared / "scaffold/job.json", {
        "flow_version": 2,
        "submitted_at": time.time() if submitted_at is None else submitted_at,
        **{key: frozen[key] for key in ("fast", "split_reading") if key in frozen},
        "config": config, "text": [t for t in text if t.strip()], "inputs": assets,
        "parent": str(parent / "scaffold") if parent else None, "branch": branch})


def revise(root, parent, original, model_id, edits, request_id, connection_view):
    submitted_at=time.time()
    from .revisions import _digest, _freeze_inputs
    model = read_json(inside(parent, "scaffold/out/building.json"))
    expected = hashlib.sha256((model["model"] + "/" + model["revision"]).encode()).hexdigest()
    if (runs.status_at(parent)["status"] != "completed" or model_id != expected or
            _digest(inside(parent, VIEWER_FILENAME)) != _digest(inside(parent, "scaffold/out/" + VIEWER_FILENAME))):
        raise InputError("父版本已变动。", "Parent version changed.", 409)
    catalog = connection_view(original["locale"])
    provider = original["coordinator"]["provider"]
    revisions = {c["provider"]: c["revision"] for c in catalog if c["provider"] == provider and c.get("custom")}
    indexed = runs.model_connections(original, catalog, revisions)
    directory = runs.new_run_directory(root)
    with runs.stage_run(directory) as prepared:
        _freeze_inputs(parent, prepared, original)
        frozen = read_json(prepared / "input.json")
        frozen.update(parentRunId=parent.name, parentModelId=model_id, edits=edits, editRequestId=request_id)
        save_json(prepared / "input.json", frozen)
        configure(prepared, directory, runs.workbench_executable(), indexed, parent, submitted_at=submitted_at)
        started = dict(id=directory.name, status="running", parentRunId=parent.name, mode="declaration", message="")
        save_json(prepared / "status.json", started)
        prepared.rename(directory)
    return runs.launch_prepared(directory, original["locale"], started)


def stop(directory):
    status = runs.status_at(directory)
    if status.get("mode") != "declaration" or status["status"] != "running":
        raise InputError("此运行无法停止。", "This run cannot be stopped.", 409)
    inside(directory, "stop.request").touch()
    return status


def supervise(directory):
    job = directory / "scaffold"
    flag = directory / "stop.request"
    if flag.exists():
        raise InterruptedError
    proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m", "src.agent.scaffold",
                             "resume", "--run", str(job)], cwd=ROOT, stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            start_new_session=os.name != "nt")
    while proc.poll() is None:
        if flag.exists():
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               creationflags=subprocess.CREATE_NO_WINDOW, check=True)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
            proc.wait()
            raise InterruptedError
        try:
            proc.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            continue
    if flag.exists() or proc.returncode or not (job / "completed.json").exists():
        raise RuntimeError("Declaration run interrupted")
    pending = directory / ".viewer-pending"
    shutil.copyfile(job / "out" / VIEWER_FILENAME, pending)
    pending.replace(directory / VIEWER_FILENAME)
