"""Create the service launcher for an independently installed parcel project."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import tempfile

LAUNCHER = "打开香港地块.cmd"
EXPORTER = "导出新增跑测.cmd"
EXPORT_COMMAND = """@echo off
setlocal
chcp 65001 >nul
"%~dp0地块程序\\.venv\\Scripts\\python.exe" -I -B -X utf8 -m parcel_incremental --root "%~dp0." %*
set "parcel_exit=%errorlevel%"
if "%~1"=="" pause
exit /b %parcel_exit%
"""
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
"%~dp0地块程序\\.venv\\Scripts\\python.exe" -I -B -m src.workbench.parcel_server --root "%~dp0." %parcel_browser%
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
    for name, script in ((LAUNCHER, COMMAND), (EXPORTER, EXPORT_COMMAND)):
        launcher = project / name
        command = script.replace("\n", "\r\n").encode("utf-8")
        if launcher.exists():
            if launcher.read_bytes() != command:
                raise ValueError(f"Unrecognized launcher at {launcher}")
            continue
        _replace(launcher, command)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    write_entries(parser.parse_args().project)
