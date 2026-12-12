"""Create the service launcher for an independently installed parcel project."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

LAUNCHER = "打开香港地块.cmd"
COMMAND = """@echo off
setlocal
chcp 65001 >nul
set "parcel_browser="
if /i "%~1"=="--no-browser" set "parcel_browser=--no-browser"
if defined parcel_browser goto serve
if /i "%~1"=="--serve" goto serve
start "Kowloon Bay" /min "%ComSpec%" /d /s /c ""%~f0" --serve"
exit /b %errorlevel%
:serve
where py.exe >nul 2>nul
if errorlevel 1 goto uv
py -3.12 -I -B -X utf8 "%~dp0地块程序\\启动.py" %parcel_browser%
goto done
:uv
uv --no-config run --no-project --python 3.12 python -I -B -X utf8 "%~dp0地块程序\\启动.py" %parcel_browser%
:done
set "parcel_exit=%errorlevel%"
if not "%parcel_exit%"=="0" pause
exit /b %parcel_exit%
"""


def _replace(path: Path, data: bytes):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        stream.write(data)
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def write_entries(project: Path):
    project = project.resolve(strict=True)
    selection = json.loads((project / "筛选清单.json").read_bytes())
    models = json.loads((project / "样本资料/高清建筑清单.json").read_bytes())
    units = selection["retained"]
    if (selection.get("schema") != "sim-bim.kowloon-sample.v1" or
            selection["revision"] != models["revision"] or
            set(units) != {model["id"] for model in models["models"]} or
            not all(re.fullmatch(r"KB-[0-9]{3}", unit) for unit in units)):
        raise ValueError(f"Parcel selection does not match the building inventory: {project}")
    # Make every building selectable in the released product's native folder picker,
    # without copying a mesh or creating a run for buildings that have not been used.
    for unit in units:
        workspace = project / "工作区" / unit
        if workspace.resolve() != workspace:
            raise ValueError(f"Unexpected linked workspace: {workspace}")
        workspace.mkdir(parents=True, exist_ok=True)
    launcher = project / LAUNCHER
    command = COMMAND.replace("\n", "\r\n").encode("utf-8")
    if launcher.exists():
        previous = launcher.read_bytes()
        if previous == command:
            return
        if hashlib.sha256(previous).hexdigest() != "72c663cf3e0defb4212d93b3147c4182699c88db45ffaa5cdd6e21a7c3a8dc5e":
            raise ValueError(f"Unrecognized launcher at {launcher}")
    _replace(launcher, command)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    write_entries(parser.parse_args().project)
