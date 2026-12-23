"""Sync the engine distribution without importing experiments or their case data."""
from pathlib import Path
import argparse
import shutil
from uuid import uuid4

TARGET = Path(__file__).resolve().parents[2] / "src/agent/decl"
PARTS = ("engine", "go.py", "check_output.py", "agent_brief.md")
OWN = ("review", "check_brief.md")  # Maintained here, absent from the experiment folders.
TEXT = {".py", ".md", ".json", ".js", ".css", ".html", ".txt"}


def sync(source: Path):
    source = source.resolve(strict=True)
    if source == TARGET or source.is_relative_to(TARGET) or TARGET.is_relative_to(source):
        raise ValueError("源目录与目标重叠")
    # A tempfile directory carries owner-only access, and a rename would keep it.
    staging = TARGET.parents[2] / "tmp" / f"decl-{uuid4().hex}"
    staging.mkdir(parents=True)
    try:
        new = staging / "decl"
        old = staging / "previous"
        new.mkdir()
        for name in (*PARTS, *OWN):
            path = (TARGET if name in OWN else source) / name
            if name in ("engine", "review"):
                shutil.copytree(path, new / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                shutil.copy2(path, new / name)
        # Match .gitattributes, since release fingerprints hash raw bytes.
        for path in new.rglob("*"):
            if path.is_file() and path.suffix in TEXT | {".ps1"}:
                data = path.read_bytes().replace(b"\r\n", b"\n")
                path.write_bytes(data.replace(b"\n", b"\r\n") if path.suffix == ".ps1" else data)
        for name in ("go.py", "strict.py", "intake.py", "room_types.json"):
            if not (new / "engine" / name).is_file():
                raise ValueError(f"引擎缺件 {name}")
        if TARGET.exists():
            TARGET.rename(old)
        try:
            new.rename(TARGET)
        except OSError:
            if old.exists():
                old.rename(TARGET)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    print(TARGET)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    sync(parser.parse_args().source)
