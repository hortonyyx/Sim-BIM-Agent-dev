import hashlib
import json

import numpy as np
import pytest
from shapely.geometry import Polygon
import trimesh

from src.agent.geometry.source_bim import build_source_bim
from src.agent.geometry.source_model import _digest
from src.agent.roles import ROOM_TYPES
from src.workbench.parcel_geometry import _triangulate, geometry_for_run
from test_source_bim import three_rooms


@pytest.fixture
def delivery(tmp_path):
    def save(relative, data):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    mesh = trimesh.creation.box(extents=(6, 3, 6))
    mesh.apply_translation((-1, -3.5, 0))
    glb = mesh.export(file_type="glb")
    mesh_hash = hashlib.sha256(glb).hexdigest()
    file = tmp_path / "inputs/mesh/test.glb"
    file.parent.mkdir(parents=True)
    file.write_bytes(glb)
    source = build_source_bim(three_rooms())
    source.pop("source_model_sha256")
    source["mesh_frame"] = dict(mesh_sha256=mesh_hash, translation_m=[3,4,5], yaw_degrees=90,
                                reason="Quarter turn used by test", source_refs=["fixture"])
    source["source_model_sha256"] = _digest(source)
    name = "candidate_01/source_model.json"
    path = save("production/private/dsh/work/bim/" + name, source)
    save("production/control/terminal.json", {"delivered": True, "proof": {
        "origin": "domain_tool", "tool_name": "finish_bim", "candidate": "candidate_01",
        "source_model_sha256": source["source_model_sha256"],
        "artifact_sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest()}}})
    save("status.json", {"status":"completed"})
    save("input.json", {"blocks":[{"assets":[{"file":"test.glb", "path":"inputs/mesh/test.glb",
                                               "kind":"mesh", "sha256":mesh_hash}]}]})
    unit = {"id":"KB-005", "sha256_full_resolution":mesh_hash, "bounds":mesh.bounds.tolist()}
    return tmp_path, unit, path, file


def test_delivered_model_registered_without_fitting_or_recentering(delivery):
    directory, unit, _, _ = delivery
    data = geometry_for_run(directory, unit)
    assert data["unit"] == unit["id"]
    np.testing.assert_allclose(data["bounds"], [[-4,-5,-3], [2,-2,3]], atol=1e-8)
    positions = np.asarray(data["positions"]).reshape(-1,3)
    window = positions[data["triangles"]["window"]]
    # West window in the fixture has source x=0, y=1..2, z=1..2.
    np.testing.assert_allclose(window.min(axis=0), [-3,-4,-3])
    np.testing.assert_allclose(window.max(axis=0), [-2,-3,-3])
    assert len(data["triangles"]["wall"]) and len(data["edges"])
    for kind in ("wall", "slab"):
        assert len(data["colors"][kind]) * 3 == len(data["triangles"][kind])
        assert set(data["colors"][kind]) == {ROOM_TYPES["office"]["color"]}
    assert sum(Polygon(loop).area for loop in data["footprints"]) == pytest.approx(36)


def test_mismatched_geometry_does_not_replace_original(delivery):
    directory, unit, source, mesh = delivery
    assert geometry_for_run(directory, {**unit, "bounds":[[100,100,100], [106,103,106]]}) is None
    assert geometry_for_run(directory, {**unit, "sha256_full_resolution":"0"*64}) is None
    assert geometry_for_run(directory, unit)
    original = source.read_bytes()
    source.write_bytes(original + b" ")
    assert geometry_for_run(directory, unit) is None
    source.write_bytes(original)
    mesh.write_bytes(b"changed")
    assert geometry_for_run(directory, unit) is None


def test_facade_apertures_remain_holes_in_triangulated_wall():
    wall = [[8,0,0], [8,5,0], [8,5,4], [8,0,4]]
    window = [[8,2,1], [8,3,1], [8,3,2], [8,2,2]]
    triangles = _triangulate([wall,window])
    aperture = Polygon([p[1:] for p in window])
    polygons = [Polygon([p[1:] for p in triangle]) for triangle in triangles]
    assert sum(face.area for face in polygons) == pytest.approx(19)
    assert all(face.intersection(aperture).area == 0 for face in polygons)
