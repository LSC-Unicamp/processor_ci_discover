# DIS-P2D-006 — Fail closed when Bubblewrap cannot start at runtime

**Task:** Add one bounded runtime preflight for the existing preparation Bubblewrap builder. Roadmap gate: Phase 2D runtime fail-closed prerequisite. Worker ID `DIS-P2D-006`. Work only in `/home/gabcro/orca/workspaces/processor_ci_discover/hippocamp`. Allowed edits: `processor_discover/core/preparation_isolation.py` and `tests/test_preparation_isolation.py`; no other files, commits or branch movement. Target 10–20 minutes. Do not touch Inspector, producers, report/config schemas or the canonical config resolver.

**Exact source and decision:** `build_preparation_sandbox_argv(argv, repo_root, config_root, scratch_root, *, bwrap_path=None)` only checks that the backend file is executable; it returns argv without executing. Existing tests execute harmless commands through a real backend, but there is no production function that classifies a backend which exists yet cannot establish user/mount namespaces. `core/config_generator.py::_handle_dependency_manager` still executes Bender checkout/flist and FuseSoC setup directly with `subprocess.run(...capture_output=True...)`; routing those unbounded calls now is outside this ticket. Add a preflight that invokes only `/bin/true` inside the builder's sandbox and raises the existing `IsolationUnavailable` on any runtime failure. This must not execute repository code or create outputs. A future bounded adapter must also classify failure of its *actual* command; a successful preflight alone does not certify that later commands will run.

**Exact interface and algorithm:** Add `require_preparation_sandbox_runtime(repo_root: Path, config_root: Path, scratch_root: Path, *, bwrap_path: str | None = None) -> None` in `preparation_isolation.py`, near `build_preparation_sandbox_argv`. No new result class. Pseudocode:

```python
probe_argv = build_preparation_sandbox_argv(
    ["/bin/true"], repo_root, config_root, scratch_root, bwrap_path=bwrap_path
)
try:
    result = subprocess.run(
        probe_argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=5, check=False,
    )
except (OSError, subprocess.TimeoutExpired) as exc:
    raise IsolationUnavailable("preparation sandbox runtime unavailable") from exc
if result.returncode != 0:
    raise IsolationUnavailable(
        f"preparation sandbox runtime unavailable (exit {result.returncode})"
    )
```

Import `subprocess`. Keep builder `ValueError` for invalid roots/argv and builder `IsolationUnavailable` for missing backend; do not reinterpret them. Do not fall back to running `/bin/true` or another command on the host. Document that the preflight has a fixed five-second wall timeout, discards all output, and proves only current backend availability. Keep the builder argv and artifact digest helper unchanged. Do not add a second network or filesystem matrix.

**Risk and tiny validation budget:** High because a backend that exists but fails at runtime must be blocked. Add one test to the existing `tests/test_preparation_isolation.py`: make a `tmp_path / "failing-bwrap"` executable shell script containing `#!/bin/sh\nexit 42\n`; use `_roots(tmp_path)`, call `require_preparation_sandbox_runtime(..., bwrap_path=str(fake))`, and assert `IsolationUnavailable` with exit `42`. This file exists and is executable, so it exercises runtime failure rather than the already-tested missing-backend branch. The existing real Bubblewrap tests cover successful execution of builder commands; no duplicate positive probe test. Run only `python -m pytest -q tests/test_preparation_isolation.py --tb=short` and `git diff --check`, reporting exact exits and pass/skip/fail counts. Supervisor reviews code/evidence, rerunning if a correction or feature checkpoint requires it; no broad suite.

**Deferred gates and completion:** This preflight does not enforce output/time/resource bounds on repository commands, stage sources, collect post-exit artifacts, route a producer, publish a blocked report or prove complete Phase 2D/2A isolation. Send one ORCA `worker_done` with launch task/dispatch IDs, changed files, exact commands/results, elapsed implementation/test time if available and blockers. Use ORCA `ask` if blocked; do not wait at a local prompt. Do not commit.
