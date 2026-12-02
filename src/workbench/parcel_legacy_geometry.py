"""Import a historical viewer using its original mesh registration and an exact GLB translation."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import io
import json
from pathlib import Path
import re
import struct

import numpy as np
import trimesh

from src.agent.geometry.mesh_bim_frame import source_to_observation, validate_mesh_frame
from src.agent.geometry.mesh_observation import _validate_self_contained_glb
from src.agent.geometry.source_model import _digest
from .parcel_geometry import _near_unit, _triangulate


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _geometry_signature(path):
    """Compare world-space triangle corners, winding, UVs and texture assignment after a translation."""
    _validate_self_contained_glb(path)
    raw = path.read_bytes()
    json_size = struct.unpack_from("<I", raw, 12)[0]
    scene_json = json.loads(raw[20:20+json_size])
    payload = memoryview(raw)[28+json_size:]
    image_hashes = []
    for image in scene_json["images"]:
        view = scene_json["bufferViews"][image["bufferView"]]
        start = view.get("byteOffset", 0)
        image_hashes.append(_sha(payload[start:start+view["byteLength"]]))
    textures = {}
    for mat in scene_json["materials"]:
        reference = mat.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        if reference is not None:
            texture = scene_json["textures"][reference["index"]]
            digest = image_hashes[texture["source"]]
            if mat["name"] in textures and textures[mat["name"]] != digest:
                raise ValueError("Ambiguous historical material name")
            textures[mat["name"]] = digest
    scene = trimesh.load(io.BytesIO(raw), file_type="glb", force="scene", process=False)
    pieces, used = [], []
    for node in scene.graph.nodes_geometry:
        transform, name = scene.graph.get(node)
        mesh = scene.geometry[name]
        positions = trimesh.transform_points(mesh.vertices,transform)[mesh.faces]
        uv = np.asarray(mesh.visual.uv)[mesh.faces]
        if not np.isfinite(positions).all() or not np.isfinite(uv).all():
            raise ValueError("Non-finite mesh coordinates")
        pieces.append((textures[mesh.visual.material.name],positions,uv))
        used.append(positions.reshape(-1,3))
    points = np.concatenate(used)
    bounds = np.stack((points.min(axis=0),points.max(axis=0)))
    faces = Counter()
    for texture, positions, uv in pieces:
        corners = np.concatenate((positions - bounds[0], uv),axis=2)
        for triangle in corners:
            ring = tuple(map(tuple,triangle))
            # Cyclic permutations preserve winding. A multiset preserves duplicate faces.
            faces[(texture,min(ring,ring[1:]+ring[:1],ring[2:]+ring[:2]))] += 1
    ids = {node["name"] for node in scene_json["nodes"] if
           re.fullmatch(r"B[0-9A-Z]{10,}", node.get("name",""))}
    return _sha(raw),ids,sorted(image_hashes),bounds,faces


def _placement(original_glb, parcel_glb, unit):
    original, ori_ids, ori_images, ori_box, ori_faces = _geometry_signature(original_glb)
    parcel, site_ids, site_images, site_box, site_faces = _geometry_signature(parcel_glb)
    if parcel != unit["sha256_full_resolution"] or ori_ids != site_ids or site_ids != set(unit["source_object_ids"]):
        raise ValueError("Parcel identity or official source object IDs do not match")
    if not np.allclose(site_box,unit["bounds"],rtol=0,atol=0.001):
        raise ValueError("Parcel mesh and manifest bounds differ")
    if not ori_faces or ori_faces != site_faces or ori_images != site_images:
        raise ValueError("Historical and parcel triangle geometry, UVs or textures differ")
    return {"originalGlbSha256":original, "parcelGlbSha256":parcel, "sourceObjectIds":sorted(site_ids),
            "matchedTriangles":sum(site_faces.values()), "matchedTextures":site_images,
            "translationYUpM":(site_box[0]-ori_box[0]).tolist(), "maxMeshVertexErrorM":0.}


def _drawn_geometry(display,frame,shift):
    point_ids,triangles,edges = {},defaultdict(list),set()

    def index(point):
        return point_ids.setdefault(tuple(point),len(point_ids))

    def add_face(kind, outer, holes=()):
        rings = [outer,*holes]
        for triangle in _triangulate(rings):
            triangles[kind].extend(index(point) for point in triangle)
        for ring in rings:
            for a,b in zip(ring,ring[1:]+ring[:1]):
                edges.add(tuple(sorted((index(a),index(b)))))

    boundary_types = {"Wall":"wall","Floor":"slab","Ceiling":"slab","Roof":"slab"}
    for face in display["surfaces"]:
        for patch in display["visible_wall_parts"][face["name"]]:
            if not patch.get("duplicate_at_rest"):
                add_face(boundary_types[face["type"]],patch["verts"],patch.get("holes",[]))
    for window in display["windows"]:
        add_face("window",window["verts"])
    for opening in display["openings"]:
        if opening.get("partner") and opening["name"] > opening["partner"]:
            continue
        if opening["kind"] == "door" and opening.get("state") == "closed":
            add_face("door",opening["verts"])
    if not triangles["wall"] or not triangles["slab"]:
        raise ValueError("The historical viewer has no building geometry")
    zup = source_to_observation(list(point_ids),frame,observation_yaw=0)
    world = zup[:,[0,2,1]].copy()
    world[:,2] *= -1
    world += shift
    if not np.isfinite(world).all():
        raise ValueError("Invalid historical viewer positions")
    return {"positions":world.round(4).ravel().tolist(),"triangles":dict(triangles),
            "edges":[i for edge in sorted(edges) for i in edge],
            "bounds":[world.min(axis=0).tolist(),world.max(axis=0).tolist()]}


def project_legacy_delivery(*,source_model: Path,viewer: Path,original_glb: Path,parcel_glb: Path,unit: dict):
    """Return (parcel geometry, placement proof). No workspace or modern finish record is created."""
    try:
        proof = _placement(Path(original_glb),Path(parcel_glb),unit)
        source_bytes = Path(source_model).read_bytes()
        source = json.loads(source_bytes)
        model_id = source["source_model_sha256"]
        if source.get("schema_version") not in {"source_bim_v2","source_bim_v3"} or _digest(
                {k:v for k,v in source.items() if k != "source_model_sha256"}) != model_id:
            raise ValueError("Invalid historical source identity")
        frame = validate_mesh_frame(source["mesh_frame"])
        if frame["mesh_sha256"] != proof["originalGlbSha256"]:
            raise ValueError("The BIM frame references another source GLB")
        viewer_bytes = Path(viewer).read_bytes()
        match = re.search(rb"<script>window\.GEO\s*=\s*(\{.*?\});?\s*</script>",viewer_bytes,re.S)
        if match is None:
            raise ValueError("No embedded display geometry")
        display = json.loads(match[1])
        embedded = display["source_model"]
        if any(embedded.get(key) != value for key,value in source.items()):
            raise ValueError("Historical viewer and source model differ")
        if any(display["textured_mesh"]["mesh_frame"].get(k) != frame[k]
               for k in ("mesh_sha256","yaw_degrees","translation_m")):
            raise ValueError("Historical viewer registered a different source mesh")
        geometry = _drawn_geometry(display,frame,proof["translationYUpM"])
        if not _near_unit(geometry["bounds"],unit["bounds"]):
            raise ValueError("BIM bounds inconsistent with original parcel unit")
        geometry.update(unit=unit["id"],modelId=model_id)
        proof.update(schema="sim-bim.historical-placement.v1",unit=unit["id"],modelId=model_id,
                     sourceFileSha256=_sha(source_bytes),viewerSha256=_sha(viewer_bytes),
                     meshFrame=frame,validationStatus=source.get("validation",{}).get("status"),
                     maxBimBoundsDifferenceM=float(np.abs(np.asarray(geometry["bounds"])-unit["bounds"]).max()))
        return geometry,proof
    except (KeyError, TypeError, IndexError, AttributeError, OSError, struct.error) as exc:
        raise ValueError("Incomplete historical projection evidence") from exc
