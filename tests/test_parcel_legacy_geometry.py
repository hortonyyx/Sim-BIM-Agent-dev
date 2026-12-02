import hashlib
import json

import numpy as np
import pytest
import trimesh
from PIL import Image

from src.agent.geometry.source_bim import build_source_bim, source_view_geometry
from src.agent.geometry.source_model import _digest
from src.workbench.parcel_legacy_geometry import project_legacy_delivery
from test_source_bim import three_rooms


OFFICIAL_ID = "B1234567890123A0"
SHIFT = np.array([67.25, 1.5, -31.125])


def make_glb(path, shift, *, reverse=False, texture=(200, 30, 10), adjust_uv=False):
    mesh = trimesh.creation.box(extents=(6, 3, 6))
    mesh.apply_translation([-1, -3.5, 0])
    material = trimesh.visual.material.PBRMaterial(name="brick", baseColorTexture=Image.new("RGB", (2,2), texture))
    uv = np.zeros((len(mesh.vertices),2))
    if adjust_uv:
        uv[0,0] = 0.5
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=material)
    if reverse:
        mesh.faces[0] = mesh.faces[0][::-1]
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name=OFFICIAL_ID, transform=trimesh.transformations.translation_matrix(shift))
    raw = scene.export(file_type="glb")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def files(tmp_path):
    original = tmp_path/"original.glb"
    parcel = tmp_path/"parcel.glb"
    old_hash = make_glb(original, [0,0,0])
    site_hash = make_glb(parcel, SHIFT)
    source = build_source_bim(three_rooms())
    source.pop("source_model_sha256")
    source["mesh_frame"] = {"mesh_sha256":old_hash,"yaw_degrees":90,"translation_m":[3,4,5],
                            "reason":"Known quarter turn", "source_refs":["fixture"]}
    source["source_model_sha256"] = _digest(source)
    src = tmp_path/"source_model.json"
    src.write_text(json.dumps(source), encoding="utf-8")
    display = source_view_geometry(source)
    display["visible_wall_parts"] = display.pop("display_surface_parts")
    display["textured_mesh"] = {"mesh_frame":source["mesh_frame"]}
    viewer = tmp_path/"delivery.html"
    viewer.write_text("<script>window.GEO="+json.dumps(display)+";</script>", encoding="utf-8")
    return dict(source_model=src, viewer=viewer, original_glb=original, parcel_glb=parcel,
                unit={"id":"KB-072","sha256_full_resolution":site_hash,"source_object_ids":[OFFICIAL_ID],
                      "bounds":(np.array([[-4,-5,-3],[2,-2,3]])+SHIFT).tolist()})


def test_historical_frames_apply_in_order_and_prove_matching_faces(files):
    geometry, proof = project_legacy_delivery(**files)
    assert geometry["unit"] == "KB-072" and proof["matchedTriangles"] == 12
    np.testing.assert_array_equal(proof["translationYUpM"], SHIFT)
    np.testing.assert_allclose(geometry["bounds"], files["unit"]["bounds"], atol=1e-9)
    points = np.array(geometry["positions"]).reshape(-1,3)[geometry["triangles"]["window"]]
    np.testing.assert_allclose(points.min(axis=0), SHIFT+[-3,-4,-3], atol=1e-8)
    assert proof["originalGlbSha256"] != proof["parcelGlbSha256"]


@pytest.mark.parametrize("change", [{"reverse":True}, {"texture":(10,20,80)}, {"adjust_uv":True}])
def test_same_bounds_do_not_imply_matching_triangle_and_texture_evidence(files, change):
    files["unit"]["sha256_full_resolution"] = make_glb(files["parcel_glb"],SHIFT,**change)
    with pytest.raises(ValueError,match="triangle geometry, UVs or textures differ"):
        project_legacy_delivery(**files)


def test_historical_source_must_be_bound_to_the_supplied_viewer(files):
    path = files["source_model"]
    source = json.loads(path.read_bytes())
    source.pop("source_model_sha256")
    source["mesh_frame"]["yaw_degrees"] = 45
    source["source_model_sha256"] = _digest(source)
    path.write_text(json.dumps(source), encoding="utf8")
    with pytest.raises(ValueError,match="viewer and source model differ"):
        project_legacy_delivery(**files)
