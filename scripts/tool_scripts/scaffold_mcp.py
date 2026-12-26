"""Four declaration tools, scoped to one prepared run. No caller-supplied paths."""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import portalocker
from PIL import Image
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from src.utils.save_file import patiently, save_json as _save


def save(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _save(path, value)

ROOT = Path(__file__).resolve().parents[2]
DECL = ROOT / "src/agent/decl"
PREVIEWS = ("plan.png", "facades.jpg", "core.png")
TEXT = {"type": "string"}
REV = {"type": "integer", "minimum": 0}


def schema(name, description, required, **properties):
    return types.Tool(name=name, description=description, inputSchema={
        "type": "object", "properties": properties,
        "required": required.split(), "additionalProperties": False,
    })


TOOLS = [
    schema("read", "读一份文字，常用 id 是 building.json。资料已在首条消息里，一般不用读；无参数给目录。", "",
           id=TEXT),
    schema("view", "落地后 area 为米 [x0,y0,x1,y1]，id 用 W/E/S/N 或 plan；落笔前用文件 id。"
           "文件 id 用原图左上起像素 box [左,上,右,下]。turn 为顺时针度数。", "id",
           id=TEXT, box={"type": "array", "items": REV, "minItems": 4, "maxItems": 4},
           area={"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
           turn={"type": "number"}),
    schema("write", "首建写整份工作声明并落地，失败保留草稿。rev 取最新稿号，key 每次新写唯一。", "rev key draft",
           rev=REV, key=TEXT, draft={"type": "object"}),
    schema("patch", '只改所指字段并重新落地。例 [{"op":"replace","path":["levels",0,"h"],"value":4}]。'
           '数组从零计，add 用 "-" 追加。rev 取最新稿号，key 每次新改唯一。', "rev key ops",
           rev=REV, key=TEXT, ops={"type": "array", "minItems": 1, "items": {
               "type": "object", "properties": {"op": {"enum": ["add", "replace", "remove"]},
               "path": {"type": "array", "minItems": 1, "items": {"type": ["string", "integer"]}},
               "value": {}}, "required": ["op", "path"], "additionalProperties": False}}),
]


def load(path):
    return json.loads(patiently(path.read_bytes))


def engine(run, *args, check=False):
    # Preload the current checkout before prepare.py looks for sibling checkouts.
    script = DECL / ("check_output.py" if check else "go.py")
    command = [sys.executable, "-B", "-X", "utf8", "-P"]
    if check:
        command.append(str(script))
    elif args and args[0] in ("review", "inspect"):
        command += ["-m", "src.agent.decl.review" + (".inspection" if args[0] == "inspect" else "")]
        args = args[1:]
    else:
        command += ["-m", "scripts.tool_scripts.decl_runner", str(script)]
    return subprocess.run([*command, *args], cwd=run, stdin=subprocess.DEVNULL,
                          capture_output=True, encoding="utf8", errors="replace",
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None,[str(ROOT),os.environ.get('PYTHONPATH')]))})


def patch(draft, ops, notices=None):
    # Protected metadata is checked before any mutation.
    for change in ops:
        path=change.get('path',[])
        if path[:2]==['delivery','revision'] or (path==['delivery'] and ('delivery' in draft or 'revision' in change.get('value',{}))):
            raise ValueError('请定位到 delivery 内的字段，版本号由宿主分配')
    notices = notices if notices is not None else []
    for index,change in enumerate(ops,1):
        try:
            before=len(notices)
            _patch_step(draft, change, notices)
            for note in notices[before:]:note.setdefault('步骤',index)
        except (KeyError,IndexError,TypeError,ValueError) as exc:
            skipped=change.get('op')=='remove' and isinstance(exc,(KeyError,IndexError))
            notices.append(dict(步骤=index,路径=change.get('path'),原因='不存在，已跳过' if skipped else str(exc)))
    return draft


def _patch_step(draft, change, notices):
        op, path = change["op"], change["path"]
        if path[:2] == ["delivery", "revision"]:
            raise ValueError("版本号由宿主分配")
        if path == ["delivery"] and ("delivery" in draft or "revision" in change.get("value", {})):
            raise ValueError("请定位到 delivery 内的字段，版本号由宿主分配")
        obj = draft
        for part in path[:-1]:
            if isinstance(part, int) and part < 0:
                raise ValueError("数组下标从零开始")
            obj = obj[part]
        k = path[-1]
        if isinstance(obj, list):
            if k == "-" and op == "add":
                k = len(obj)
            if type(k) is not int or k < 0:
                raise ValueError("数组下标从零开始")
            if k>=len(obj) and op in ('add','replace'):
                obj.append(change['value']);return
            if k>=len(obj) and op=='remove':
                notices.append(dict(路径=path,原因='不存在，已跳过'));return
        elif not isinstance(obj, dict) or not isinstance(k, str):
            raise ValueError("请定位到对象或数组内")
        if op == "add":
            if isinstance(obj, list):
                obj.insert(k, change["value"])
            else:
                obj[k] = change["value"]
        elif op == "remove":
              if isinstance(obj,dict) and k not in obj:
                  notices.append(dict(路径=path,原因='不存在，已跳过'))
              else:del obj[k]
        elif op == "replace":
            obj[k] = change["value"]
        else:
            raise ValueError("未知操作")
def catalog(run):
    files = {"room_types.json": DECL / "engine/room_types.json"}
    for name in ("building.json", "audit/result.json", "audit/hosts.json", "audit/space_ids.json",
                 "inspection/issues.json",
                 "best/building.json", "uncertainties.json", *PREVIEWS):
        path = run / name
        if path.is_file() and path.resolve().is_relative_to(run):
            files[name] = path
    for path in sorted((run / "pack").rglob("*")):
        if (path.is_file() and path != run / "pack/texture.json" and path.resolve().is_relative_to(run / "pack")
                and path.suffix.lower() in {".jpg", ".png", ".webp", ".md", ".txt", ".json"}):
            files[path.relative_to(run).as_posix()] = path
    for name, original in load(run / "pack/pack.json").get("image_sources", {}).items():
        path = Path(original).resolve()
        if path.is_relative_to(run / "originals") and path.is_file():
            files["pack/raw/images/" + name] = path
    for path in (run/'inspection/batches').rglob('*.jpg'):
        if path.resolve().is_relative_to(run):files[path.relative_to(run).as_posix()]=path
    return files


def picture(path, box=None, turn=0, limit=None):
    fmt = "JPEG" if path.suffix.lower() in (".jpg", ".jpeg") else "PNG"
    if not box and not turn and not limit and path.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return types.ImageContent(type="image", mimeType="image/" + fmt.lower(),
                                  data=base64.b64encode(path.read_bytes()).decode("ascii"))
    with Image.open(path) as im:
        if box:
            x, y, right, bottom = box
            if not (0 <= x < right <= im.width and 0 <= y < bottom <= im.height):
                raise ValueError(f"框超出原图 {im.size}")
            im = im.crop(box)
        if turn:
            im = im.rotate(-turn, expand=True)
        if limit:
            im.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        if im.mode not in ("RGB", "RGBA", "L"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, fmt, **({"quality": 92} if fmt == "JPEG" else {}))
        return types.ImageContent(type="image", mimeType="image/" + fmt.lower(),
                                  data=base64.b64encode(buf.getvalue()).decode("ascii"))


def state(run):
    path = run / "revision.json"
    return load(path) if path.exists() else {"rev": 0, "passed": False, "keys": {}}


def correction(error, draft):
    """Examples are suggestions only. Never change the declaration here."""
    levels = draft.get("levels")
    plans = draft.get("plans")
    plans = plans if isinstance(plans, dict) else {}
    index = re.search(r"levels\[(\d+)\]", error)
    i = int(index[1]) if index else 0
    level = levels[i] if isinstance(levels, list) and i < len(levels) else {}
    level = level if isinstance(level, dict) else {}
    name = next(iter(plans), "base")
    example = {"id": level.get("id") or "G", "plan": name, "h": 3}
    typo = re.search(r"([^\s.：]+)：未识别。改法：核对是否应为 (\w+)", error)
    if typo:
        obj = draft
        path = error[:typo.start()].removeprefix("building.json.")
        for key, n in re.findall(r"([^\[\].]+)|\[(\d+)\]", path):
            if n and isinstance(obj, list) and int(n) < len(obj):
                obj = obj[int(n)]
            elif key and isinstance(obj, dict):
                obj = obj.get(key)
            else:
                break
        if isinstance(obj, dict) and typo[1] in obj:
            if typo[2] in obj:
                return f"已有 {typo[2]}，请核对后去掉多余的 {typo[1]}", {typo[2]: obj[typo[2]]}
            return f"核实后把键 {typo[1]} 改名，保留原值", {typo[2]: obj[typo[1]]}
    if "层高" in error or error.startswith("levels") or "层号重复" in error:
        target = re.search(r"层高，(?:用户要求|材料读到)\s*(\d+(?:\.\d+)?)", error)
        if target:
            example["h"] = float(target[1])
        elif isinstance(level.get("h"), (float, int)) and level["h"] > 0:
            example["h"] = level["h"]
        if isinstance(level.get("plan"), str) and level["plan"] in plans:
            example["plan"] = level["plan"]
        return f"对照第 {i+1} 项模板名，h 写正的米数，重复层号先合并", {"levels": [example]}
    side = re.search(r"(?:facades\.)?([WESN])(?:\[|：|\.)", error)
    if side or re.search("窗|洞口|立面|幕墙", error):
        return "先用一段不跨墙角的窗核位置，再补整排", {
            "facades": {(side[1] if side else "S"): [{"window": [0.9, 2.1], "from": 1, "to": 3,
                                                    "width": 1, "pitch": 2}]}}
    if re.search("抄录|facts|delivery|用户要求|材料读到", error):
        fact = re.search(r"facts\[(\d+)\]", error)
        rows = draft.get("facts")
        if fact and isinstance(rows, list) and int(fact[1]) < len(rows):
            raw = rows[int(fact[1])]
            if isinstance(raw, dict) and raw.get("say") and raw.get("from"):
                sample = {k: raw[k] for k in ("say", "from", "want") if k in raw}
                return "先单独保留原文和出处，核准模型与核数范围后补回 check", {"facts": [sample]}
        return "回看原话，分开写出处和要求，数值对不上要改对应模型，历史会自动保留", {
            "facts": [{"say": "地上一层", "from": "Q1", "want": True, "check": {"floors": 1}}]}
    match = re.search(r"plans\.([^\s.：，]+)", error)
    if match:
        name = match[1]
    if "core" in error or "贯通" in error:
        return "井道单独写在 core，共用层引用同一模板", {
            "plans": {name: {"core": {"梯": ["stair.general", 1, 1, 3, 5]}}}}
    if "未识别" in error:
        return "去掉未识别的键，按示例核对层和模板的拼写", {
            "levels": [example], "plans": {name: {"outline": [0, 0, 8, 6], "rooms": "office.general"}}}
    return "先用闭合外框和一个填满余区的房间定位问题，再逐项补回分隔", {
        "plans": {name: {"outline": [0, 0, 8, 6], "rooms": {"主空间": ["office.general", "rest"]}}}}


def explain_repeats(revision, errors):
    previous = revision.get("streaks", {})
    streaks = revision["streaks"] = {}
    result = []
    for error in errors:
        count = streaks[error] = previous.get(error, 0) + 1
        if count < 3:
            result.append(error)
            continue
        advice, sample = correction(error, revision["pending"])
        result.append(f"{error}。连续 {count} 稿未解。{advice}。"
                      "改写示例（按实际资料替换）" + json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
                      + "。可先删掉这一项定位问题，必需内容和用户要求交稿前要补回。")
    return result


def build(run, revision):
    start = time.monotonic()
    previous_build_seconds = revision.get('build_seconds',0)
    from src.agent import inspection
    inspecting = inspection.enabled(run)
    if inspecting:
        inspection.remember_build(run, revision['rev'])
    report = run / "audit/result.json"
    report.unlink(missing_ok=True)
    for name in PREVIEWS:
        (run / name).unlink(missing_ok=True)
    result = engine(run, "building.json")
    audit = load(report) if report.exists() else {}
    from src.agent import scaffold_closeout as closeout
    guard_path = run/'read/closeout.json'
    candidate = closeout.snapshot(run,audit) if guard_path.exists() else None
    if guard_path.exists() and not closeout.load(guard_path).get('exhausted') and candidate is not None:
        violations = closeout.check(run, load(run/'building.json'), candidate)
        if violations:
            guard = closeout.reject(run, violations)
            # The pending candidate never becomes the new accepted baseline.
            if guard['exhausted']:closeout.retain(run)
            else:save(run/'building.json', revision['closeout_previous'])
            revision['pending'] = load(run/'building.json')
            revision.pop('closeout_previous', None)
            save(run/'revision.json', revision)
            build(run, revision)
            if not guard['exhausted']:
                revision.update(passed=False)
                revision['feedback']['必须改'] = ['收尾底线退回：'+'；'.join(violations)+'。保留已有用途后重交']
                save(run/'revision.json', revision)
            return
    revision.pop('closeout_previous', None)
    errors = list(audit.get("errors", []))
    if result.returncode or not audit.get("published") or not audit.get("ok"):
        if not errors:
            errors.append(result.stderr or "本稿未发布，请核对声明")
    else:
        checked = engine(run, "out", check=True)
        if checked.returncode:
            errors.append(checked.stdout or checked.stderr or "交付包未通过")
    revision["build_seconds"] = round(revision.get("build_seconds", 0) + time.monotonic() - start, 3)
    errors = explain_repeats(revision, errors)
    # The CLI also folds long lists of coordinates into references to the audit.
    short = [line.removeprefix("请看一眼 · ") for line in (result.stdout or "").splitlines()
             if line.startswith("请看一眼 · ")]
    review = short or audit.get("summary", audit.get("review", []))
    pending = [r['path']+'：'+r['reason'] for r in closeout.load(run/'uncertainties.json', [])
               if r.get('status') == '待核对']
    revision.update(passed=not errors, feedback={"必须改": errors, "请看一眼": list(dict.fromkeys(pending+review)) if pending else review[:12],
                    "叠图": [p for p in PREVIEWS if (run / p).is_file()]})
    if inspecting:
        revision['feedback']['改后退步'] = inspection.regressions(run, revision['rev'], audit)
        seconds=round(time.monotonic()-start,3)
        revision['build_seconds']=round(previous_build_seconds+seconds,3)
        revision.setdefault('landing_rounds', []).append(dict(rev=revision['rev'],seconds=seconds,passed=not errors))
    revision.pop("pending", None)
    save(run / "revision.json", revision)


def recover(run):
    revision = state(run)
    if "pending" in revision:
        save(run / "building.json", revision["pending"])
        build(run, revision)
    return revision


def invoke(run, name, args):
    if name not in {tool.name for tool in TOOLS}:
        raise ValueError("未知工具")
    revision = recover(run)
    rev = revision["rev"]
    if name in {"read", "view"}:
        ident = args.get("id")
        if name == "view" and "area" in args:
            area = args["area"]
            if ("box" in args or len(area) != 4 or not all(map(math.isfinite, area))
                    or area[0] >= area[2] or area[1] >= area[3]):
                raise ValueError("请只给递增的米制 area [x0,y0,x1,y1]，不同时给 box")
            image = run / "look.png"
            image.unlink(missing_ok=True)
            result = engine(run, "look", ident, ",".join(map(str, area)))
            if result.returncode or not image.is_file():
                raise ValueError(result.stderr.strip() or "请检查图号、摆法和范围")
            return {"rev": rev, "id": ident, "area": area}, [picture(image, turn=args.get("turn", 0))]
        files = catalog(run)
        if name == "read" and not ident:
            return {"rev": rev, "目录": list(files), "原话": load(run / "pack/intake.json")["said"],
                    "检查": revision.get("feedback")}, []
        if ident not in files:
            raise ValueError("未登记的 id，请先 read 目录")
        path = files[ident]
        is_image = path.suffix.lower() in Image.registered_extensions()
        if is_image != (name == "view"):
            raise ValueError("看图用 view，文字用 read")
        if is_image:
            with Image.open(path) as im:
                size = im.size
            return {"rev": rev, "id": ident, "原图尺寸": list(size)}, [picture(path, args.get("box"), args.get("turn", 0))]
        data = load(path) if path.suffix == ".json" else path.read_text(encoding="utf-8-sig")
        if ident == "pack/pack.json":
            data.pop("input_dir", None)
            data.pop("mesh_path", None)
            data.pop("image_sources", None)
            for item in data.get("inputs", []):
                item["path"] = Path(item["path"]).name
        if ident == "audit/result.json" and isinstance(data, dict) and (run / "job.json").exists() \
                and load(run / "job.json").get("flow_version") == 2:
            # 坐标流水账有几万字，看回执用不上，只给结论。
            data = {k: data[k] for k in ("published", "ok", "errors", "summary", "content") if k in data}
        return {"rev": rev, "id": ident, "内容": data}, []

    key = args["key"]
    if not key:
        raise ValueError("请给非空 key")
    if key in revision["keys"]:
        previous = revision["keys"][key]
        if previous["args"] != args or previous["name"] != name:
            raise ValueError("key 已用于不同参数")
        if previous["rev"] != rev:
            return {"rev": rev, "已执行稿号": previous["rev"]}, []
    else:
        if (run / "completed.json").exists():
            raise ValueError("此版本已交付，请从 Edit 创建子版")
        if args["rev"] != rev:
            raise ValueError("稿号过期，请先 read 当前声明")
        if name == "write" and not (run / "parent.json").exists():
            draft = args["draft"]
        elif name == "patch":
            notices=[]
            draft = patch(load(run / "building.json"), args["ops"],notices)
            revision['patch_notices']=notices
        else:
            raise ValueError("子版只允许 patch")
        from src.agent import inspection
        if inspection.enabled(run):
            draft = dict(draft)
            delivery = dict(draft.get('delivery') or {})
            delivery['title'] = re.sub('首版|复核版|修订版', '', delivery.get('title', '')).strip() or '模型'
            draft['delivery'] = delivery
        from src.agent import scaffold_closeout as closeout
        guard_path = run/'read/closeout.json'
        if guard_path.exists():
            guard = closeout.load(guard_path)
            if guard.get('exhausted'):
                return {"通过": revision["passed"], "rev": rev, "请看一眼": ["收尾已退回两次，保留收尾前底稿；请从 Edit 修改"]}, []
            violations = closeout.check(run, draft)
            if violations:
                guard = closeout.reject(run, violations)
                if guard['exhausted']:
                    closeout.retain(run)
                    revision['pending'] = load(run/'building.json')
                    save(run/'revision.json', revision)
                    revision = recover(run)
                    return {"通过": revision['passed'], "rev": rev, **revision['feedback']}, []
                raise ValueError('收尾底线退回：'+'；'.join(violations)+'。保留这些构件后重交')
        revision["keys"][key] = {"rev": rev + 1, "name": name, "args": args}
        if (run/'read/closeout.json').exists():revision['closeout_previous'] = load(run/'building.json')
        revision.update(rev=rev + 1, passed=False, pending=draft, feedback={})
        save(run / "revision.json", revision)
        revision = recover(run)
    feedback = revision["feedback"]
    if revision.get('patch_notices'):feedback['补丁提示']=revision['patch_notices']
    if (run / "job.json").exists() and load(run / "job.json").get("flow_version") == 2:
        if not revision["passed"]:
            return {"通过": False, "必须改": feedback["必须改"], "补丁提示":revision.get('patch_notices',[]), "改后退步": feedback.get('改后退步',[]), "rev": revision["rev"]}, []
        return {"通过": True, **feedback, "rev": revision["rev"]}, [
            picture(run / p, limit=1600) for p in feedback["叠图"]]
    if revision["passed"] and (run/'read/closeout.json').exists():
        left = load(run/'audit/result.json').get('unit_mismatch')
        if left:
            return {"通过": True, "必须改": [], "单元数还没对上": left, "说明": "能照原图定位就再改一次；确实分不清就直接结束，会记成待核对",
                    "rev": revision["rev"]}, [picture(run / p, limit=1600) for p in feedback["叠图"]]
        # The closing session has one job. Shown the overlays and the look-again list, it kept checking for minutes.
        return {"通过": True, "必须改": [], "说明": "收尾已完成，直接结束，不再查看或修改", "rev": revision["rev"]}, []
    return {"通过": revision["passed"], **feedback, "rev": revision["rev"]}, [
        picture(run / p, limit=1600) for p in feedback["叠图"]]


async def serve(run):
    server = Server("sim_bim")
    looks = 0

    @server.list_tools()
    async def list_tools():
        return TOOLS

    @server.call_tool()
    async def call(name, arguments):
        nonlocal looks
        with portalocker.Lock(run / ".writer", timeout=None):
            try:
                value, images = invoke(run, name, arguments)
                looks = looks + 1 if name in {"read", "view"} else 0
                if looks > 2 and not value["rev"]:
                    value["还没有底稿"] = "已经定下来的先写进去落地，其余下一步接着补。对着叠图改，比在心里推完整栋快。"
                msg = types.TextContent(type="text", text=json.dumps(value, ensure_ascii=False))
                return types.CallToolResult(content=[msg, *images], structuredContent=value)
            except (OSError, KeyError, TypeError, IndexError, ValueError) as exc:
                value = {"通过": False, "必须改": [str(exc)], "rev": state(run)["rev"]}
                return types.CallToolResult(isError=True, structuredContent=value, content=[
                    types.TextContent(type="text", text=json.dumps(value, ensure_ascii=False))])

    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--run", required=True, type=Path)
    folder = parser.parse_args().run.resolve(strict=True)
    if not (folder / "pack/pack.json").is_file():
        parser.error("请先备料")
    if (folder / "read/closeout.json").is_file():
        # The closing check needs geometry. Its numeric library looks at standard input while loading; loaded once
        # messages are being read from there, it never returns.
        import shapely  # noqa: F401
    asyncio.run(serve(folder))
