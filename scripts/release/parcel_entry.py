"""Create the Windows entry points for an independently installed parcel project."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.workbench.parcel_export import _index
from src.workbench.parcel_server import project_id, project_port
from src.workbench.parcel_site import ParcelSite


LAUNCHER = "打开香港地块.cmd"
ENTRY_MARK = "<!-- sim-bim-parcel-project-entry -->"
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
    asset = project / "样本资料/九龙湾底图.html"
    entry = project / "九龙湾地块.html"
    launcher = project / LAUNCHER
    if not asset.is_file():
        raise ValueError(f"Missing the project's source scene: {asset}")
    if entry.exists():
        with entry.open("rb") as original, asset.open("rb") as saved:
            managed = ENTRY_MARK.encode() in original.read(512)
            original.seek(0)
            if not managed:
                if hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(saved, "sha256").digest():
                    raise ValueError(f"Unrecognized page at {entry}")
    command = COMMAND.replace("\n", "\r\n").encode("utf-8")
    if launcher.exists() and launcher.read_bytes() != command:
        raise ValueError(f"Unrecognized launcher at {launcher}")

    site = ParcelSite(project, official=True)
    catalog = site.catalog()
    # The file fallback contains only the original buildings. Case records always
    # come from the live project or from a user-requested, dated snapshot.
    cases = {}
    for unit in catalog.overview()["cases"]:
        row = {key: unit[key] for key in ("id", "names") if key in unit}
        cases[row["id"]] = {**row, "roots": [], "nodeId": None}
    html = _index({"scene": site.scene(), "overview": {"cases": list(cases.values())},
                   "cases": cases, "geometry": {}, "locale": "zh-CN"})
    origin = f"http://127.0.0.1:{project_port(project)}"
    probe = json.dumps(f"{origin}/api/instance/{project_id(project)}/mark.svg")
    live = json.dumps(f"{origin}/parcel")
    redirect = """<script>
const liveMap = new URL(LIVE);
const sourceUrl = new URL(location.href);
liveMap.searchParams.set('lang', sourceUrl.searchParams.get('lang') === 'en' ? 'en' : 'zh-CN');
const unit = sourceUrl.searchParams.get('unit') || sourceUrl.hash.slice(1);
if (/^KB-[0-9]{3}$/.test(unit)) liveMap.searchParams.set('unit', unit);
const projectMark = new Image();
projectMark.onload = () => location.replace(liveMap);
projectMark.src = PROBE;
</script>""".replace("LIVE", live).replace("PROBE", probe)
    # Keep the former file link usable, including when the local server is off.
    hint = ('<span id="offlineLabel" hidden>'
            f'<span lang="zh-CN">底图预览 · <a href="{origin}/parcel?lang=zh-CN">打开实时地块</a>'
            '（未启动时请双击「打开香港地块.cmd」）</span>'
            f'<span lang="en">Map preview · <a href="{origin}/parcel?lang=en">Open live project</a>'
            ' (start 打开香港地块.cmd first)</span></span>')
    hint_css = ('<style>html[lang="zh-CN"] #offlineLabel [lang="en"],'
                'html[lang="en"] #offlineLabel [lang="zh-CN"] {display:none}</style>')
    html = html.replace("<head>", f"<head>{ENTRY_MARK}\n{redirect}{hint_css}", 1)
    html = html.replace('<span id="offlineLabel" hidden data-t="offline">Offline snapshot</span>', hint, 1)
    _replace(launcher, command)
    _replace(entry, html.encode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    write_entries(parser.parse_args().project)
