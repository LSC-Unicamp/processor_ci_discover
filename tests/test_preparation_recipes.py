"""Focused tests for the preparation-recipe proposal module.

Tests cover:
* EvidenceReader safety (symlink rejection, byte cap, relative paths)
* Makefile parsing (targets, variables, includes, default target)
* Shell script parsing (help text, source refs, env vars, commands)
* Config file parsing (VEER-style sections, key-value pairs)
* propose_recipes end-to-end (multiple evidence, missing files)
* propose_single_recipe convenience wrapper
* Data model serialization (to_dict)
* Status classification (proposed, unknown, unsupported)
"""

import hashlib
import os
import shlex
import stat
import tempfile
from pathlib import Path

import pytest

from processor_discover.generation.preparation_recipes import (
    EvidenceMissing,
    EvidenceReader,
    EvidenceRejected,
    PreparationRecipeProposal,
    PreparationRecipeSet,
    _config_to_recipe,
    _makefile_to_recipe,
    _parse_config_file,
    _parse_makefile,
    _parse_shell_script,
    _read_bounded_file,
    _safe_relative_path,
    _shell_script_to_recipe,
    propose_recipes,
    propose_single_recipe,
)


# ---------------------------------------------------------------------------
# EvidenceReader tests
# ---------------------------------------------------------------------------

class TestEvidenceReaderSafety:
    """Tests for EvidenceReader safety constraints."""

    def test_reader_requires_valid_directory(self, tmp_path):
        non_dir = tmp_path / "not_a_dir"
        non_dir.write_text("hello")
        with pytest.raises(EvidenceRejected, match="not a directory"):
            EvidenceReader(non_dir)

    def test_reader_rejects_file_path(self, tmp_path):
        non_dir = tmp_path / "not_a_dir"
        non_dir.write_text("hello")
        with pytest.raises(EvidenceRejected, match="not a directory"):
            EvidenceReader(non_dir)

    def test_reader_rejects_nonexistent_path(self, tmp_path):
        with pytest.raises(EvidenceRejected, match="not a valid directory"):
            EvidenceReader(tmp_path / "does_not_exist")

    def test_reader_rejects_invalid_max_bytes(self, tmp_path):
        with pytest.raises(EvidenceRejected, match="max_bytes"):
            EvidenceReader(tmp_path, max_bytes=-1)
        with pytest.raises(EvidenceRejected, match="max_bytes"):
            EvidenceReader(tmp_path, max_bytes=0)
        with pytest.raises(EvidenceRejected, match="max_bytes"):
            EvidenceReader(tmp_path, max_bytes=True)
        with pytest.raises(EvidenceRejected, match="max_bytes"):
            EvidenceReader(tmp_path, max_bytes="100")

    def test_read_rejects_symlink(self, tmp_path):
        real_file = tmp_path / "real.txt"
        real_file.write_text("hello")
        link = tmp_path / "link.txt"
        link.symlink_to(real_file)
        reader = EvidenceReader(tmp_path)
        with pytest.raises(EvidenceRejected, match="symlink"):
            reader.read("link.txt")

    def test_read_rejects_absolute_path(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        with pytest.raises(EvidenceRejected, match="escapes"):
            reader.read("/etc/passwd")

    def test_read_rejects_dotdot(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        with pytest.raises(EvidenceRejected, match="escapes"):
            reader.read("../etc/passwd")

    def test_read_rejects_empty_path(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        with pytest.raises(EvidenceRejected, match="non-empty"):
            reader.read("")

    def test_read_rejects_nul_bytes(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        with pytest.raises(EvidenceRejected, match="control"):
            reader.read("file\x00.txt")

    def test_read_bounded_size(self, tmp_path):
        reader = EvidenceReader(tmp_path, max_bytes=10)
        big_file = tmp_path / "big.txt"
        big_file.write_text("x" * 100)
        with pytest.raises(EvidenceRejected, match="exceeds"):
            reader.read("big.txt")

    def test_read_returns_content(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        test_file = tmp_path / "test.txt"
        test_file.write_text("hello world")
        assert reader.read("test.txt") == b"hello world"

    def test_read_optional_returns_none_for_missing(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        assert reader.read_optional("missing.txt") is None

    def test_read_optional_returns_none_for_symlink(self, tmp_path):
        real_file = tmp_path / "real.txt"
        real_file.write_text("hello")
        link = tmp_path / "link.txt"
        link.symlink_to(real_file)
        reader = EvidenceReader(tmp_path)
        assert reader.read_optional("link.txt") is None

    def test_digest_returns_sha256(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        test_file = tmp_path / "digest.txt"
        test_file.write_text("hello")
        expected = hashlib.sha256(b"hello").hexdigest()
        assert reader.digest("digest.txt") == expected

    def test_digest_returns_none_for_missing(self, tmp_path):
        reader = EvidenceReader(tmp_path)
        assert reader.digest("missing.txt") is None


# ---------------------------------------------------------------------------
# Safety path tests
# ---------------------------------------------------------------------------

class TestSafeRelativePath:
    """Tests for _safe_relative_path."""

    def test_accepts_valid_relative(self, tmp_path):
        path = tmp_path / "valid.txt"
        path.write_text("content")
        assert _safe_relative_path(tmp_path, "valid.txt") == "valid.txt"

    def test_rejects_absolute(self, tmp_path):
        with pytest.raises(EvidenceRejected, match="escapes"):
            _safe_relative_path(tmp_path, "/etc/passwd")

    def test_rejects_dotdot(self, tmp_path):
        with pytest.raises(EvidenceRejected, match="escapes"):
            _safe_relative_path(tmp_path, "../etc/passwd")

    def test_rejects_empty(self, tmp_path):
        with pytest.raises(EvidenceRejected, match="non-empty"):
            _safe_relative_path(tmp_path, "")

    def test_rejects_symlink(self, tmp_path):
        real = tmp_path / "real.txt"
        real.write_text("content")
        link = tmp_path / "link.txt"
        link.symlink_to(real)
        with pytest.raises(EvidenceRejected, match="symlink"):
            _safe_relative_path(tmp_path, "link.txt")

    def test_rejects_symlink_in_path(self, tmp_path):
        (tmp_path / "subdir").mkdir()
        real = tmp_path / "subdir" / "real.txt"
        real.write_text("content")
        link_dir = tmp_path / "linkdir"
        link_dir.symlink_to(tmp_path / "subdir")
        with pytest.raises(EvidenceRejected, match="symlink"):
            _safe_relative_path(tmp_path, "linkdir/real.txt")


# ---------------------------------------------------------------------------
# Makefile parser tests
# ---------------------------------------------------------------------------

class TestMakefileParser:
    """Tests for _parse_makefile and _makefile_to_recipe."""

    def test_parse_basic_targets(self):
        content = b"all:\n\techo all\n\nclean:\n\techo clean\n"
        result = _parse_makefile(content)
        assert result["targets"] == ["all", "clean"]
        assert result["default_target"] == "all"

    def test_parse_variables(self):
        content = b"CC = gcc\nCFLAGS = -Wall\nSRC = main.c\n"
        result = _parse_makefile(content)
        assert result["variables"]["CC"] == "gcc"
        assert result["variables"]["CFLAGS"] == "-Wall"
        assert result["variables"]["SRC"] == "main.c"

    def test_parse_includes(self):
        content = b"include config.mk\ninclude ../common.mk\n"
        result = _parse_makefile(content)
        assert "config.mk" in result["includes"]
        assert "../common.mk" in result["includes"]

    def test_parse_no_targets(self):
        content = b"# Just a comment\n\nCC = gcc\n"
        result = _parse_makefile(content)
        assert result["targets"] == []
        assert result["default_target"] is None

    def test_parse_pattern_rules_skipped(self):
        content = b"%.o: %.c\n\tgcc -c $< -o $@\n"
        result = _parse_makefile(content)
        assert result["targets"] == []

    def test_parse_special_targets_skipped(self):
        content = b".PHONY: all clean\nall:\n\techo ok\n"
        result = _parse_makefile(content)
        assert ".PHONY" not in result["targets"]
        assert "all" in result["targets"]

    def test_makefile_to_recipe_proposed(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("CC = gcc\nCFLAGS = -Wall\n\nall:\n\techo ok\n")
        reader = EvidenceReader(tmp_path)
        proposal = _makefile_to_recipe(reader, "Makefile", recipe_id="test-001")
        assert proposal.status == "proposed"
        assert proposal.candidate_argv == ("make", "all")
        assert proposal.source_ref is not None
        assert proposal.required_env == ()

    def test_makefile_include_and_assignments_are_not_recipe_requirements(self, tmp_path):
        (tmp_path / "Makefile").write_text(
            "OUTDIR = target\nCC = gcc\ninclude generated.mk\nall:\n\t@true\n"
        )
        proposal = _makefile_to_recipe(EvidenceReader(tmp_path), "Makefile", recipe_id="make")
        assert proposal.status == "proposed"
        assert proposal.required_env == ()
        assert proposal.include_dirs == ()
        assert proposal.source_files == ()
        assert proposal.evidence_files == ("Makefile",)
        assert proposal.source_ref == hashlib.sha256((tmp_path / "Makefile").read_bytes()).hexdigest()

    def test_makefile_to_recipe_unknown_no_target(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("# Only variables\nCC = gcc\n")
        reader = EvidenceReader(tmp_path)
        proposal = _makefile_to_recipe(reader, "Makefile", recipe_id="test-002")
        assert proposal.status == "unknown"
        assert proposal.reason == "no default target found in Makefile"
        assert "candidate_argv" in proposal.unresolved

    def test_makefile_to_recipe_serializes(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("all:\n\techo ok\n")
        reader = EvidenceReader(tmp_path)
        proposal = _makefile_to_recipe(reader, "Makefile", recipe_id="test-003")
        d = proposal.to_dict()
        assert d["recipe_id"] == "test-003"
        assert d["recipe_kind"] == "makefile"
        assert d["status"] == "proposed"
        assert d["candidate_argv"] == ["make", "all"]
        assert d["source_ref"] is not None


# ---------------------------------------------------------------------------
# Shell script parser tests
# ---------------------------------------------------------------------------

class TestShellScriptParser:
    """Tests for _parse_shell_script and _shell_script_to_recipe."""

    def test_parse_help_text(self):
        content = b"""#!/bin/bash
# --help: Build the project
#   Usage: build.sh [options]
#   Options:
#     --clean    Clean build artifacts
"""
        result = _parse_shell_script(content)
        assert "Build the project" in result["help_text"]
        assert "Usage:" in result["help_text"]

    def test_parse_source_refs(self):
        content = b'#!/bin/bash\nsource config.sh\n. utils.sh\n'
        result = _parse_shell_script(content)
        assert "config.sh" in result["sources"]
        assert "utils.sh" in result["sources"]

    def test_parse_env_vars(self):
        content = b'#!/bin/bash\nexport CC=gcc\nexport CFLAGS="-Wall"\n'
        result = _parse_shell_script(content)
        assert "CC" in result["env_vars"]
        assert "CFLAGS" in result["env_vars"]

    def test_parse_commands(self):
        content = b'#!/bin/bash\nmake -j4\n'
        result = _parse_shell_script(content)
        assert ("make", "-j4") in result["commands"]

    def test_parse_no_commands(self):
        content = b'#!/bin/bash\necho "Hello"\n'
        result = _parse_shell_script(content)
        assert result["commands"] == []

    def test_shell_script_to_recipe_proposed(self, tmp_path):
        script = tmp_path / "build.sh"
        script.write_text("#!/bin/bash\n# --help: Build project\nmake\n")
        reader = EvidenceReader(tmp_path)
        proposal = _shell_script_to_recipe(reader, "build.sh", recipe_id="test-004")
        assert proposal.status == "proposed"
        assert proposal.candidate_argv == ("make",)
        assert proposal.source_ref is not None

    def test_shell_script_to_recipe_unknown_no_cmd(self, tmp_path):
        script = tmp_path / "build.sh"
        script.write_text("#!/bin/bash\necho hello\n")
        reader = EvidenceReader(tmp_path)
        proposal = _shell_script_to_recipe(reader, "build.sh", recipe_id="test-005")
        assert proposal.status == "unknown"
        assert "candidate_argv" in proposal.unresolved

    @pytest.mark.parametrize("line", [
        "make rtl CONFIG=foo", "make -j 4 rtl", "make 'rtl target'",
    ])
    def test_shell_preserves_literal_argv(self, tmp_path, line):
        (tmp_path / "build.sh").write_text("#!/bin/sh\n" + line + "\n")
        proposal = _shell_script_to_recipe(EvidenceReader(tmp_path), "build.sh", recipe_id="shell")
        assert proposal.status == "proposed"
        assert proposal.candidate_argv == tuple(shlex.split(line))

    @pytest.mark.parametrize("line", [
        "make rtl && echo done", "make $TARGET", "make $(echo rtl)",
        "make rtl; rm -rf build", "make rtl | tee log", "make *.v",
    ])
    def test_shell_constructs_remain_unknown(self, tmp_path, line):
        (tmp_path / "build.sh").write_text("#!/bin/sh\n" + line + "\n")
        proposal = _shell_script_to_recipe(EvidenceReader(tmp_path), "build.sh", recipe_id="shell")
        assert proposal.status == "unknown"
        assert proposal.candidate_argv == ()

    def test_multiple_shell_build_commands_are_ambiguous(self, tmp_path):
        (tmp_path / "build.sh").write_text("make rtl\nmake sim\n")
        proposal = _shell_script_to_recipe(EvidenceReader(tmp_path), "build.sh", recipe_id="shell")
        assert proposal.status == "unknown"
        assert proposal.candidate_argv == ()

    @pytest.mark.parametrize("prefix", ["cd src", "export MODE=rtl", "source config.sh", "set -e"])
    def test_shell_context_changes_remain_unknown(self, tmp_path, prefix):
        (tmp_path / "build.sh").write_text(f"#!/bin/sh\n{prefix}\nmake rtl\n")
        proposal = _shell_script_to_recipe(EvidenceReader(tmp_path), "build.sh", recipe_id="shell")
        assert proposal.status == "unknown"
        assert proposal.candidate_argv == ()
        assert proposal.required_env == ()


# ---------------------------------------------------------------------------
# Config file parser tests
# ---------------------------------------------------------------------------

class TestConfigFileParser:
    """Tests for _parse_config_file and _config_to_recipe."""

    def test_parse_bracket_sections(self):
        content = b"[build]\ncommand = make\nsrcdir = src\n\n[env]\nROOT = /opt\n"
        result = _parse_config_file(content)
        assert "build" in result["sections"]
        assert "env" in result["sections"]
        assert result["sections"]["build"] == [("command", "make"), ("srcdir", "src")]
        assert result["sections"]["env"] == [("ROOT", "/opt")]

    def test_parse_brace_sections(self):
        content = b"build {\ncommand = make\n}\n"
        result = _parse_config_file(content)
        assert "build" in result["sections"]

    def test_parse_global_vars(self):
        content = b"VERSION = 1.0\nNAME = myproject\n"
        result = _parse_config_file(content)
        assert result["global_vars"]["VERSION"] == "1.0"
        assert result["global_vars"]["NAME"] == "myproject"

    def test_parse_mixed(self):
        content = b"""NAME = myproject
[build]
command = make
srcdir = src

[env]
ROOT = /opt
"""
        result = _parse_config_file(content)
        assert result["global_vars"]["NAME"] == "myproject"
        assert "build" in result["sections"]
        assert "env" in result["sections"]

    def test_config_to_recipe_proposed(self, tmp_path):
        config = tmp_path / "configs/veer.config"
        config.parent.mkdir()
        config.write_text("[build]\ncommand = make\nsrcdir = src\n\n[env]\nROOT = /opt\n")
        reader = EvidenceReader(tmp_path)
        proposal = _config_to_recipe(reader, "configs/veer.config", recipe_id="test-006")
        assert proposal.status == "proposed"
        assert proposal.candidate_argv == ("make",)
        assert proposal.source_ref is not None
        assert proposal.required_env == ()

    @pytest.mark.parametrize("command", [
        "make $TARGET", "make rtl && echo done", "make $(echo rtl)",
        "make rtl; echo done", "sh -c 'make rtl'", "make 'unterminated",
    ])
    def test_config_unsafe_command_remains_unknown(self, tmp_path, command):
        (tmp_path / "test.config").write_text(f"[build]\ncommand = {command}\n")
        proposal = _config_to_recipe(EvidenceReader(tmp_path), "test.config", recipe_id="config")
        assert proposal.status == "unknown"
        assert proposal.candidate_argv == ()

    def test_config_conflicting_commands_and_paths_are_not_claimed(self, tmp_path):
        (tmp_path / "test.config").write_text(
            "workdir = /outside\n[build]\ncommand = make rtl\n"
            "srcdir = src\ninclude_dir = include\n[other]\ncommand = make sim\n"
        )
        proposal = _config_to_recipe(EvidenceReader(tmp_path), "test.config", recipe_id="config")
        assert proposal.status == "unknown"
        assert proposal.candidate_argv == ()
        assert proposal.workdir == "."
        assert proposal.required_env == ()
        assert proposal.include_dirs == ()
        assert proposal.source_files == ()

    def test_config_to_recipe_unknown_no_command(self, tmp_path):
        config = tmp_path / "test.config"
        config.write_text("[meta]\nname = test\n")
        reader = EvidenceReader(tmp_path)
        proposal = _config_to_recipe(reader, "test.config", recipe_id="test-007")
        assert proposal.status == "unknown"
        assert "candidate_argv" in proposal.unresolved

    def test_config_preserves_literal_arguments(self, tmp_path):
        (tmp_path / "test.config").write_text("[build]\ncommand = make rtl CONFIG=foo\n")
        proposal = _config_to_recipe(EvidenceReader(tmp_path), "test.config", recipe_id="config")
        assert proposal.status == "proposed"
        assert proposal.candidate_argv == ("make", "rtl", "CONFIG=foo")


# ---------------------------------------------------------------------------
# propose_recipes end-to-end tests
# ---------------------------------------------------------------------------

class TestProposeRecipes:
    """Tests for propose_recipes with multiple evidence files."""

    def test_empty_repo_returns_unknown_proposals(self, tmp_path):
        result = propose_recipes(tmp_path)
        assert len(result.proposals) == 5  # default evidence files
        for p in result.proposals:
            assert p.status == "unknown"
            assert "not found" in p.reason

    def test_makefile_evidence_produces_proposal(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("CC = gcc\n\nall:\n\techo ok\n")
        result = propose_recipes(tmp_path)
        makefile_proposals = [p for p in result.proposals if p.recipe_kind == "makefile"]
        assert len(makefile_proposals) == 1
        assert makefile_proposals[0].status == "proposed"
        assert makefile_proposals[0].candidate_argv == ("make", "all")

    def test_shell_script_evidence_produces_proposal(self, tmp_path):
        script = tmp_path / "build.sh"
        script.write_text("#!/bin/bash\n# --help: Build\nmake\n")
        result = propose_recipes(tmp_path)
        script_proposals = [p for p in result.proposals if p.recipe_kind == "shell_script"]
        assert len(script_proposals) == 1
        assert script_proposals[0].status == "proposed"
        assert script_proposals[0].candidate_argv == ("make",)

    def test_config_evidence_produces_proposal(self, tmp_path):
        config = tmp_path / "configs/veer.config"
        config.parent.mkdir()
        config.write_text("[build]\ncommand = make\nsrcdir = src\n")
        result = propose_recipes(tmp_path)
        config_proposals = [p for p in result.proposals if p.recipe_kind == "config_file"]
        assert len(config_proposals) == 1
        assert config_proposals[0].status == "proposed"
        assert config_proposals[0].candidate_argv == ("make",)

    def test_custom_evidence_files(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("all:\n\techo ok\n")
        result = propose_recipes(tmp_path, evidence_files=["Makefile"])
        assert len(result.proposals) == 1
        assert result.proposals[0].status == "proposed"

    def test_missing_evidence_recorded(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("all:\n\techo ok\n")
        result = propose_recipes(tmp_path, evidence_files=["Makefile", "missing.sh"])
        assert len(result.proposals) == 2
        assert result.proposals[0].evidence_files == ("Makefile",)
        assert result.proposals[1].missing_files == ("missing.sh",)

    def test_symlink_evidence_rejected(self, tmp_path):
        real = tmp_path / "Makefile"
        real.write_text("all:\n\techo ok\n")
        link = tmp_path / "link.Makefile"
        link.symlink_to(real)
        result = propose_recipes(tmp_path, evidence_files=["link.Makefile"])
        assert len(result.proposals) == 1
        assert result.proposals[0].status == "unsupported"
        assert "rejected" in result.proposals[0].reason

    def test_proposals_have_source_refs(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("all:\n\techo ok\n")
        result = propose_recipes(tmp_path)
        for p in result.proposals:
            if p.evidence_files:
                assert p.source_ref is not None
                assert len(p.source_ref) == 64  # SHA-256 hex length

    def test_selected_unsupported_evidence_is_digest_linked(self, tmp_path):
        (tmp_path / "notes.txt").write_text("some evidence")
        proposal = propose_single_recipe(tmp_path, "notes.txt")
        assert proposal.status == "unsupported"
        assert proposal.evidence_files == ("notes.txt",)
        assert proposal.source_ref == hashlib.sha256(b"some evidence").hexdigest()

    def test_propose_recipes_set_serializes(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("all:\n\techo ok\n")
        result = propose_recipes(tmp_path)
        d = result.to_dict()
        assert "proposals" in d
        assert len(d["proposals"]) == 5

    def test_propose_recipes_rejects_invalid_max_bytes(self, tmp_path):
        with pytest.raises(EvidenceRejected, match="max_bytes"):
            propose_recipes(tmp_path, max_bytes=-1)


# ---------------------------------------------------------------------------
# propose_single_recipe tests
# ---------------------------------------------------------------------------

class TestProposeSingleRecipe:
    """Tests for propose_single_recipe convenience wrapper."""

    def test_single_makefile(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("all:\n\techo ok\n")
        proposal = propose_single_recipe(tmp_path, "Makefile", recipe_id="single-001")
        assert proposal.recipe_id == "single-001"
        assert proposal.status == "proposed"
        assert proposal.candidate_argv == ("make", "all")

    def test_single_missing(self, tmp_path):
        proposal = propose_single_recipe(tmp_path, "missing.txt")
        assert proposal.status == "unknown"
        assert "not found" in proposal.reason

    def test_single_symlink_rejected(self, tmp_path):
        real = tmp_path / "Makefile"
        real.write_text("all:\n\techo ok\n")
        link = tmp_path / "link.Makefile"
        link.symlink_to(real)
        proposal = propose_single_recipe(tmp_path, "link.Makefile")
        assert proposal.status == "unsupported"


# ---------------------------------------------------------------------------
# Data model tests
# ---------------------------------------------------------------------------

class TestDataModel:
    """Tests for the data model and serialization."""

    def test_recipe_proposal_frozen(self):
        p = PreparationRecipeProposal(
            recipe_id="test",
            recipe_kind="makefile",
            status="proposed",
            reason="test",
        )
        with pytest.raises(Exception):  # dataclass frozen
            p.status = "unknown"

    def test_recipe_set_frozen(self):
        p = PreparationRecipeProposal(
            recipe_id="test",
            recipe_kind="makefile",
            status="proposed",
        )
        s = PreparationRecipeSet(proposals=(p,))
        with pytest.raises(Exception):  # dataclass frozen
            s.proposals = ()

    def test_recipe_proposal_defaults(self):
        p = PreparationRecipeProposal(
            recipe_id="test",
            recipe_kind="makefile",
        )
        assert p.candidate_argv == ()
        assert p.workdir == "."
        assert p.required_env == ()
        assert p.source_files == ()
        assert p.include_dirs == ()
        assert p.source_ref is None
        assert p.status == "unknown"
        assert p.reason == ""
        assert p.evidence_files == ()
        assert p.missing_files == ()
        assert p.unresolved == ()

    def test_recipe_proposal_serialization(self):
        p = PreparationRecipeProposal(
            recipe_id="test",
            recipe_kind="makefile",
            candidate_argv=("make", "all"),
            workdir="src",
            required_env=(("CC", "gcc"),),
            source_files=("main.c",),
            include_dirs=("include",),
            source_ref="abc123",
            status="proposed",
            reason="found target",
            evidence_files=("Makefile",),
            missing_files=(),
            unresolved=(),
        )
        d = p.to_dict()
        assert d["recipe_id"] == "test"
        assert d["recipe_kind"] == "makefile"
        assert d["candidate_argv"] == ["make", "all"]
        assert d["workdir"] == "src"
        assert d["required_env"] == {"CC": "gcc"}
        assert d["source_files"] == ["main.c"]
        assert d["include_dirs"] == ["include"]
        assert d["source_ref"] == "abc123"
        assert d["status"] == "proposed"
        assert d["reason"] == "found target"
        assert d["evidence_files"] == ["Makefile"]
        assert d["missing_files"] == []
        assert d["unresolved"] == []


# ---------------------------------------------------------------------------
# Integration: sectioned configuration fixture
# ---------------------------------------------------------------------------

class TestSectionedConfigFixture:
    """Tests using a sectioned config file as a representative fixture."""

    def test_multiple_sections_need_explicit_selection(self, tmp_path):
        config = tmp_path / "configs/core.config"
        config.parent.mkdir()
        config.write_text("""[EH1]
command = make
srcdir = src
include_dir = include

[EH2]
command = make
srcdir = src/hw
include_dir = include/hw

[EL2]
command = make
srcdir = src/sw
include_dir = include/sw
""")
        reader = EvidenceReader(tmp_path)
        proposal = _config_to_recipe(reader, "configs/core.config", recipe_id="case-001")
        assert proposal.status == "unknown"
        assert proposal.candidate_argv == ()
        assert proposal.workdir == "."
        assert proposal.required_env == ()

    def test_literal_command_serializes(self, tmp_path):
        config = tmp_path / "configs/core.config"
        config.parent.mkdir()
        config.write_text("[build]\ncommand = make\n")
        reader = EvidenceReader(tmp_path)
        proposal = _config_to_recipe(reader, "configs/core.config", recipe_id="case-002")
        d = proposal.to_dict()
        assert d["recipe_kind"] == "config_file"
        assert d["status"] == "proposed"
        assert d["candidate_argv"] == ["make"]


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    """Tests for edge cases and boundary conditions."""

    def test_empty_makefile(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("")
        reader = EvidenceReader(tmp_path)
        proposal = _makefile_to_recipe(reader, "Makefile", recipe_id="edge-001")
        assert proposal.status == "unknown"

    def test_makefile_only_comments(self, tmp_path):
        mf = tmp_path / "Makefile"
        mf.write_text("# Just comments\n# Nothing else\n")
        reader = EvidenceReader(tmp_path)
        proposal = _makefile_to_recipe(reader, "Makefile", recipe_id="edge-002")
        assert proposal.status == "unknown"

    def test_shell_script_only_comments(self, tmp_path):
        script = tmp_path / "build.sh"
        script.write_text("#!/bin/bash\n# No commands here\n")
        reader = EvidenceReader(tmp_path)
        proposal = _shell_script_to_recipe(reader, "build.sh", recipe_id="edge-003")
        assert proposal.status == "unknown"

    def test_config_only_global_vars(self, tmp_path):
        config = tmp_path / "test.config"
        config.write_text("NAME = test\nVERSION = 1.0\n")
        reader = EvidenceReader(tmp_path)
        proposal = _config_to_recipe(reader, "test.config", recipe_id="edge-004")
        assert proposal.status == "unknown"
        assert "candidate_argv" in proposal.unresolved

    def test_propose_recipes_empty_proposal_set(self, tmp_path):
        result = PreparationRecipeSet()
        assert result.proposals == ()
        d = result.to_dict()
        assert d == {"proposals": []}

    def test_recipe_proposal_empty_evidence(self, tmp_path):
        proposal = PreparationRecipeProposal(
            recipe_id="empty",
            recipe_kind="unknown",
            status="unknown",
            reason="no evidence",
            evidence_files=(),
            missing_files=(),
            unresolved=("candidate_argv",),
        )
        assert proposal.evidence_files == ()
        assert proposal.missing_files == ()

    def test_read_bounded_file_rejects_symlink(self, tmp_path):
        real = tmp_path / "real.txt"
        real.write_text("hello")
        link = tmp_path / "link.txt"
        link.symlink_to(real)
        with pytest.raises(EvidenceRejected, match="symlink"):
            _read_bounded_file(link, max_bytes=1024)

    def test_read_bounded_file_rejects_directory(self, tmp_path):
        subdir = tmp_path / "subdir"
        subdir.mkdir()
        with pytest.raises(EvidenceRejected, match="not a regular file"):
            _read_bounded_file(subdir, max_bytes=1024)

    def test_read_bounded_file_rejects_over_cap(self, tmp_path):
        big = tmp_path / "big.txt"
        big.write_text("x" * 1000)
        with pytest.raises(EvidenceRejected, match="exceeds"):
            _read_bounded_file(big, max_bytes=100)

    def test_read_bounded_file_missing(self, tmp_path):
        with pytest.raises(EvidenceMissing, match="not found"):
            _read_bounded_file(tmp_path / "missing.txt", max_bytes=1024)
