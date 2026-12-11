"""Export a self-contained, read-only parcel review with its public run records."""
from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from src.agent.viewer_publication import VIEWER_FILENAME
from .parcel_geometry import geometry_for_run
from .storage import ROOT, inside
from .trace import trace_page


STATIC = Path(__file__).with_name("static")
VENDOR = ROOT / "scripts/tool_scripts/vendor"
SCRIPTS = {
    "parcel-vendor/three.min.js": VENDOR / "three.min.js",
    "parcel-vendor/OrbitControls.js": VENDOR / "OrbitControls.js",
    "parcel-vendor/GLTFLoader.js": STATIC / "GLTFLoader.js",
    **{file: STATIC / file for file in ("parcel-i18n.js", "parcel-basemap.js", "parcel-scene.js", "parcel.js")},
}


def _inline_json(data):
    # The HTML parser recognizes </script> even inside a valid JSON string.
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")


def _index(payload):
    html = (STATIC / "parcel.html").read_text("utf-8")
    html = html.replace('<link rel="stylesheet" href="/static/parcel.css">',
                        "<style>" + (STATIC / "parcel.css").read_text("utf-8") + "</style>")
    html = html.replace('href="/api/parcel/export?lang=en" download', "hidden")
    html = html.replace("</head>", "<script>window.ParcelOffline=" + _inline_json(payload) + ";</script></head>")

    def inline(match):
        script = SCRIPTS[match[1]].read_text("utf-8")
        script = re.sub("</script", lambda _: r"<\/script", script, flags=re.I)
        return "<script>" + script + "</script>"

    return re.sub(r'<script src="/static/([^"]+)"></script>', inline, html)


def render_run_page(payload, template=None):
    if template is None:
        template = (STATIC / "parcel-offline-run.html").read_text("utf-8")
    return template.replace("/*__RUN_PAYLOAD__*/null", _inline_json(payload))


def _trajectory(directory, *, observe_only=False):
    events = {}
    cursor = None
    while True:
        page = trace_page(directory, cursor, observe_only=observe_only)
        for event in page["events"]:
            events.setdefault(event["id"], {}).update(event)
        if not page["more"]:
            return {"events": list(events.values()), "meta": page["meta"]}
        if page["cursor"] == cursor:
            raise ValueError("The run trace did not advance.")
        cursor = page["cursor"]


def build_snapshot(catalog, scene, locale="en") -> Path:
    """Return a closed temporary ZIP. The download response owns its subsequent cleanup."""
    if locale not in ("en", "zh-CN"):
        raise ValueError("Unsupported snapshot language.")
    template = (STATIC / "parcel-offline-run.html").read_text("utf-8")
    cases, geometry, summaries = {}, {}, []
    with tempfile.NamedTemporaryFile(suffix=".zip", prefix="sim-bim-parcel-", delete=False) as pending:
        result = Path(pending.name)
    try:
        with ZipFile(result, "w", compression=ZIP_DEFLATED, compresslevel=4, allowZip64=True) as archive:
            for unit in catalog.units():
                identity = unit["id"]
                case = catalog.case(identity)
                cases[identity] = case
                summaries.append({k: v for k, v in case.items() if k != "roots"})
                history = catalog.history(identity) if any(
                    node.get("historical") for branch in case["roots"] for node in branch["nodes"]
                ) else None
                for branch in case["roots"]:
                    for node in branch["nodes"]:
                        run_id = node["id"]
                        registered = bool(node.get("historical"))
                        directory = None if registered else catalog.run(identity, run_id)
                        prefix = f"runs/{identity}/{run_id}/"
                        node["traceUrl"] = prefix + "trace.html"
                        if node["modelReady"]:
                            path = history.artifact(run_id, VIEWER_FILENAME) if registered else inside(directory, VIEWER_FILENAME)
                            archive.write(path, prefix + VIEWER_FILENAME)
                            node["modelUrl"] = prefix + "model.html"
                        base = {"unit": identity, "node": node, "locale": locale, "rootId": branch["id"],
                                "parentTrace": any(n["id"] == node["parentId"] for n in branch["nodes"])}
                        if node["modelReady"]:
                            page = render_run_page({**base, "view": "model"}, template)
                            archive.writestr(prefix + "model.html", page)
                        trace = history.trajectory(run_id) if registered else _trajectory(directory, observe_only=catalog.official)
                        payload = {**base, "view": "trace", **trace}
                        archive.writestr(prefix + "trace.html", render_run_page(payload, template))
                        if run_id == case["nodeId"]:
                            model = history.geometry(run_id) if registered else geometry_for_run(directory, unit)
                            if model:
                                geometry[identity] = model
            archive.writestr("index.html", _index({"scene": scene, "overview": {"cases": summaries},
                                                   "cases": cases, "geometry": geometry, "locale": locale}))
        return result
    except BaseException:
        result.unlink(missing_ok=True)
        raise
