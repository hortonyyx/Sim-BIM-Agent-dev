"""Meaningful boundaries for the small offline check selector."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.dev import check
from tests import check_selection


def test_default_selection_excludes_archive_and_node_imports():
    selected = check.select("fast", [], None)
    assert selected
    assert all(check_selection.inventory()[path]["group"] == "fast" for path in selected)
    assert "tests/test_runtime_responses_integration.py" in selected
    assert "tests/test_harness_stage0_history.py" not in selected
    assert "tests/test_role_end_to_end.py" not in selected
    assert check_selection.unclassified() == []


def test_explicit_current_node_can_run_but_unknown_test_is_rejected():
    assert check.select("targeted", ["tests/test_role_end_to_end.py"], None) == ["tests/test_role_end_to_end.py"]
    with pytest.raises(ValueError, match="select a test module explicitly"):
        check.select("targeted", ["tests/test_harness_stage0_history.py"], None)


def test_all_runs_every_registered_module_under_node(monkeypatch, tmp_path, capsys):
    def run(command, *, cwd, env):
        assert env["SIM_BIM_TEST_SCOPE"] == "node"
        assert "no_billed_gate" in command
        assert command[command.index("-q") + 1:] == sorted(check_selection.inventory())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.main(["all", "--workers", "2", "--cache-root", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"all: {len(check_selection.inventory())} modules; workers=2; offline network guard active"
    assert lines[1].startswith(f"Evidence cache: {tmp_path}")


def test_all_rejects_partial_selections_and_incomplete_inventory(monkeypatch):
    with pytest.raises(ValueError, match="full inventory"):
        check.select("all", ["tests/test_check_workflow.py"], None)
    with pytest.raises(ValueError, match="full inventory"):
        check.select("all", [], ["src/agent_runtime/budget.py"])
    monkeypatch.setattr(check, "unclassified", lambda: ["tests/test_new.py"])
    with pytest.raises(ValueError, match="unclassified tests: tests/test_new.py"):
        check.select("all", [], None)
    monkeypatch.setattr(check, "unclassified", lambda: [])
    monkeypatch.setattr(check, "inventory", lambda: {})
    with pytest.raises(ValueError, match="inventory is empty"):
        check.select("all", [], None)
    monkeypatch.setattr(check, "inventory", lambda: {"tests/test_deleted.py": {}})
    with pytest.raises(ValueError, match="missing registered tests: tests/test_deleted.py"):
        check.select("all", [], None)


def test_default_new_test_is_reported_and_explicit_selection_is_allowed(monkeypatch, tmp_path):
    import tests.conftest as hooks
    root = tmp_path / "repository"
    new = root / "tests/test_new_contract.py"
    new.parent.mkdir(parents=True)
    new.write_text("def test_new(): pass\n", encoding="utf-8")
    monkeypatch.setattr(hooks, "ROOT", root)
    monkeypatch.setattr(hooks, "inventory", lambda: {})
    monkeypatch.delenv("SIM_BIM_TEST_SCOPE", raising=False)
    config = SimpleNamespace(args=["tests"], invocation_params=SimpleNamespace(dir=root))
    with pytest.raises(pytest.UsageError, match="Unclassified test"):
        hooks.pytest_ignore_collect(new, config)
    config.args = ["tests/test_new_contract.py"]
    with pytest.warns(pytest.PytestWarning, match="selected explicitly"):
        assert hooks.pytest_ignore_collect(new, config) is False


@pytest.mark.parametrize("override", [False, True])
def test_check_command_retains_gate_and_places_all_temporary_output_in_cache(monkeypatch, tmp_path, override):
    monkeypatch.setattr(check, "ROOT", tmp_path / "project with spaces/repo")
    cache = tmp_path / "override" if override else check.ROOT.parent / "cache/pytest"
    options = ["--cache-root", str(cache)] if override else []
    seen = {}
    def run(command, *, cwd, env):
        seen.update(command=command, cwd=cwd, env=env)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.main(["fast", *options]) == 0
    command, env = seen["command"], seen["env"]
    assert command[command.index("-n") + 1] == "0"
    assert "no_billed_gate" in command
    assert [command[i + 1] for i, arg in enumerate(command) if arg == "-o"] == ["tmp_path_retention_policy=failed"]
    assert env["PYTHONPATH"] == str(check.ROOT)
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert Path(env["TEMP"]).parent == cache
    assert Path(command[command.index("--basetemp") + 1]) == Path(env["TEMP"]) / "temp"


def test_smoke_uses_workspace_paths_and_resolves_installed_harness(tmp_path, monkeypatch):
    from scripts.dev import smoke_dsh_delivery as smoke

    project = tmp_path / "project with spaces"
    monkeypatch.setattr(smoke, "ROOT", project / "repo")
    fixture = project / smoke.FIXTURE
    fixture.mkdir(parents=True)
    executable = tmp_path / "DeepSeek Harness.exe"
    executable.touch()
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources/app.asar").touch()
    monkeypatch.setenv("SIM_BIM_DSH_EXECUTABLE", str(executable))
    default = smoke.parse_args([])
    assert default.fixture == fixture and default.cache_root == project / "cache"
    assert default.dsh_executable == executable

    monkeypatch.setenv("SIM_BIM_DSH_EXECUTABLE", str(tmp_path / "missing.exe"))
    custom = smoke.parse_args(["--fixture", str(project / "cases"),
                               "--dsh-executable", str(executable), "--cache-root", str(tmp_path / "evidence")])
    assert custom.dsh_executable == executable and custom.fixture == project / "cases"
    assert custom.cache_root == tmp_path / "evidence"
    with pytest.raises(SystemExit):
        smoke.parse_args(["--dsh-executable", str(executable), "--cache-root", str(fixture / "nested")])
