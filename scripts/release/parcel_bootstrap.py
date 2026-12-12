"""Open the synced page with a machine-local Python environment."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def payload(directory):
    marker = json.loads((directory / "installation.json").read_bytes())
    name = marker.get("program", "")
    if marker.get("schema") != "sim-bim-kowloon-parcel-install.v1" or not re.fullmatch(r"app-[a-f0-9]{16}", name):
        raise ValueError("地块程序登记不完整，请等待同步完成。")
    folder = directory / name
    manifest = (folder / "files.json").read_bytes()
    if "app-" + hashlib.sha256(manifest).hexdigest()[:16] != name:
        raise ValueError("地块程序清单不匹配，请等待同步完成。")
    for relative, digest in json.loads(manifest).items():
        path = folder / relative
        if (not path.resolve().is_relative_to(folder.resolve()) or
                hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError(f"地块程序文件未同步完整：{relative}")
    return folder


def environment(folder, *, offline=False):
    requirements, constraints = folder / "requirements.txt", folder / "constraints.txt"
    key = hashlib.sha256(b"3.12\0" + requirements.read_bytes() + b"\0" + constraints.read_bytes()).hexdigest()
    home = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "Sim-BIM-Agent/parcel"
    venv = home / ("env-" + key[:16])
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ready = venv / "installed.txt"
    if python.is_file() and ready.is_file() and ready.read_text().strip() == key:
        return python
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("本机首次打开需要 uv 和 Python 3.12。")
    home.mkdir(parents=True, exist_ok=True)
    args = [uv, "--no-config", *(["--offline"] if offline else [])]
    if not python.is_file():
        subprocess.run([*args, "venv", "--no-project", "--python", "3.12", str(venv)], cwd=home, check=True)
    subprocess.run([*args, "pip", "install", "--python", str(python), "-c", str(constraints),
                    "-r", str(requirements)], cwd=home, check=True)
    ready.write_text(key + "\n", encoding="ascii")
    return python


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent
    folder = payload(directory)
    python = environment(folder)
    # Do not persist the synced path in an environment or in machine settings.
    run = ("import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
           "runpy.run_module('src.workbench.parcel_server',run_name='__main__')")
    raise SystemExit(subprocess.call([str(python), "-I", "-B", "-X", "utf8", "-c", run, str(folder),
                                      "--root", str(directory.parent), *sys.argv[1:]], cwd=directory.parent))
