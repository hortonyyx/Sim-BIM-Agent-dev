"""Install the standalone Kowloon Bay page using the development Python environment."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import portalocker

ROOT = Path(__file__).resolve().parents[2]
OWNER = "sim-bim-kowloon-parcel-install.v1"
REQUIREMENTS = ("httpx", "numpy", "pillow", "portalocker", "pydantic", "pyjwt[crypto]",
                "shapely", "starlette", "uvicorn")


def program_files():
    # Import the read/display entry points and the export handler (loaded on demand by the map).
    # Other lazy imports in shared geometry and workspace code belong to authoring operations.
    sys.path.insert(0, str(ROOT))
    from scripts.release import parcel_incremental
    from src.workbench import parcel_export, parcel_server

    files = {"parcel_incremental.py": Path(parcel_incremental.__file__).read_bytes()}
    for name, module in list(sys.modules.items()):
        if name.split(".")[0] not in {"src", "scripts"} or not getattr(module, "__file__", None):
            continue
        path = Path(module.__file__).resolve().relative_to(ROOT)
        if path.as_posix().startswith(("src/", "scripts/tool_scripts/")) and path.suffix == ".py":
            files[path.as_posix()] = (ROOT / path).read_bytes()

    assets = [ROOT / "src/agent/data/room_types.json",
              ROOT / "scripts/tool_scripts/vendor/README.md", *parcel_export.SCRIPTS.values()]
    templates = parcel_server.STATIC_FILES | {"parcel.html", "parcel-offline-run.html"}
    assets.extend(parcel_server.STATIC / name for name in templates)
    for path in assets:
        files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    if "src/workbench/server.py" in files or "src/agent/product_cli.py" in files:
        raise ValueError("Parcel installation unexpectedly includes the Agent workbench")
    return files


def checked_directory(project):
    project = project.resolve(strict=True)
    if not (project / "筛选清单.json").is_file() or not (project / "样本资料/高清建筑清单.json").is_file():
        raise ValueError("Select the reviewed parcel project directory")
    dest = project / "地块程序"
    if dest.resolve() != dest:
        raise ValueError(f"Unexpected linked application directory: {dest}")
    dest.mkdir(exist_ok=True)
    marker = dest / "installation.json"
    if not marker.exists():
        if any(dest.iterdir()):
            raise ValueError(f"Existing directory is not a parcel installation: {dest}")
        with marker.open("x", encoding="utf-8") as stream:
            json.dump({"schema": OWNER}, stream)
    if json.loads(marker.read_text(encoding="utf-8")).get("schema") != OWNER:
        raise ValueError(f"Unknown application owner: {dest}")
    return dest


def publish_payload(dest, files):
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}
    manifest = json.dumps(digests, sort_keys=True, indent=2).encode() + b"\n"
    folder = dest / ("app-" + hashlib.sha256(manifest).hexdigest()[:16])
    if folder.exists():
        for name, digest in digests.items():
            if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
                raise ValueError(f"Modified application file: {folder / name}")
        return folder
    with tempfile.TemporaryDirectory(dir=dest, prefix=".staging-") as stage:
        pending = Path(stage) / "app"
        for name, data in files.items():
            target = pending / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (pending / "files.json").write_bytes(manifest)
        pending.rename(folder)
    return folder


def install(project, offline):
    files = program_files()
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("uv is required to install the parcel application")
    constraints = subprocess.check_output(
        [uv, "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes", "--no-annotate",
         "--no-header"], cwd=ROOT)
    files["constraints.txt"] = constraints
    files["requirements.txt"] = ("\n".join(REQUIREMENTS) + "\n").encode()
    dest = checked_directory(project)
    with portalocker.Lock(dest / "install.lock", timeout=45):
        folder = publish_payload(dest, files)
        venv = dest / ".venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            system_python = subprocess.check_output([uv, "python", "find", "--system", "3.12"],
                                                    cwd=dest, text=True).strip()
            subprocess.run([uv, "venv", "--no-project", "--python", system_python, str(venv)],
                           cwd=dest, check=True)
        subprocess.run([uv, "pip", "install", "--python", str(python), *(["--offline"] if offline else []),
                        "-c", str(folder / "constraints.txt"), "-r", str(folder / "requirements.txt")],
                       cwd=dest, check=True)

        # Exercise the new modules and static bundle before switching the running entry point.
        probe = """import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import parcel_incremental
from src.workbench import parcel_export, parcel_server
assert Path(parcel_incremental.__file__).resolve().parent == Path(sys.argv[1])
assert Path(parcel_server.__file__).resolve().is_relative_to(Path(sys.argv[1]))
assert all((parcel_server.STATIC / name).is_file() for name in parcel_server.STATIC_FILES)
assert all(p.is_file() for p in parcel_export.SCRIPTS.values())
parcel_server.create_app(Path(sys.argv[2]))
"""
        subprocess.run([str(python), "-I", "-B", "-c", probe, str(folder), str(project.resolve())],
                       cwd=dest, check=True)
        site_packages = Path(json.loads(subprocess.check_output(
            [str(python), "-I", "-c", "import json,sysconfig; print(json.dumps(sysconfig.get_path('purelib')))"],
            cwd=dest)))
        if not site_packages.resolve().is_relative_to(venv.resolve()):
            raise ValueError("Application environment points outside this installation")
        pointer = site_packages / "kowloon_parcel.pth"
        with tempfile.NamedTemporaryFile(dir=site_packages, delete=False) as pending:
            pending.write((os.path.relpath(folder, site_packages) + "\n").encode("ascii"))
        os.replace(pending.name, pointer)
    return {"program": str(folder), "python": str(python), "files": len(files)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", help="Use the local uv cache only")
    args = parser.parse_args()
    print(json.dumps(install(args.project, args.offline), ensure_ascii=False, indent=2))
