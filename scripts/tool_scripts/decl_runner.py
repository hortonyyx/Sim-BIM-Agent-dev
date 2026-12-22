"""Isolated engine process. Reuse only the pure geometry step on identical inputs."""
from __future__ import annotations

import gzip
import hashlib
import importlib
import json
from pathlib import Path
import runpy
import sys
import zlib

import scripts.tool_scripts
import src.agent


def cache_key(plan):
    import numpy
    import shapely

    root = Path(src.agent.__file__).parent
    digest = hashlib.sha256()
    digest.update(str((sys.version, numpy.__version__, shapely.__version__)).encode())
    digest.update(Path(__file__).read_bytes())
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    # Preserve mapping order because it may determine generated IDs.
    digest.update(json.dumps(plan, ensure_ascii=False, allow_nan=False).encode())
    return digest.hexdigest()


def cached_compiler(compile_plan):
    def compile_or_reuse(plan):
        path = Path("audit/geometry.json.gz")
        try:
            key = cache_key(plan)
        except (OSError, TypeError, ValueError):
            return compile_plan(plan)
        if path.is_file():
            try:
                with gzip.open(path, "rt", encoding="utf8") as stream:
                    record = json.load(stream)
                if record["key"] == key:
                    return record["model"], {"source_geometry_ready": True, "timings": {"reused": True}}
            except (OSError, EOFError, KeyError, TypeError, ValueError, zlib.error):
                pass
        model, report = compile_plan(plan)
        if report.get("source_geometry_ready"):
            temp = path.with_suffix(".new")
            try:
                with gzip.open(temp, "wt", compresslevel=1, encoding="utf8") as stream:
                    json.dump({"key": key, "model": model}, stream, ensure_ascii=False, allow_nan=False)
                temp.replace(path)
            except (OSError, ValueError, TypeError):
                temp.unlink(missing_ok=True)
        return model, report

    return compile_or_reuse


def main():
    # Resolve the SDK in this checkout before the distribution searches its ancestors.
    scripts.tool_scripts.__path__ = list(scripts.tool_scripts.__path__)
    sys.argv.pop(0)
    script = Path(sys.argv[0])
    engine = script.parent / "engine"
    if sys.argv[1:] == ["building.json"] and (engine / "kernel.py").is_file():
        sys.path.insert(0, str(engine))
        kernel = importlib.import_module("kernel")
        if callable(getattr(kernel, "compile_plan", None)):
            kernel.compile_plan = cached_compiler(kernel.compile_plan)
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
