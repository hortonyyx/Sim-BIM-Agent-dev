"""Bind a verified public Git release and install its machine-local workbench launcher."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

import portalocker

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.release.sync_product_repo import (
    MANIFEST, atomic_write, git, read_release, require_public, safe_root, verification_for,
)

REPOSITORY = "CRIBE-Lab/Sim-BIM-Agent"
SCHEMA = "sim-bim-official-releases.v1"
ADAPTERS = ("parcel_product_host.py", "parcel_receipts.py")


def verified_release(repository, product, tag, report):
    repository, product = safe_root(repository), safe_root(product)
    manifest = read_release(product)
    require_public(manifest)
    digest = verification_for(product, report)
    if (product / ".git").exists():
        raise ValueError("Choose the installed release outside the Git checkout")
    remote = git(repository, "remote", "get-url", "origin").removesuffix(".git")
    if remote.casefold() != f"https://github.com/{REPOSITORY}".casefold():
        raise ValueError("The Git checkout must use the public product repository")
    subprocess.run(["git", "check-ref-format", f"refs/tags/{tag}"], check=True)
    commit = git(repository, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    endpoint = f"repos/{REPOSITORY}"
    published = json.loads(subprocess.check_output(["gh", "api", f"{endpoint}/releases/tags/{quote(tag, safe='')}"]))
    upstream = subprocess.check_output(["gh", "api", f"{endpoint}/commits/{quote(tag, safe='')}", "--jq", ".sha"],
                                       encoding="utf-8").strip()
    if published["tag_name"] != tag or published["draft"] or published["prerelease"] or upstream != commit:
        raise ValueError(f"GitHub does not confirm the stable release {tag} at {commit}")
    data = subprocess.check_output(["git", "-C", str(repository), "show", f"{commit}:{MANIFEST}"])
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("The tag manifest and verified installation differ")
    return {"tag": tag, "installation": str(product), "productCommit": commit,
            "sourceCommit": manifest["source_commit"], "manifestSha256": digest,
            "domainVersion": manifest["domain_version"], "runtimeVersion": manifest["runtime_version"]}


def register_release(home, release):
    path = home / "official-releases.json"
    document = (json.loads(path.read_bytes()) if path.is_file() else {"schema": SCHEMA, "releases": {}})
    if document.get("schema") != SCHEMA or not isinstance(document.get("releases"), dict):
        raise ValueError(f"Unrecognized release registry: {path}")
    old = document["releases"].get(release["tag"])
    if old and any(old.get(key) != value for key, value in release.items() if key != "installation"):
        raise ValueError("Existing tag has a different identity")
    document["activeTag"] = release["tag"]
    document["releases"][release["tag"]] = release
    atomic_write(path, (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode())


def install_launcher(home, product):
    integration = home / "integration"
    for name in ADAPTERS:
        atomic_write(integration / name, (ROOT / "src/workbench" / name).read_bytes())
    python = product / ".venv/Scripts/pythonw.exe"
    if not python.is_file():
        raise ValueError(f"Product GUI interpreter is missing: {python}")
    env = {**os.environ, "SIM_BIM_SHORTCUT_EXE": str(python), "SIM_BIM_SHORTCUT_HOME": str(product),
           "SIM_BIM_SHORTCUT_SCRIPT": str(integration / ADAPTERS[0])}
    shortcut = """
$ErrorActionPreference = 'Stop'
$desktop = [Environment]::GetFolderPath('Desktop')
$path = Join-Path $desktop 'Sim-BIM Agent（正式版）.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
if ((Test-Path -LiteralPath $path) -and $link.TargetPath -ne $env:SIM_BIM_SHORTCUT_EXE) {
    throw 'The destination shortcut belongs to a different application'
}
$link.TargetPath = $env:SIM_BIM_SHORTCUT_EXE
$link.Arguments = '-I -B "' + $env:SIM_BIM_SHORTCUT_SCRIPT + '"'
$link.WorkingDirectory = $env:SIM_BIM_SHORTCUT_HOME
$link.Description = 'Sim-BIM Agent'
$link.Save()
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", shortcut], env=env, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--product", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--verification", required=True, type=Path)
    args = parser.parse_args()
    release = verified_release(args.repository, args.product, args.tag, args.verification)
    home = Path(os.environ["LOCALAPPDATA"]) / "Sim-BIM-Agent"
    home.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(home / "official-bind.lock", timeout=30):
        install_launcher(home, Path(release["installation"]))
        register_release(home, release)
    print(json.dumps(release, ensure_ascii=False))
