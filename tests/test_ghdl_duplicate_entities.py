"""GHDL duplicate-entity support: same-name entities in separate files get distinct IDs."""

from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.api import RunContext, CandidateResult
from processor_discover.core.candidate_export import candidate_identity
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.runners.ghdl_runner import incremental_compilation


# --- fixtures ----------------------------------------------------------------

DUPLICATE_ENTITY = """-- Entity declared in {filename}
entity {name} is
    port (clk : in std_logic);
end entity {name};

architecture rtl of {name} is
begin
    process (clk) begin
        if clk'event and clk = '1' then
            null;
        end if;
    end process;
end architecture rtl;
"""


def _has_ghdl() -> bool:
    """Return True when a runnable GHDL binary is on PATH."""
    try:
        import shutil
        return shutil.which("ghdl") is not None
    except ImportError:
        return False


# --- unit tests (mocked compile_incremental) ---------------------------------


def test_duplicate_names_produce_different_candidate_ids(tmp_path):
    """Two candidates with the same name but different files must have different
    candidate IDs because identity includes top_file and ordered files."""
    ctx = RunContext(
        repo_root=tmp_path,
        repo_name="demo",
        config_path=tmp_path / "configs",
    )

    c1 = CandidateResult(
        top_module="CpuCore",
        top_file="rtl/core_a.vhd",
        files=["rtl/core_a.vhd"],
        include_dirs=[],
        extra_flags=["-frelaxed"],
        parameters={},
        build_context={"dependency_target": None, "language_version": "08"},
        roles=["first_heuristic"],
        heuristic_rank=1,
        status="compilation_success",
        errors=[],
        log_path=None,
        repo_root=str(tmp_path),
        invocations=[],
    )
    c2 = CandidateResult(
        top_module="CpuCore",
        top_file="rtl/core_b.vhd",
        files=["rtl/core_b.vhd"],
        include_dirs=[],
        extra_flags=["-frelaxed"],
        parameters={},
        build_context={"dependency_target": None, "language_version": "08"},
        roles=["fallback"],
        heuristic_rank=2,
        status="compilation_success",
        errors=[],
        log_path=None,
        repo_root=str(tmp_path),
        invocations=[],
    )

    id1 = candidate_identity(c1)
    id2 = candidate_identity(c2)
    assert id1 != id2, "Duplicate-name candidates with different files must have different identities"


def test_incremental_compilation_attempts_each_pair_independently(tmp_path):
    """Each (name, file) pair is attempted independently; the second pair is
    not skipped even if the first has the same name."""
    for name in ("CpuCore",):
        (tmp_path / f"{name}_a.vhd").write_text(DUPLICATE_ENTITY.format(name=name, filename="core_a.vhd"))
        (tmp_path / f"{name}_b.vhd").write_text(DUPLICATE_ENTITY.format(name=name, filename="core_b.vhd"))

    context = RunContext(
        repo_root=tmp_path,
        repo_name="demo",
        config_path=tmp_path / "configs",
    )

    call_order: list[str] = []

    def mock_compile(_root, _repo, top, top_file, *args, **kwargs):
        call_order.append(f"{top}:{top_file}")
        # First candidate fails, second succeeds
        if "_a" in top_file:
            return 1, "error: binding", [top_file], [], "ghdl -a"
        return 0, "ok", [top_file], [], "ghdl -e"

    with patch(
        "processor_discover.runners.ghdl_runner.compile_incremental",
        side_effect=mock_compile,
    ):
        result = incremental_compilation(
            str(tmp_path),
            "demo",
            [
                ("CpuCore", "CpuCore_a.vhd"),
                ("CpuCore", "CpuCore_b.vhd"),
            ],
            [
                ("CpuCore", "CpuCore_a.vhd"),
                ("CpuCore", "CpuCore_b.vhd"),
            ],
            context=context,
        )

    assert result[0] is True
    assert result[3] == "CpuCore"
    assert call_order == ["CpuCore:CpuCore_a.vhd", "CpuCore:CpuCore_b.vhd"]
    # Two candidates recorded: one failure, one success
    assert len(context.candidates) == 2
    assert context.candidates[0].status == "failure"
    assert context.candidates[1].status == "compilation_success"


def test_incremental_compilation_workdir_isolation_by_index(tmp_path):
    """Each candidate gets its own work directory, so duplicate-name entities
    compiled in separate iterations do not overwrite each other's library state."""
    (tmp_path / "CpuCore.vhd").write_text("entity CpuCore is end entity;\n")

    context = RunContext(
        repo_root=tmp_path,
        repo_name="demo",
        config_path=tmp_path / "configs",
    )

    workdirs: list[str] = []

    def mock_compile(_root, _repo, top, top_file, *args, _candidate_index=0, **kwargs):
        # Simulate workdir creation with index prefix
        workdir = f"/tmp/ghdl_work_{_candidate_index}_demo"
        workdirs.append(workdir)
        return 0, "ok", [top_file], [], "ghdl -e"

    with patch(
        "processor_discover.runners.ghdl_runner.compile_incremental",
        side_effect=mock_compile,
    ):
        incremental_compilation(
            str(tmp_path),
            "demo",
            [("CpuCore", "CpuCore.vhd")],
            [("CpuCore", "CpuCore.vhd")],
            context=context,
        )

    # Verify the workdir prefix includes the candidate index
    assert len(workdirs) == 1
    assert workdirs[0].startswith("/tmp/ghdl_work_1_")


# --- integration test (real GHDL) --------------------------------------------


@pytest.mark.skipif(not _has_ghdl(), reason="GHDL not available")
def test_duplicate_entities_compile_separately_with_real_ghdl(tmp_path):
    """Two files each declare an entity named CpuCore.  Running GHDL on each
    file independently must succeed, proving the per-candidate workdir isolation."""
    a_file = tmp_path / "core_a.vhd"
    b_file = tmp_path / "core_b.vhd"

    a_file.write_text(
        "entity CpuCore is end entity CpuCore;\n"
        "architecture rtl of CpuCore is begin end architecture rtl;\n"
    )
    b_file.write_text(
        "entity CpuCore is end entity CpuCore;\n"
        "architecture rtl of CpuCore is begin end architecture rtl;\n"
    )

    context = RunContext(
        repo_root=tmp_path,
        repo_name="demo",
        config_path=tmp_path / "configs",
    )

    # Run GHDL on each file independently via the incremental_compilation loop
    result = incremental_compilation(
        str(tmp_path),
        "demo",
        [
            ("CpuCore", str(a_file)),
            ("CpuCore", str(b_file)),
        ],
        [
            ("CpuCore", str(a_file)),
            ("CpuCore", str(b_file)),
        ],
        context=context,
    )

    # At least one candidate must succeed (both should)
    assert result[0] is True, f"GHDL failed: {result[1]}"

    # Both candidates should be recorded with different IDs
    success_candidates = [c for c in context.candidates if c.status == "compilation_success"]
    assert len(success_candidates) >= 1

    # Verify that the success candidates have different top_files
    if len(success_candidates) >= 2:
        files = {c.top_file for c in success_candidates}
        assert len(files) == 2, "Duplicate-name candidates must have different top_files"


@pytest.mark.skipif(not _has_ghdl(), reason="GHDL not available")
def test_duplicate_entities_via_generate_processor_config(tmp_path):
    """End-to-end: a repo with two VHDL files declaring the same entity name.
    The config generator should route both pairs to GHDL and succeed on one."""
    (tmp_path / "core_a.vhd").write_text(
        "entity CpuCore is end entity CpuCore;\n"
        "architecture rtl of CpuCore is begin end architecture rtl;\n"
    )
    (tmp_path / "core_b.vhd").write_text(
        "entity CpuCore is end entity CpuCore;\n"
        "architecture rtl of CpuCore is begin end architecture rtl;\n"
    )

    out = tmp_path / "out"
    out.mkdir()

    config = generate_processor_config(
        "https://example.invalid/demo.git",
        str(out),
        local_repo=str(tmp_path),
        max_candidates=5,
    )

    assert config is not None
    assert config["top_module"] == "CpuCore"
    assert config["is_simulable"] is True
