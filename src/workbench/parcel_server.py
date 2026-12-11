"""Serve one local Kowloon Bay project without opening an Agent workspace."""
import argparse
from http.client import HTTPConnection, HTTPException
import hashlib
import json
import os
from pathlib import Path
import socket
import webbrowser
from threading import Timer
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.routing import Route
import uvicorn

from src.agent.viewer_publication import VIEWER_FILENAME
from .parcel_site import ParcelSite, STATIC
from .storage import InputError, inside
from .trace import trace_page
from .trace_detail import record_routes

PRODUCT = "Kowloon Bay parcel"
STATIC_FILES = {
    "parcel.css", "parcel.js", "parcel-scene.js", "parcel-basemap.js", "parcel-i18n.js",
    "building.html", "building.css", "building.js", "mark.svg", "run.html", "run.js",
    "style.css", "trace.css", "trace-view.js", "case-context.js", "language.js", "dom.js",
    "preview.js", "viewer.html", "viewer-host.js", "viewer-draft.js",
}


def project_id(root):
    return hashlib.sha256(os.fsencode(os.path.normcase(Path(root).resolve()))).hexdigest()


def project_port(root):
    return 30000 + int(project_id(root)[:8], 16) % 20000


def create_app(root):
    parcel = ParcelSite(root, official=True)
    identity = project_id(root)

    async def home(request):
        query = request.url.query or "lang=zh-CN"
        return RedirectResponse("/parcel?" + query)

    async def instance(_):
        return JSONResponse({"product": PRODUCT, "project": identity})

    async def ready(_):
        return FileResponse(STATIC / "mark.svg", media_type="image/svg+xml")

    async def static(request):
        name = request.path_params["name"]
        if name not in STATIC_FILES:
            raise InputError("未找到页面资源。", "Page resource not found.", 404)
        return FileResponse(STATIC / name)

    def run(request):
        return parcel.catalog().run(request.query_params.get("unit"), request.query_params.get("id"))

    async def trace(request):
        page = await run_in_threadpool(lambda: trace_page(run(request), request.query_params.get("cursor"),
                                                          observe_only=True))
        return JSONResponse(page)

    async def result(request):
        params = request.path_params
        workspace = await run_in_threadpool(parcel.tagged_workspace, params["tag"])
        if workspace is None:
            raise InputError("未找到模型。", "Model not found.", 404)
        directory = await run_in_threadpool(parcel.catalog().run, workspace.name, params["rid"])
        model = inside(directory, VIEWER_FILENAME)
        if not model.is_file():
            raise InputError("未找到模型。", "Model not found.", 404)
        headers = {"X-Content-Type-Options": "nosniff",
                   "Content-Security-Policy": "sandbox allow-scripts allow-downloads; form-action 'none'"}
        return FileResponse(model, media_type="text/html", headers=headers,
                            filename=VIEWER_FILENAME if request.query_params.get("download") == "1" else None)

    async def error(request, exc):
        locale = "en" if request.query_params.get("lang") == "en" else "zh-CN"
        if isinstance(exc, InputError):
            return JSONResponse({"error": exc.messages[locale]}, status_code=exc.status)
        return JSONResponse({"error": "Invalid request." if locale == "en" else "请求格式无效。"}, status_code=400)

    app = Starlette(routes=[
        Route("/", home), Route("/api/instance", instance), Route(f"/api/instance/{identity}/mark.svg", ready),
        *parcel.routes(), *record_routes("/api/run/trace", run), Route("/api/run/trace", trace),
        Route("/results/{tag}/{rid}/" + VIEWER_FILENAME, result), Route("/static/{name}", static),
    ], exception_handlers={InputError: error, ValueError: error, KeyError: error})

    async def loopback(request, call_next):
        host = request.headers.get("host", "")
        if host.partition(":")[0] not in {"localhost", "127.0.0.1"}:
            return JSONResponse({"error": "Local requests only."}, status_code=403)
        if request.method == "POST":
            origin = request.headers.get("origin")
            if ((origin and urlsplit(origin).netloc != host) or request.headers.get("sec-fetch-site") == "cross-site"
                    or not request.headers.get("content-type", "").startswith("application/json")):
                return JSONResponse({"error": "Local JSON requests only."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=loopback)
    return app


def _serving(port, identity):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/api/instance")
        response = connection.getresponse()
        return response.status == 200 and json.loads(response.read(512)) == {"product": PRODUCT, "project": identity}
    except (HTTPException, OSError, ValueError):
        return False
    finally:
        connection.close()


def serve(root, port=None, open_browser=True):
    root = Path(root).resolve()
    ParcelSite(root, official=True).catalog()
    port = project_port(root) if port is None else port
    if not 0 <= port <= 65535:
        raise ValueError("Choose a local port between 0 and 65535.")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name != "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            if not port or not _serving(port, project_id(root)):
                raise ValueError(f"Port {port} is occupied by another application or parcel.") from exc
            url = f"http://127.0.0.1:{port}/parcel?lang=zh-CN"
            print(url, flush=True)
            if open_browser:
                webbrowser.open(url)
            return
        listener.listen()
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/parcel?lang=zh-CN"
        print(url, flush=True)
        if open_browser:
            Timer(0.45, webbrowser.open, args=[url]).start()
        uvicorn.Server(uvicorn.Config(create_app(root), access_log=False, log_level="warning")).run(sockets=[listener])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Kowloon Bay project directory")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    serve(args.root, args.port, not args.no_browser)
