"""Open workspaces in the verified release. This adapter runs outside the product payload."""
from __future__ import annotations

import argparse
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.parse import urlencode

if __package__:
    from . import parcel_receipts
else:
    # The installed host runs under python -I. Load its own neighbouring adapter only.
    import importlib.util
    spec = importlib.util.spec_from_file_location("parcel_receipts", Path(__file__).with_name("parcel_receipts.py"))
    parcel_receipts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parcel_receipts)


def active_release():
    registry = parcel_receipts.read_releases()
    release = registry.get("releases", {}).get(registry.get("activeTag"))
    if not release or not Path(release["installation"]).is_absolute():
        raise ValueError("No verified product installation is registered.")
    return release


def _tools(release):
    root = Path(release["installation"]).resolve()
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    return root / ".venv/Scripts/python.exe", local / "Sim-BIM-Agent/integration/parcel_product_host.py"


def available():
    try:
        release = active_release()
        return all(p.is_file() for p in _tools(release)) and _current_manifest(release)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _current_manifest(release):
    path = Path(release["installation"]) / "release-manifest.json"
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == release["manifestSha256"]


def verify(release):
    root = Path(release["installation"]).resolve(strict=True)
    data = (root / "release-manifest.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != release["manifestSha256"]:
        raise ValueError("The installed release manifest differs from the registered Git release.")
    manifest = json.loads(data)
    if (manifest.get("source_commit") != release["sourceCommit"] or
            manifest["projection"]["profile"].get("local_only") or not manifest["files"]):
        raise ValueError("The product installation does not match the released source.")
    for relative, expected in manifest["files"].items():
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError(f"Unexpected installation path: {relative}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"The installed release file differs from its manifest: {relative}")
    return root


def session_id(release, workspace=None):
    home = os.environ.get("SIM_BIM_WORKBENCH_HOME") or str(
        Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "Sim-BIM-Agent/workbench")
    # Do not attach to a still-running host that predates the cross-machine guard.
    pieces = ("parcel-host-v2", release["productCommit"], release["manifestSha256"],
              os.path.normcase(Path(release["installation"]).resolve()), os.path.normcase(Path(home).resolve()),
              os.path.normcase(workspace.resolve()) if workspace else "")
    return hashlib.sha256(b"\0".join(os.fsencode(p) for p in pieces)).hexdigest()


def _ports(identity, bound):
    # Ordinary and building-bound browser origins are distinct. Keep alternate ports
    # deterministic so a second launch can find a session after a port collision.
    base = 30000 if bound else 12000
    for offset in range(4):
        yield base + int(identity[offset * 8:offset * 8 + 8], 16) % 16000


def _instance(port, identity):
    connection = HTTPConnection("127.0.0.1", port, timeout=0.6)
    try:
        connection.request("GET", "/api/instance")
        response = connection.getresponse()
        return response.status == 200 and json.loads(response.read(512)) == {
            "product": "Sim-BIM Agent", "installation": identity}
    except ConnectionRefusedError:
        return None
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def _port(identity, bound):
    free = None
    for port in _ports(identity, bound):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
                if free is None:
                    free = port
                continue
            except OSError:
                pass
        if _instance(port, identity):
            return port
    if free is not None:
        return free
    raise OSError("No local port is available for the product workspace.")


def _check_workspace(workspace, server=None):
    if parcel_receipts.foreign_running(workspace):
        zh = "该建筑有其他电脑发起或尚未同步完整的运行，请等运行结束并完成同步后再打开。"
        en = "Wait for the other computer's run and workspace sync to finish."
        if server is None:
            raise ValueError(zh)
        raise server.InputError(zh, en, 409)
    return workspace


def open_product(workspace, locale, model_path=None):
    _check_workspace(workspace)
    release = active_release()
    identity = session_id(release, workspace)
    port = _port(identity, True)
    if not _instance(port, identity):
        python, host = _tools(release)
        child = subprocess.Popen([str(python), "-I", "-B", str(host), "--workspace", str(workspace),
                                  "--port", str(port), "--no-browser"],
                                 cwd=release["installation"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic() + 24
        while _instance(port, identity) is not True:
            if child.poll() is not None or time.monotonic() >= deadline:
                raise OSError("The verified product workspace could not start.")
            time.sleep(0.15)
    base = f"http://127.0.0.1:{port}"
    page = "/static/viewer.html" if model_path else "/"
    return base + page + "?" + urlencode({"lang": locale}) + ("#" + model_path if model_path else "")


def guard_workspaces(runs, server, trace):
    """Adapt the installed workbench without changing any files in its Git release."""
    workspace_path = server.workspace_path
    status_at = runs.status_at

    def checked_path(value):
        # Used both before native select opens a folder and on each service.root()
        # call, including requests from tabs opened before the next cloud sync.
        return _check_workspace(workspace_path(value), server)

    def current_status(directory):
        workspace = directory.parent.parent
        if workspace.parent.name != "工作区" or not workspace.name.startswith("KB-"):
            return status_at(directory)
        status = runs.read_json(directory / "status.json")
        if status["status"] == "running":
            # A remote supervisor cannot hold this computer's .running lock.
            if parcel_receipts.foreign_running(workspace):
                return status
            return status_at(directory)
        if status["status"] == "completed" and (directory / runs.VIEWER_FILENAME).is_file():
            viewer = f"/results/{runs.workspace_tag(workspace)}/{directory.name}/{runs.VIEWER_FILENAME}"
            return {**status, "viewer": viewer, "download": viewer + "?download=1"}
        return status

    server.workspace_path = checked_path
    # The stable tag also imported status_at by name in both consumers.
    runs.status_at = server.status_at = trace.status_at = current_status


def track_runs(runs, release):
    launch = runs.launch_prepared

    def tracked(directory, locale, started):
        # Both native creation paths call this after freezing a new run and before
        # starting its supervisor. Idempotent repeats return earlier in the product.
        try:
            parcel_receipts.record_launch(directory.parent.parent, directory.name, release)
        except Exception as exc:
            # Keep the official return value. A registration failure must not
            # resubmit a user's already created, possibly billed run.
            import logging
            logging.getLogger(__name__).warning("Could not record project run %s: %s", directory.name, exc)
        return launch(directory, locale, started)

    runs.launch_prepared = tracked


def use_official_preferences(service, settings):
    """Keep this install's ordinary workspace across tags, apart from the legacy workbench."""
    service.preferences = settings / "official-desktop-preferences.json"
    try:
        prefs = json.loads(service.preferences.read_bytes())
    except (ValueError, OSError):
        prefs = {}
    service.prefs = {"workspace": None, "locale": "zh-CN"}
    if isinstance(prefs, dict) and prefs.get("locale") in ("zh-CN", "en"):
        workspace = prefs.get("workspace")
        service.prefs.update(locale=prefs["locale"], workspace=workspace if isinstance(workspace, str) else None)


def share_catalog_during_refresh(connections):
    configured = connections.configured

    def connection_status(provider):
        # Native startup refresh can hold the Windows credential lock while
        # the homepage asks for the same provider's status. Show the last
        # loaded catalogue until the refresh has released that lock.
        if provider not in connections.busy:
            try:
                return configured(provider)
            except BlockingIOError:
                pass
        return provider in connections.models

    connections.configured = connection_status


def run_host(args):
    # The Windows GUI interpreter has no console streams. The product's native
    # web server still queries stdout.isatty() when configuring its log output.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    release = active_release()
    root = verify(release)
    if Path(sys.prefix).resolve() != root / ".venv":
        raise ValueError("Start the host with the verified product's own Python environment.")
    sys.path.insert(0, str(root))
    from src.workbench import runs, server, trace
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    workspace = _check_workspace(args.workspace.resolve(strict=True)) if args.workspace else None
    identity = session_id(release, workspace)
    port = args.port or _port(identity, workspace is not None)
    server.installation_id = lambda: identity
    track_runs(runs, release)
    guard_workspaces(runs, server, trace)
    if workspace is None:
        service = server.Workbench()
        use_official_preferences(service, server.app_data())
    else:
        # Keep connection settings in the ordinary product's local home. Only the
        # last-workspace preference and the browser origin are specific to this tab.
        class BuildingWorkbench(server.Workbench):
            def select(self, body):
                if body.get("path") != str(workspace):
                    raise server.InputError("此窗口已绑定到该建筑。请选择另一个建筑，或从桌面打开通用工作台。",
                                            "This window is bound to its building. Open another building or the desktop workbench.", 409)
                return self.snapshot()

        service = BuildingWorkbench()
        service.preferences = server.app_data() / "parcel-sessions" / (identity + ".json")
        service.prefs = {"workspace": str(workspace), "locale": server.read_project(workspace)["locale"]}
    share_catalog_during_refresh(service.connections)
    create_native_app = server.create_app

    def create_app():
        app = create_native_app(service, warm=workspace is None or not service.connections.models)

        async def current_version(request, call_next):
            # A long-lived browser tab must not freeze a run against yesterday's
            # identity when a new release will execute its worker on disk.
            if request.method == "POST" and request.url.path in ("/api/runs", "/api/revisions"):
                try:
                    current = active_release() == release and _current_manifest(release)
                except (OSError, ValueError, KeyError, TypeError):
                    current = False
                if not current:
                    return JSONResponse({"error": "成品已更新，请重新打开工作台。 Reopen the updated workbench."},
                                        status_code=409)
            return await call_next(request)
        app.add_middleware(BaseHTTPMiddleware, dispatch=current_version)
        return app

    server.create_app = create_app
    return server.serve(port=port, open_browser=not args.no_browser)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        raise SystemExit(run_host(args))
    except (ValueError, OSError, ImportError, KeyError) as exc:
        if os.name == "nt" and not args.no_browser and sys.__stderr__ is None:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(exc), "Sim-BIM Agent", 16)
        raise
