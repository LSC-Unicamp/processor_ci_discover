"""Tests for CLI output modes (Phase 2E).

Covers legacy compatibility, JSON/text output, exit codes,
stdout/stderr separation, and schema validation.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from processor_discover.cli import (
    build_parser,
    main,
    _build_cli_result,
    _detect_report_path,
    _load_report,
    _print_text_mode,
    _exit_code_for_status,
    STATUS_VALIDATED,
    STATUS_NO_SUCCESS,
    STATUS_BLOCKED,
    STATUS_TOOL_FAILURE,
    EXIT_SUCCESS,
    EXIT_NO_SUCCESS,
    EXIT_BLOCKED,
    EXIT_TOOL_FAILURE,
)


# ---------------------------------------------------------------------------
# Argparse tests (subprocess-friendly, no mocking needed)
# ---------------------------------------------------------------------------


class ArgparseTests(unittest.TestCase):
    def test_help_exits_zero(self) -> None:
        parser = build_parser()
        with self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["-h"])
        self.assertEqual(ctx.exception.code, 0)

    def test_missing_processor_url_exits_two(self) -> None:
        parser = build_parser()
        with self.assertRaises(SystemExit) as ctx:
            parser.parse_args([])
        self.assertEqual(ctx.exception.code, 2)

    def test_invalid_output_mode_exits_two(self) -> None:
        parser = build_parser()
        with self.assertRaises(SystemExit) as ctx:
            parser.parse_args(
                ["-u", "https://example.invalid/repo.git", "--output-mode", "xml"]
            )
        self.assertEqual(ctx.exception.code, 2)

    def test_output_mode_defaults_to_legacy(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["-u", "https://example.invalid/repo.git"])
        self.assertEqual(args.output_mode, "legacy")

    def test_output_mode_accepts_valid_choices(self) -> None:
        parser = build_parser()
        for mode in ("legacy", "json", "text"):
            args = parser.parse_args(
                ["-u", "https://example.invalid/repo.git", "--output-mode", mode]
            )
            self.assertEqual(args.output_mode, mode)


# ---------------------------------------------------------------------------
# _build_cli_result unit tests
# ---------------------------------------------------------------------------


class CliResultBuilderTests(unittest.TestCase):
    def test_validated_status(self) -> None:
        config = {"is_simulable": True, "repository": "test_repo"}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [{"diagnostics": []}],
            "successful_candidate": {"candidate_id": "abc123"},
        }
        result = _build_cli_result(config, "/path/report.json", report_data)
        self.assertEqual(result["status"], STATUS_VALIDATED)
        self.assertEqual(result["selected_candidate_id"], "abc123")
        self.assertEqual(result["stop_reason"], "none")
        self.assertEqual(result["diagnostic_count"], 0)

    def test_no_success_status(self) -> None:
        config = {"is_simulable": False}
        report_data = {
            "final_status": "no_success",
            "stop_reason": "candidate_limit",
            "candidates": [
                {"diagnostics": [{"raw_message": "err1"}, {"raw_message": "err2"}]},
                {"diagnostics": []},
            ],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, "/path/report.json", report_data)
        self.assertEqual(result["status"], STATUS_NO_SUCCESS)
        self.assertIsNone(result["selected_candidate_id"])
        self.assertEqual(result["diagnostic_count"], 2)

    def test_blocked_status(self) -> None:
        config = {}
        report_data = {
            "final_status": "blocked",
            "stop_reason": "run_timeout",
            "candidates": [],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, "/path/report.json", report_data)
        self.assertEqual(result["status"], STATUS_BLOCKED)
        self.assertEqual(result["stop_reason"], "run_timeout")

    def test_tool_failure_status(self) -> None:
        config = {}
        result = _build_cli_result(config, None, None)
        # With no report and no simulable config, defaults to no_success
        self.assertEqual(result["status"], STATUS_NO_SUCCESS)

    def test_validation_level_from_config(self) -> None:
        config = {
            "is_simulable": True,
            "discovery": {"validation": {"level": "lint"}},
        }
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, None, report_data)
        self.assertEqual(result["validation_level"], "lint")

    def test_validation_level_defaults_to_none(self) -> None:
        config = {"is_simulable": True}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, None, report_data)
        self.assertEqual(result["validation_level"], "none")

    def test_canonical_config_path_for_validated(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_name = "test_repo"
            config_file = os.path.join(tmpdir, f"{repo_name}.json")
            with open(config_file, "w") as fh:
                fh.write("{}")
            config = {
                "is_simulable": True,
                "repository": repo_name,
                "config_path": tmpdir,
            }
            report_data = {
                "final_status": "success",
                "stop_reason": "none",
                "candidates": [],
                "successful_candidate": None,
            }
            result = _build_cli_result(config, None, report_data)
            self.assertEqual(result["canonical_config_path"], config_file)

    def test_canonical_config_path_null_when_no_file(self) -> None:
        config = {
            "is_simulable": True,
            "repository": "test_repo",
            "config_path": "/tmp/nonexistent_dir",
        }
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, None, report_data)
        self.assertIsNone(result["canonical_config_path"])

    def test_canonical_config_path_null_for_non_validated(self) -> None:
        config = {"is_simulable": False}
        report_data = {
            "final_status": "no_success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, None, report_data)
        self.assertIsNone(result["canonical_config_path"])

    def test_report_path_propagated(self) -> None:
        config = {"is_simulable": True}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": None,
        }
        result = _build_cli_result(config, "/saved/report.json", report_data)
        self.assertEqual(result["report_path"], "/saved/report.json")

    def test_report_path_null_when_not_provided(self) -> None:
        config = {"is_simulable": True}
        result = _build_cli_result(config, None, None)
        self.assertIsNone(result["report_path"])


# ---------------------------------------------------------------------------
# _exit_code_for_status tests
# ---------------------------------------------------------------------------


class ExitCodeTests(unittest.TestCase):
    def test_validated_returns_zero(self) -> None:
        self.assertEqual(_exit_code_for_status(STATUS_VALIDATED), EXIT_SUCCESS)

    def test_no_success_returns_ten(self) -> None:
        self.assertEqual(_exit_code_for_status(STATUS_NO_SUCCESS), EXIT_NO_SUCCESS)

    def test_blocked_returns_eleven(self) -> None:
        self.assertEqual(_exit_code_for_status(STATUS_BLOCKED), EXIT_BLOCKED)

    def test_tool_failure_returns_twelve(self) -> None:
        self.assertEqual(_exit_code_for_status(STATUS_TOOL_FAILURE), EXIT_TOOL_FAILURE)


# ---------------------------------------------------------------------------
# _print_text_mode tests
# ---------------------------------------------------------------------------


class TextModeTests(unittest.TestCase):
    def test_validated_summary(self) -> None:
        result = {"status": STATUS_VALIDATED, "canonical_config_path": "/c.json", "report_path": "/r.json", "selected_candidate_id": "abc"}
        import io
        old_stdout = sys.stdout
        sys.stdout = buf = io.StringIO()
        try:
            _print_text_mode(result)
        finally:
            sys.stdout = old_stdout
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(lines[0], "Discovery completed: validated")
        self.assertIn("config=/c.json", lines)
        self.assertIn("report=/r.json", lines)
        self.assertIn("candidate=abc", lines)

    def test_no_success_summary(self) -> None:
        result = {"status": STATUS_NO_SUCCESS}
        import io
        old_stdout = sys.stdout
        sys.stdout = buf = io.StringIO()
        try:
            _print_text_mode(result)
        finally:
            sys.stdout = old_stdout
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(lines[0], "Discovery completed: no_success")

    def test_blocked_summary(self) -> None:
        result = {"status": STATUS_BLOCKED}
        import io
        old_stdout = sys.stdout
        sys.stdout = buf = io.StringIO()
        try:
            _print_text_mode(result)
        finally:
            sys.stdout = old_stdout
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(lines[0], "Discovery completed: blocked")

    def test_tool_failure_summary(self) -> None:
        result = {"status": STATUS_TOOL_FAILURE}
        import io
        old_stdout = sys.stdout
        sys.stdout = buf = io.StringIO()
        try:
            _print_text_mode(result)
        finally:
            sys.stdout = old_stdout
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(lines[0], "Discovery completed: tool_failure")


# ---------------------------------------------------------------------------
# _detect_report_path / _load_report tests
# ---------------------------------------------------------------------------


class ReportDetectionTests(unittest.TestCase):
    def test_detect_report_path_finds_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            discovery_dir = os.path.join(tmpdir, "discovery", "myrepo")
            os.makedirs(discovery_dir)
            report_file = os.path.join(discovery_dir, "report.json")
            with open(report_file, "w") as fh:
                fh.write("{}")
            path = _detect_report_path(tmpdir, "myrepo")
            self.assertEqual(path, report_file)

    def test_detect_report_path_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _detect_report_path(tmpdir, "myrepo")
            self.assertIsNone(path)

    def test_load_report_returns_dict(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            report_file = os.path.join(tmpdir, "report.json")
            with open(report_file, "w") as fh:
                json.dump({"final_status": "success"}, fh)
            data = _load_report(report_file)
            self.assertEqual(data["final_status"], "success")

    def test_load_report_returns_none_on_missing(self) -> None:
        self.assertIsNone(_load_report("/nonexistent/path.json"))

    def test_load_report_returns_none_on_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            report_file = os.path.join(tmpdir, "report.json")
            with open(report_file, "w") as fh:
                fh.write("not json")
            self.assertIsNone(_load_report(report_file))


# ---------------------------------------------------------------------------
# Mocked CLI integration tests (main function with patched generator)
# ---------------------------------------------------------------------------


class MockedCliTests(unittest.TestCase):
    """Test the CLI main function with mocked generator."""

    def _run_main(self, config_return: dict, output_mode: str = "legacy",
                  report_path: str | None = None, report_data: dict | None = None,
                  raise_exc: Exception | None = None) -> tuple[int, str, str]:
        """Run main() with a mocked generator and capture stdout/stderr/exit."""
        import io

        mock_gen = MagicMock(return_value=config_return)
        if raise_exc:
            mock_gen.side_effect = raise_exc

        # Patch on the source module because main() imports it locally.
        with patch(
            "processor_discover.core.config_generator.generate_processor_config", mock_gen
        ):
            with patch(
                "processor_discover.core.api.RunContext",
            ) as mock_ctx_cls:
                mock_ctx = MagicMock()
                mock_ctx.report_path = report_path
                mock_ctx.report_data = report_data
                mock_ctx.repo_name = "mock_repo"
                mock_ctx_cls.return_value = mock_ctx

                old_stdout = sys.stdout
                old_stderr = sys.stderr
                sys.stdout = stdout_buf = io.StringIO()
                sys.stderr = stderr_buf = io.StringIO()
                try:
                    exit_code = main(["-u", "https://example.invalid/repo.git", "--output-mode", output_mode])
                except SystemExit as e:
                    exit_code = e.code if isinstance(e.code, int) else 0
                finally:
                    sys.stdout = old_stdout
                    sys.stderr = old_stderr

        return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()

    def test_legacy_mode_prints_result_and_exits_zero(self) -> None:
        config = {"is_simulable": True, "repository": "test"}
        exit_code, stdout, stderr = self._run_main(config, output_mode="legacy")
        self.assertEqual(exit_code, 0)
        self.assertIn("Result:", stdout)
        self.assertIn("is_simulable", stdout)

    def test_legacy_mode_exits_one_when_not_simulable(self) -> None:
        config = {"is_simulable": False}
        exit_code, stdout, stderr = self._run_main(config, output_mode="legacy")
        self.assertEqual(exit_code, 1)

    def test_json_mode_validated(self) -> None:
        config = {"is_simulable": True, "repository": "test", "config_path": "/tmp"}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": {"candidate_id": "deadbeef"},
        }
        exit_code, stdout, stderr = self._run_main(
            config, output_mode="json", report_data=report_data
        )
        self.assertEqual(exit_code, 0)
        result = json.loads(stdout)
        self.assertEqual(result["status"], STATUS_VALIDATED)
        self.assertEqual(result["selected_candidate_id"], "deadbeef")

    def test_json_mode_no_success(self) -> None:
        config = {"is_simulable": False}
        report_data = {
            "final_status": "no_success",
            "stop_reason": "candidate_limit",
            "candidates": [{"diagnostics": []}],
            "successful_candidate": None,
        }
        exit_code, stdout, stderr = self._run_main(
            config, output_mode="json", report_data=report_data
        )
        self.assertEqual(exit_code, 10)
        result = json.loads(stdout)
        self.assertEqual(result["status"], STATUS_NO_SUCCESS)

    def test_json_mode_blocked(self) -> None:
        config = {}
        report_data = {
            "final_status": "blocked",
            "stop_reason": "run_timeout",
            "candidates": [],
            "successful_candidate": None,
        }
        exit_code, stdout, stderr = self._run_main(
            config, output_mode="json", report_data=report_data
        )
        self.assertEqual(exit_code, 11)
        result = json.loads(stdout)
        self.assertEqual(result["status"], STATUS_BLOCKED)

    def test_json_mode_tool_failure(self) -> None:
        exit_code, stdout, stderr = self._run_main(
            {}, output_mode="json", raise_exc=RuntimeError("simulated crash")
        )
        self.assertEqual(exit_code, 12)
        # tool_failure goes to stderr; stdout stays clean
        self.assertEqual(stdout.strip(), "")
        self.assertIn("[ERROR]", stderr)
        self.assertNotIn("Traceback", stderr)
        # The JSON failure result is embedded in stderr after the error line.
        # Find the JSON block (starts with { and ends with }).
        json_start = stderr.find("{")
        self.assertGreater(json_start, 0)
        result = json.loads(stderr[json_start:])
        self.assertEqual(result["status"], STATUS_TOOL_FAILURE)

    def test_text_mode_validated(self) -> None:
        config = {"is_simulable": True, "repository": "test", "config_path": "/tmp"}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": {"candidate_id": "abc"},
        }
        exit_code, stdout, stderr = self._run_main(
            config, output_mode="text", report_data=report_data
        )
        self.assertEqual(exit_code, 0)
        lines = stdout.strip().splitlines()
        self.assertEqual(lines[0], "Discovery completed: validated")
        self.assertIn("candidate=abc", stdout)

    def test_json_stdout_is_single_object(self) -> None:
        config = {"is_simulable": True, "repository": "test", "config_path": "/tmp"}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": {"candidate_id": "abc"},
        }
        exit_code, stdout, stderr = self._run_main(
            config, output_mode="json", report_data=report_data
        )
        # stdout must be parseable as exactly one JSON object (may be pretty-printed).
        result = json.loads(stdout)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["status"], STATUS_VALIDATED)

    def test_json_result_has_required_fields(self) -> None:
        config = {"is_simulable": True, "repository": "test", "config_path": "/tmp"}
        report_data = {
            "final_status": "success",
            "stop_reason": "none",
            "candidates": [],
            "successful_candidate": {"candidate_id": "abc"},
        }
        exit_code, stdout, _ = self._run_main(
            config, output_mode="json", report_data=report_data
        )
        result = json.loads(stdout)
        required = [
            "status", "validation_level", "selected_candidate_id",
            "canonical_config_path", "report_path", "stop_reason",
            "diagnostic_count",
        ]
        for field in required:
            self.assertIn(field, result, f"Missing required field: {field}")

    def test_legacy_mode_ignores_output_mode_arg_but_still_works(self) -> None:
        """Even when --output-mode is not specified, legacy is default."""
        config = {"is_simulable": True}
        exit_code, stdout, _ = self._run_main(config)
        self.assertEqual(exit_code, 0)
        self.assertIn("Result:", stdout)


# ---------------------------------------------------------------------------
# Schema validation test
# ---------------------------------------------------------------------------


class SchemaValidationTests(unittest.TestCase):
    def test_cli_result_schema_is_valid_json(self) -> None:
        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "cli-result-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        self.assertIn("properties", schema)
        self.assertIn("status", schema["properties"])

    def test_schema_enums_are_correct(self) -> None:
        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "cli-result-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        status_enum = schema["properties"]["status"]["enum"]
        self.assertEqual(status_enum, ["validated", "no_success", "blocked", "tool_failure"])

    def test_schema_has_exactly_required_fields(self) -> None:
        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "cli-result-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        required = set(schema["required"])
        expected = {
            "status", "validation_level", "selected_candidate_id",
            "canonical_config_path", "report_path", "stop_reason",
            "diagnostic_count",
        }
        self.assertEqual(required, expected)

    def test_schema_no_additional_properties(self) -> None:
        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "cli-result-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        self.assertFalse(schema.get("additionalProperties", True))


# ---------------------------------------------------------------------------
# Subprocess argparse tests (reuses existing pattern from test_cli_smoke.py)
# ---------------------------------------------------------------------------


class SubprocessArgparseTests(unittest.TestCase):
    def test_json_mode_flag_in_help(self) -> None:
        import subprocess
        result = subprocess.run(
            [sys.executable, "-m", "processor_discover.cli", "-h"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--output-mode", result.stdout)
        self.assertIn("legacy", result.stdout)
        self.assertIn("json", result.stdout)
        self.assertIn("text", result.stdout)

    def test_invalid_args_exits_two_subprocess(self) -> None:
        import subprocess
        result = subprocess.run(
            [sys.executable, "-m", "processor_discover.cli"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
