# Offline checks

Run from the repository root with the development environment active.
Append `--list` to inspect the selection without collecting tests.

| Command | Coverage |
| --- | --- |
| `python -B -m scripts.dev.check` | Fast checks by default. |
| `python -B -m scripts.dev.check targeted tests/test_release_paths.py` | Explicit registered modules or pytest node IDs. |
| `python -B -m scripts.dev.check targeted --changed src/agent_runtime/budget.py` | Import and path mapping, falling back to the node suite for uncertain mappings. |
| `python -B -m scripts.dev.check node` | Fast and integration checks. Optional targeted modules remain separate. |
| `python -B -m scripts.dev.check all --workers 2` | Every registered module, including targeted checks and node mutation matrices. |

Register new test modules in [check_groups.json](check_groups.json) by contract
and dependencies before selecting them. The full run rejects missing or stale
entries, an empty inventory, and filters such as paths or `--changed`.
Every scope loads `no_billed_gate` before collection. Live-model checks require
separate explicit authorization and stay disabled with these commands.

Each run creates a directory in `../cache/pytest` beside the repository.
It contains `results.xml` and temporary files. Use `--cache-root` with an
absolute development cache path to override the location. Bytecode and the
repository pytest cache are disabled. `--workers` accepts 0 (default), 1 or 2.

`fixtures/role_current` contains only the selected 17 original images and validated
plan/elevation artifacts needed for local geometry, orchestration and recovery.
It does not contain full runs, simulation results or model streams, and it does
not establish autonomous reading quality.

Retired one-off constraints include old source byte/AST equality, migration
configuration comparison pairs, fixed historical registry ordering, captured
parameter equality, and renderer source-vocabulary locks. Current timeout,
route/schema, budget, recovery and no-answer import boundaries remain checked.
