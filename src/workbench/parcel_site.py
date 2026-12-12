"""Loopback routes for the reviewed parcel and workbench links owned by each building."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode

from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from src.agent.viewer_publication import VIEWER_FILENAME
from .trace import trace_page
from .trace_detail import record_routes
from .parcel_catalog import ParcelCatalog
from .parcel_receipts import foreign_running
from .parcel_geometry import geometry_for_run
from .parcel_history import HISTORY_ID
from .runs import workspace_tag
from .storage import InputError, LOCALES, ROOT


STATIC = Path(__file__).with_name("static")
VENDOR = ROOT / "scripts/tool_scripts/vendor"
DEFAULT_ROOT = Path.home() / "Desktop/香港九龙湾地块样本/主测试与交付样本"


@lru_cache(maxsize=2)
def _catalog(root, manifest_stamp, selection_stamp, names_stamp, official):
    return ParcelCatalog(root, official=official)


@lru_cache(maxsize=1)
def _scene(path, stamp):
    document = path.read_text(encoding="utf-8")
    match = re.search(r'<script type="application/json" id="parcelData">([^<]+)</script>', document)
    if not match:
        raise InputError("未找到地块预览。", "The parcel preview data is missing.")
    data = json.loads(match[1])
    return {"units": [{k: u[k] for k in ("id", "bounds", "glb")} for u in data["units"]], "ring": data["ring"]}


def _restore_refs(events, source):
    # Snapshots merge lifecycle updates and keep only the last offset. Restore
    # call/result pairs without replacing the recorded outcome of recovered runs.
    refs, started = {}, {}
    cursor = None
    try:
        while True:
            page = trace_page(source, cursor)
            for event in page["events"]:
                if event.get("ref"):
                    refs.setdefault(event["id"], []).append(event["ref"])
                    if event.get("time") is not None:
                        started.setdefault(event["id"], event["time"])
            if not page["more"]:
                break
            if page["cursor"] == cursor:
                return False
            cursor = page["cursor"]
    except (InputError, OSError, ValueError, KeyError, TypeError):
        return False
    if not refs or any(row.get("ref") and row["ref"] not in refs.get(row["id"], ()) for row in events):
        return False
    for row in events:
        if row.get("ref"):
            row["refs"] = refs[row["id"]]
            if row["id"] in started:
                row.setdefault("started", started[row["id"]])
    return True


class ParcelSite:
    def __init__(self, root=None, *, official=False, product=None):
        self.root = Path(root or os.environ.get("SIM_BIM_PARCEL_ROOT") or DEFAULT_ROOT).resolve()
        self.official = official
        self.product = product

    def catalog(self):
        try:
            names = self.root / "样本资料/单元总表.csv"
            return _catalog(self.root, (self.root / "样本资料/高清建筑清单.json").stat().st_mtime_ns,
                            (self.root / "筛选清单.json").stat().st_mtime_ns,
                            names.stat().st_mtime_ns if names.is_file() else None, self.official)
        except FileNotFoundError:
            raise InputError("找不到地块样本目录，可通过 SIM_BIM_PARCEL_ROOT 指定。",
                             "Parcel sample folder not found. Set SIM_BIM_PARCEL_ROOT to its location.", 404) from None

    def scene(self):
        catalog = self.catalog()
        path = self.root / "样本资料/九龙湾底图.html"
        if not path.is_file():
            path = self.root / "九龙湾地块.html"
        if not path.is_file():
            raise InputError("找不到地块交互预览。", "The source parcel preview is missing.", 404)
        scene = _scene(path, path.stat().st_mtime_ns)
        if [u["id"] for u in scene["units"]] != [u["id"] for u in catalog.units()]:
            raise InputError("地块预览与主样本清单不一致。", "The preview does not match the reviewed sample.")
        return scene

    def detail(self, unit, body=None):
        catalog = self.catalog()
        info = catalog.case(unit) if body is None else catalog.update(unit, body)
        if self.official:
            info["canLaunch"] = bool(self.product and self.product.available())
            library = catalog.root / "建筑素材库"
            if (library / "index.html").is_file() and (library / unit / "case.json").is_file():
                info["hasMaterials"] = True
        tag = workspace_tag(catalog.workspace(unit))
        for root in info["roots"]:
            for node in root["nodes"]:
                rid = node["id"]
                query = {"unit": unit, "id": rid}
                if self.official:
                    query["readonly"] = "1"
                node["traceUrl"] = "/static/run.html?" + urlencode(query)
                if node.get("historical"):
                    base = f"/api/parcel/history/{unit}/{rid}/"
                    if node["modelReady"]:
                        node["modelUrl"] = base + "model.html"
                    continue
                if node["modelReady"]:
                    view = urlencode({"unit": unit, "readonly": "1"} if self.official else {"unit": unit})
                    node["modelUrl"] = f"/static/viewer.html?{view}#/results/{tag}/{rid}/{VIEWER_FILENAME}"
                    node["previewUrl"] = f"/results/{tag}/{rid}/{VIEWER_FILENAME}?parcel=1#preview"
                    if not self.official:
                        node["editUrl"] = f"/static/viewer.html?unit={unit}&mode=edit#/results/{tag}/{rid}/{VIEWER_FILENAME}"
                    elif info["canLaunch"]:
                        node["canEdit"] = True
        return info

    def open_building(self, unit, locale, run_id=None):
        if not self.product or not self.product.available():
            raise InputError("请先在本机安装已核验的正式版 Agent。", "Install the verified Agent release first.", 409)
        if locale not in LOCALES:
            raise InputError("语言无效。", "Unsupported language.")
        catalog = self.catalog()
        workspace = catalog.workspace(unit)
        if self.official and foreign_running(workspace):
            raise InputError("另一台电脑正在跑测或文件尚未同步完整，请等该楼跑测结束并同步完成。",
                             "This building is running elsewhere or still syncing. Wait for it to finish.", 409)
        viewer = None
        if run_id is None:
            workspace = catalog.prepare(unit, locale)
        else:
            directory = catalog.run(unit, run_id)
            status = json.loads((directory / "status.json").read_bytes())
            if status.get("status") != "completed" or not (directory / VIEWER_FILENAME).is_file():
                raise InputError("此版本尚未交付可编辑的模型。", "This run has no completed model to edit.", 409)
            viewer = f"/results/{workspace_tag(workspace)}/{run_id}/{VIEWER_FILENAME}"
        try:
            return self.product.open_product(workspace, locale, viewer)
        except (ValueError, OSError, KeyError) as exc:
            raise InputError("无法打开已核验的正式 Agent，请检查本机安装后重试。",
                             "Could not open the verified Agent release. Check the installation and retry.", 503) from exc

    def tagged_workspace(self, tag):
        if not re.fullmatch("[a-f0-9]{16}", tag) or not self.root.is_dir():
            return None
        catalog = self.catalog()
        for unit in catalog.units():
            workspace = catalog.workspace(unit["id"])
            if workspace_tag(workspace) == tag and (workspace / "project.json").is_file():
                return workspace
        return None

    def geometry(self, unit, rid):
        catalog = self.catalog()
        if HISTORY_ID.fullmatch(rid):
            history = catalog.history(unit)
            if rid not in history.records:
                raise InputError("未找到历史运行。", "Historical run not found.", 404)
            return history.geometry(rid)
        directory = catalog.run(unit, rid)
        model = next(model for model in catalog.units() if model["id"] == unit)
        return geometry_for_run(directory, model)

    def history_page(self, unit, rid, asset, locale):
        from .parcel_export import render_run_page
        history = self.catalog().history(unit)
        if rid not in history.records or asset not in ("trace.html", "trace.json", "model.html", VIEWER_FILENAME):
            raise InputError("未找到历史成果。", "Historical result not found.", 404)
        if asset == "trace.html":
            return RedirectResponse("/static/run.html?" + urlencode({"unit": unit, "id": rid, "lang": locale}))
        if asset == VIEWER_FILENAME:
            return FileResponse(history.artifact(rid, asset), media_type="text/html")
        node = next(n for n in history.nodes(True) if n["id"] == rid)
        node.pop("_finishedNs")
        if asset == "trace.json":
            trace = history.trajectory(rid)
            source = history.trace_source(rid)
            node["hasSource"] = source is not None and _restore_refs(trace["events"], source)
            return JSONResponse({**trace, "run": node, "more": False}, headers={"Cache-Control": "no-store"})
        if not node["modelReady"]:
            raise InputError("未找到历史模型。", "Historical model not found.", 404)
        payload = {"node": node, "unit": unit, "rootId": rid, "parentTrace": False, "locale": locale,
                   "parcelUrl": "/parcel", "view": "model"}
        return HTMLResponse(render_run_page(payload), headers={"Cache-Control": "no-store"})

    def routes(self):
        def history_source(request):
            p = request.path_params
            directory = self.catalog().history(p["unit"]).trace_source(p["rid"])
            if directory is None:
                raise InputError("未找到原始运行。", "Original run not available.", 404)
            return directory

        async def page(_):
            return FileResponse(STATIC / "parcel.html", headers={"Cache-Control": "no-store"})

        async def vendor(request):
            name = request.path_params["name"]
            if name not in ("three.min.js", "OrbitControls.js", "GLTFLoader.js"):
                raise InputError("文件不存在。", "File not found.", 404)
            return FileResponse((STATIC if name == "GLTFLoader.js" else VENDOR) / name, media_type="text/javascript")

        async def scene(_):
            return await run_in_threadpool(lambda: JSONResponse(self.scene()))

        async def overview(_):
            return JSONResponse(await run_in_threadpool(lambda: self.catalog().overview()))

        async def case(request):
            body = await request.json() if request.method == "POST" else None
            if request.method == "POST" and not isinstance(body, dict):
                raise InputError("请求无效。", "Invalid request.")
            return JSONResponse(await run_in_threadpool(self.detail, request.path_params["unit"], body))

        async def geometry(request):
            return JSONResponse(await run_in_threadpool(self.geometry, request.path_params["unit"], request.path_params["rid"]))

        async def history(request):
            p = request.path_params
            lang = request.query_params.get("lang", "en")
            if lang not in LOCALES:
                raise InputError("语言无效。", "Unsupported language.")
            return await run_in_threadpool(self.history_page, p["unit"], p["rid"], p["asset"], lang)

        async def prepare(request):
            unit = request.path_params["unit"]
            body = await request.json()
            if not isinstance(body, dict):
                raise InputError("请求无效。", "Invalid request.")
            locale = body.get("locale", "en")
            if self.official:
                url = await run_in_threadpool(self.open_building, unit, locale, body.get("runId"))
                return JSONResponse({"url": url})
            await run_in_threadpool(lambda: self.catalog().prepare(unit, locale))
            return JSONResponse({"url": "/?" + urlencode({"unit": unit, "lang": locale})})

        async def export(request):
            from .parcel_export import build_snapshot
            locale = request.query_params.get("lang", "en")
            if locale not in LOCALES:
                raise InputError("语言无效。", "Unsupported language.")
            path = await run_in_threadpool(lambda: build_snapshot(self.catalog(), self.scene(), locale))
            return FileResponse(path, media_type="application/zip", filename="Kowloon-Bay-Sim-BIM.zip",
                                background=BackgroundTask(path.unlink, missing_ok=True))

        return [Route("/parcel", page), Route("/static/parcel-vendor/{name}", vendor),
                Route("/api/parcel/scene", scene), Route("/api/parcel/overview", overview),
                Route("/api/parcel/case/{unit}", case, methods=["GET", "POST"]),
                Route("/api/parcel/geometry/{unit}/{rid}", geometry),
                *record_routes("/api/parcel/history/{unit}/{rid}/trace", history_source),
                Route("/api/parcel/history/{unit}/{rid}/{asset}", history),
                Route("/api/parcel/prepare/{unit}", prepare, methods=["POST"]), Route("/api/parcel/export", export)]
