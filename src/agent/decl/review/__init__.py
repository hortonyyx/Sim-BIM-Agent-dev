"""对照图在独立的引擎进程里生成。"""
import json
from pathlib import Path


def generate(run, out):
    from scripts.tool_scripts.scaffold_mcp import engine

    out = Path(out).resolve()
    result = engine(run, "review", str(out))
    if result.returncode:
        out.mkdir(parents=True, exist_ok=True)
        (out / "error.txt").write_text(result.stderr, encoding="utf8")
        raise RuntimeError(f"生成对照图失败，请查看 {out / 'error.txt'}")
    return [(caption, out / name) for caption, name in json.loads(result.stdout)]
