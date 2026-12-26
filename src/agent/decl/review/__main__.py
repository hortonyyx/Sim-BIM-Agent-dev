"""在引擎的模块路径下读取已发布的稿子。"""
from collections import defaultdict
import json
from pathlib import Path
import sys
from types import SimpleNamespace as Record

import numpy as np
import shapely as sh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import check
import declare
import prepare
from rows import SIDES, raster
from . import draw, iso


def model(building):
    # 成品和备料共用楼轴。按实际标高切分，保留通高房间和并排分部。
    levels = {v["id"]: Record(z=v["z"], names=[], heights=[], doors=[]) for v in building["levels"]}
    for row in building["floors"]:
        level = levels[row["level"]]
        level.names.append(row["label"])
        level.heights.append(row["height"])
    floors = sorted((f for f in levels.values() if f.heights), key=lambda f: f.z)
    rooms = []
    for space in building["spaces"]:
        code = space["function"]
        for section in space["sections"]:
            outline = section["outline"]
            p = sh.Polygon(outline["outer"], outline.get("holes"))
            z = section["z"]
            rooms.append(Record(p=p, z=z, end=round(z+section["height"], 3), code=code,
                                ident=space.get('id',''), name=space.get('name',''),
                                label=declare.TYPES[code]["zh"].split("、")[0]))
    for f in floors:
        f.name = "/".join(dict.fromkeys(f.names))
        f.h = max(f.heights)
        f.rooms = [r for r in rooms if r.z <= f.z < r.end]
    cuts = sorted({v for r in rooms for v in (r.z, r.end)})
    bands = []
    for low, high in zip(cuts, cuts[1:]):
        p = sh.union_all([r.p for r in rooms if r.z <= low < r.end], grid_size=.001)
        if p.is_empty:
            continue
        if bands and bands[-1][1] == low and p.equals(bands[-1][2]):
            bands[-1][1] = high
        else:
            bands.append([low, high, p])

    # 立面基线按墙的外法线定向。室内门只画在平面上。
    normals = {}
    for face in building["facades"]:
        a, b = face["baseline"]
        dx, dy = np.subtract(b, a)
        normals[face["id"]] = np.array([dy, -dx]) / np.hypot(dx, dy)
    exterior = {r["id"]: normals[r["facade"]] for face in building["faces"] for r in face["regions"]
                if r["boundary"] == "outdoor" and "facade" in r}
    ops = []
    for opening in building["openings"]:
        kind = "void" if opening["kind"] == "open" else opening["kind"]
        v = np.asarray(opening["polygon"]["outer"])
        z, end = v[:, 2].min(), v[:, 2].max()
        if end == z:
            continue
        axis = v[:, np.ptp(v[:, :2], axis=0).argmax()]
        line = v[[axis.argmin(), axis.argmax()], :2]
        f = next((f for f in reversed(floors) if f.z <= z), floors[0])
        if kind == "door":
            f.doors.append(line)
        normal = exterior.get(opening["regions"][0])
        if normal is None:
            continue
        w = np.linalg.norm(line[1]-line[0])
        h = end-z
        if kind == "window" and (h >= .85*f.h or w >= 6 and h >= .72*f.h or w >= 15 and h >= .5*f.h):
            kind = "glazing"
        ops.append(Record(kind=kind, actual_kind=opening['kind'], ident=opening.get('id',''),
                          normal=normal, v=v, line=line, z=z, w=w, h=h))
    return Record(floors=floors, rooms=rooms, bands=bands, ops=ops)


def facts(data, audit):
    lines = ["# 稿子清单", "", "长度用米，面积用平方米。通高房间计入穿过的楼层。", "",
             "|层|层底|层高|用途 间数/面积|", "|---|---:|---:|---|"]
    for f in data.floors:
        areas = defaultdict(list)
        for r in f.rooms:
            areas[r.label].append(r.p.area)
        uses = "，".join(f"{k} {len(v)}/{sum(v):.1f}" for k, v in sorted(areas.items()))
        heights = "/".join(f"{h:g}" for h in dict.fromkeys(f.heights))
        lines.append(f"|{f.name}|{f.z:g}|{heights}|{uses}|")
    if audit.get("bands"):
        lines += ["", "## 立面和层数（看图核实）"]
    for row in audit.get("bands", []):
        low, high = row["z"]
        count = str(row["bands"]) if row["low"] == row["bands"] else f"{row['low']}–{row['bands']}"
        lines.append(f"- {''.join(row['sides'])} 面 {low:g}–{high:g} 米，{row['kind']} {count} 排，"
                     f"间距 {row['rise']:.2f} 米，稿子 {len(row['levels'])} 层。")
    lines += ["", "## 对外门和敞口（底边中点 X、Y、Z，宽 × 高）"]
    for o in sorted(data.ops, key=lambda o: o.z):
        if o.kind in ("door", "void"):
            x, y = o.line.mean(0)
            side = check.SIDE[check.direction(*o.normal)]
            lines.append(f"- {side}面{'门' if o.kind == 'door' else '敞口'} "
                         f"({x:.2f}, {y:.2f}, {o.z:.2f}) {o.w:.2f} × {o.h:.2f}")
    lines += ["", "## 井梯（中心 X、Y，起止标高）"]
    for r in sorted(data.rooms, key=lambda r: r.z):
        if r.code.startswith(("shaft.", "stair.")):
            lines.append(f"- {r.label} {check.point(r.p)}，{r.z:g}–{r.end:g} 米")
    return "\n".join(lines) + "\n"


def generate(run, out):
    out.mkdir(parents=True, exist_ok=True)
    folder = run / "pack"
    pack = prepare.read(folder / "pack.json")
    data = model(prepare.read(run / "out/building.json"))
    (out / "facts.md").write_text(facts(data, prepare.read(run / "audit/result.json")), encoding="utf8")
    images = []
    if pack["drawings"]:
        images.extend(draw.plans(data, folder, pack, prepare.read(run / "building.json"), out))
    ground, facades = [], []
    for name in SIDES:
        path = raster(folder, name)
        if path.exists():
            first, full = draw.elevation(data, pack["bounds"], path, name, out)
            ground.append(first)
            facades.append(full)
    images.extend(ground + facades)
    if (folder / "texture.json.gz").exists():
        images.append(iso.render(data, folder, out))
    if pack["outlines"]:
        images.append(draw.shape(data, pack["outlines"], out))
    images.extend(draw.floors(data, out))
    return images


if __name__ == "__main__":
    print(json.dumps(generate(Path.cwd(), Path(sys.argv[1])), ensure_ascii=False))
