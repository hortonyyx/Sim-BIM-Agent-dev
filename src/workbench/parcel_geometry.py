"""Project a finished single-building delivery back into its original parcel GLB frame."""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

import numpy as np
from shapely import constrained_delaunay_triangles, union_all
from shapely.errors import GEOSException
from shapely.geometry import Polygon

from src.agent.geometry.mesh_bim_frame import source_to_observation, validate_mesh_frame
from src.agent.geometry.source_bim import source_view_geometry
from src.agent.geometry.surfaces import polygon_normal
from src.agent.roles import ROOM_TYPES, normalize
from .storage import InputError, inside, read_json


@lru_cache(maxsize=128)
def _mesh_digest(path: Path, stamp: tuple) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _triangulate(rings):
    """Triangulate on the dominant plane, preserving all original 3-D vertices and holes."""
    normal = polygon_normal(rings[0])
    if np.linalg.norm(normal) == 0:
        return []
    axes = [i for i in range(3) if i != np.abs(normal).argmax()]
    lookup = {(point[axes[0]], point[axes[1]]): tuple(point) for ring in rings for point in ring}
    flat = [[(p[axes[0]], p[axes[1]]) for p in ring] for ring in rings]
    polygon = Polygon(flat[0], flat[1:])
    return [[lookup[xy] for xy in tri.exterior.coords[:-1]]
            for tri in constrained_delaunay_triangles(polygon).geoms]


@lru_cache(maxsize=12)
def _project(source_bytes, model_id, mesh_hash):
    source = json.loads(source_bytes)
    frame = validate_mesh_frame(source["mesh_frame"])
    if frame["mesh_sha256"] != mesh_hash or source["source_model_sha256"] != model_id:
        return None
    # This is the single-building viewer's validated projection, including partial contacts,
    # holes for apertures, and the rules for physically open or uncertain enclosure regions.
    display = source_view_geometry(source)
    point_ids, triangles, edges = {}, defaultdict(list), set()
    # Keep one indexed mesh per kind. Palette entries line up with its triangles
    # and use the same pinned room catalogue as the standard zone viewer.
    roles = display.get("roles") or {}
    palette = defaultdict(list)

    def point_id(point):
        key = tuple(point)
        return point_ids.setdefault(key, len(point_ids))

    def add_face(kind, ring, holes=(), segments=(), color=None):
        for triangle in _triangulate([ring, *holes]):
            triangles[kind].extend(point_id(p) for p in triangle)
            if color is not None:
                palette[kind].append(color)
        for a, b in segments:
            edges.add(tuple(sorted((point_id(a), point_id(b)))))

    for surface in display["surfaces"]:
        for part in display["display_surface_parts"][surface["name"]]:
            if part.get("duplicate_at_rest"):
                continue
            kind = "wall" if surface["type"] == "Wall" else "slab"
            if part.get("enclosure_condition") == "unknown":
                kind = "uncertain"
            role = normalize(roles.get(surface.get("zone")))
            color = ROOM_TYPES.get(role, ROOM_TYPES["unknown"])["color"] if roles else "#ffffff"
            add_face(kind, part["verts"], part["holes"], part["edge_segments"],
                     color if kind != "uncertain" else None)
    for window in display["windows"]:
        add_face("window", window["verts"])
    for opening in display["openings"]:
        if opening.get("partner") and opening["name"] > opening["partner"]:
            continue
        kind = "door" if opening["kind"] == "door" else "passage"
        if opening["state"] != "closed":
            kind += "_open"
        ring = opening["verts"]
        add_face(kind, ring, segments=zip(ring, ring[1:] + ring[:1]))

    if not triangles["wall"] or not triangles["slab"]:
        return None
    zup = source_to_observation(list(point_ids), frame, observation_yaw=0)
    # GLB scene -> observation used (x,-z,y). Scene node transforms were already
    # applied there; reapplying GLB origins here would displace the building.
    world = zup[:, [0, 2, 1]].copy()
    world[:, 2] *= -1
    if not np.isfinite(world).all():
        return None
    # Orthographic silhouette in the parcel plane, deduplicating repeated floors.
    indexes = np.array(triangles["slab"]).reshape(-1, 3)
    rings = {tuple(sorted(map(tuple, triangle))) for triangle in world[indexes][:, :, [0, 2]].round(3)}
    outline = union_all([poly for ring in rings if (poly := Polygon(ring)).area > 1e-5])
    footprints = [list(poly.exterior.coords)[:-1] for poly in getattr(outline, "geoms", [outline])
                  if poly.geom_type == "Polygon" and not poly.is_empty]
    return {"modelId": model_id, "positions": world.round(4).ravel().tolist(), "footprints": footprints,
            "triangles": dict(triangles), "colors": dict(palette), "edges": [i for edge in sorted(edges) for i in edge],
            "bounds": [world.min(axis=0).tolist(), world.max(axis=0).tolist()]}


def _near_unit(actual, expected):
    box = np.asarray(expected, dtype=float)
    if box.shape != (2, 3) or not np.isfinite(box).all():
        return False
    extent = box[1] - box[0]
    measured = np.asarray(actual)
    # A grossly misplaced, partial, or wrong-scale delivery should keep showing the GLB.
    # Allow ordinary reconstruction differences without moving or fitting any geometry.
    return bool((extent > 0).all() and ((measured[1]-measured[0]) >= 0.5*extent).all()
                and (abs(measured - box) <= np.maximum(2., 0.25*extent)).all())


def geometry_for_run(run_dir: Path, unit: dict) -> dict | None:
    """Return compact indexed geometry for a verified, plausibly placed delivery."""
    run_dir = Path(run_dir).resolve()
    try:
        mesh_hash = (unit.get("sha256_full_resolution") or unit.get("sha256")
                     or unit.get("sourceSha256") or unit.get("meshSha256"))
        if not mesh_hash or read_json(inside(run_dir, "status.json"))["status"] != "completed":
            return None
        terminal = read_json(inside(run_dir, "production/control/terminal.json"))
        proof = terminal["proof"]
        candidate = proof["candidate"]
        if (terminal.get("delivered") is not True or proof.get("origin") != "domain_tool"
                or proof.get("tool_name") != "finish_bim" or not re.fullmatch(r"candidate_[0-9]+", candidate)):
            return None
        inputs = read_json(inside(run_dir, "input.json"))
        assets = [a for b in inputs["blocks"] for a in b["assets"] if a["kind"] == "mesh"]
        if len(assets) != 1 or assets[0]["sha256"] != mesh_hash:
            return None
        mesh = inside(inside(run_dir, "inputs/mesh"), assets[0]["file"])
        if inside(run_dir, assets[0]["path"]) != mesh:
            return None
        stat = mesh.stat()
        if _mesh_digest(mesh, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)) != mesh_hash:
            return None
        name = candidate + "/source_model.json"
        source = inside(run_dir, "production/private/dsh/work/bim/" + name).read_bytes()
        if hashlib.sha256(source).hexdigest() != proof["artifact_sha256"][name]:
            return None
        geometry = _project(source, proof["source_model_sha256"], mesh_hash)
        if geometry and _near_unit(geometry["bounds"], unit["bounds"]):
            return {"unit": unit["id"], **geometry}
    except (InputError, OSError, KeyError, ValueError, TypeError, AttributeError, IndexError,
            OverflowError, GEOSException):
        return None
    return None
