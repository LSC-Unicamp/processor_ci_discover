"""Focused detached DIS-D draft checks against the neutral CFG-01 contract."""
from copy import deepcopy
import unittest
import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport
from processor_discover.reporting.curated_core_draft import build_curated_core_draft
pytest.importorskip("processor_ci_configuration_contracts")
from processor_ci_configuration_contracts import load_core, project_selected_values


class DraftTests(unittest.TestCase):
    def fixture(self, family):
        name = family.lower()
        files = [f"rtl/{name}.sv", f"rtl/{name}_pkg.sv"]
        candidate = CandidateResult(top_module=name, status="compilation_success",
                                    files=files, include_dirs=["rtl"])
        candidate.source_sets = {
            "status": "proposed", "errors": [], "files": files,
            "source_files": [files[0]],
            "simulation": {"include": [], "exclude": [files[1]],
                           "effective_files": [files[0]]},
            "vhdl": {"default_library": None, "library_overrides": {}},
        }
        report = DiscoveryReport(repo_name=name, repository_url=f"https://example.org/{name}",
                                 candidates=[candidate], successful_candidate=candidate,
                                 provenance={"repository_revision": "abc123"})
        catalog = {"parameters": [
            {"name": f"P{i}", "type": "int", "application":
             {"kind": "verilog_top_param", "target": f"P{i}"}} for i in range(49)]}
        args = dict(config_key=name, name=name.upper(), folder=name,
                    repository=report.repository_url, family=family,
                    catalog=catalog, selected_values={"P0": 2},
                    description="Exact  text\n", license="MIT", notes="")
        return report, args

    def _attribution(self, name, repository_url):
        """Return a valid attribution dict for the 7 metadata fields."""
        return {
            "config_key": {"source": "reviewed manifest", "evidence": "review:m001", "value": name},
            "name": {"source": "reviewed manifest", "evidence": "review:m001", "value": name.upper()},
            "folder": {"source": "reviewed manifest", "evidence": "review:m001", "value": name},
            "repository": {"source": "reviewed manifest", "evidence": "review:m001", "value": repository_url},
            "description": {"source": "reviewed manifest", "evidence": "review:m002",
                            "value": "Exact  text\n"},
            "license": {"source": "reviewed manifest", "evidence": "review:m003", "value": "MIT"},
            "notes": {"source": "reviewed manifest", "evidence": "review:m004", "value": ""},
        }

    def test_two_core_shapes_roundtrip_and_detachment(self):
        for family in ("ibex", "vexriscv"):
            with self.subTest(family=family):
                report, args = self.fixture(family)
                before = deepcopy(report)
                result = build_curated_core_draft(report, **args, attribution=self._attribution(
                    args["config_key"], args["repository"]))
                draft = result["draft"]
                self.assertEqual(report, before)
                self.assertEqual(result["report_id"], report.to_dict()["report_id"])
                self.assertEqual(result["candidate_id"], report.successful_candidate.candidate_id)
                self.assertEqual(load_core(draft, config_key=args["config_key"]).raw, draft)
                self.assertEqual(draft["source_sets"]["files"], report.successful_candidate.files)
                self.assertEqual(draft["source_sets"]["source_files"],
                                 [report.successful_candidate.files[0]])
                self.assertEqual(draft["source_sets"]["stages"]["simulation"]["exclude"],
                                 [report.successful_candidate.files[1]])
                self.assertEqual(draft["description"], "Exact  text\n")
                self.assertEqual(len(args["catalog"]["parameters"]), 49)
                self.assertEqual(draft["design"]["selected_values"], {"P0": 2})
                projection = project_selected_values(family=family, selected_values={"P0": 2},
                                                     catalog=args["catalog"], original_top=family)
                self.assertEqual(projection["verilog_params"], {"P0": "2"})
                draft["source_sets"]["files"].append("other.sv")
                self.assertEqual(len(report.successful_candidate.files), 2)
                # Attribution is detached and present
                self.assertIn("attribution", result)
                self.assertIn("config_key", result["attribution"])
                self.assertEqual(result["attribution"]["config_key"]["source"], "reviewed manifest")

    def test_reviewed_patch_and_ordered_override(self):
        report, args = self.fixture("ibex")
        source = report.successful_candidate.source_sets
        source["simulation"] = {
            "include": [], "exclude": [],
            "effective_files": list(reversed(source["files"])),
            "ordered_override": {"files": list(reversed(source["files"])),
                                 "reason": "reviewed order", "evidence_ref": "review:1",
                                 "review_target": "simulation"},
        }
        record = {"kind": "reviewed_patch", "value": {"path": "fix.patch"},
                  "reason": "needed", "evidence_ref": "review:2",
                  "review_target": "core"}
        draft = build_curated_core_draft(report, **args,
                                         attribution=self._attribution(
                                             args["config_key"], args["repository"]),
                                         preparation_records=(record,))["draft"]
        self.assertEqual(draft["source_sets"]["stages"]["simulation"]["ordered_override"]["files"],
                         list(reversed(source["files"])))
        self.assertEqual(draft["preparation"]["reviewed_patches"][0]["path"], "fix.patch")
        self.assertEqual(load_core(draft).raw, draft)

    def test_invalid_states_and_review(self):
        report, args = self.fixture("ibex")
        for change in (lambda r: setattr(r, "successful_candidate", None),
                       lambda r: setattr(r.successful_candidate, "status", "partial"),
                       lambda r: r.successful_candidate.source_sets.update(status="invalid"),
                       lambda r: r.provenance.clear()):
            bad = deepcopy(report)
            change(bad)
            with self.assertRaises(ValueError):
                build_curated_core_draft(bad, **args, attribution=self._attribution(
                    args["config_key"], args["repository"]))
        with self.assertRaises(ValueError):
            build_curated_core_draft(report, **(args | {"config_key": "madeup"}),
                                     attribution=self._attribution("madeup", args["repository"]))
        with self.assertRaises(ValueError):
            build_curated_core_draft(report, **args, attribution=self._attribution(
                args["config_key"], args["repository"]),
                preparation_records=({"kind": "mystery"},))
        with self.assertRaises(ValueError):
            build_curated_core_draft(report, **args, attribution=self._attribution(
                args["config_key"], args["repository"]),
                preparation_records=(
                    {"kind": "reviewed_patch", "value": {"path": "p.patch"}},))

    def test_effective_sources_and_vhdl_library_must_have_evidence(self):
        report, args = self.fixture("ibex")
        report.successful_candidate.source_sets["simulation"]["effective_files"] = ["other.sv"]
        with self.assertRaisesRegex(ValueError, "simulation resolution differs"):
            build_curated_core_draft(report, **args, attribution=self._attribution(
                args["config_key"], args["repository"]))

        report, args = self.fixture("ibex")
        report.successful_candidate.source_sets["files"] = ["rtl/core.vhd"]
        report.successful_candidate.source_sets["simulation"] = {
            "exclude": [], "include": [], "effective_files": ["rtl/core.vhd"]}
        with self.assertRaisesRegex(ValueError, "VHDL library"):
            build_curated_core_draft(report, **args, attribution=self._attribution(
                args["config_key"], args["repository"]))

    # --- Attribution-specific tests ---

    def test_attribution_missing_required_field(self):
        report, args = self.fixture("ibex")
        bad_attribution = {k: v for k, v in self._attribution(
            args["config_key"], args["repository"]).items() if k != "config_key"}
        with self.assertRaisesRegex(ValueError, "missing attribution for required field"):
            build_curated_core_draft(report, **args, attribution=bad_attribution)

    def test_attribution_value_mismatch(self):
        report, args = self.fixture("ibex")
        bad_attribution = deepcopy(self._attribution(
            args["config_key"], args["repository"]))
        bad_attribution["name"]["value"] = "WRONG_NAME"
        with self.assertRaisesRegex(ValueError, "attribution value.*does not match"):
            build_curated_core_draft(report, **args, attribution=bad_attribution)

    def test_attribution_unknown_field(self):
        report, args = self.fixture("ibex")
        bad_attribution = deepcopy(self._attribution(
            args["config_key"], args["repository"]))
        bad_attribution["bogus_field"] = {"source": "x", "evidence": "y", "value": None}
        with self.assertRaisesRegex(ValueError, "unknown attribution field"):
            build_curated_core_draft(report, **args, attribution=bad_attribution)

    def test_attribution_missing_optional_field_when_present(self):
        """When an optional field is in the draft, attribution must include it."""
        report, args = self.fixture("ibex")
        bad_attribution = {k: v for k, v in self._attribution(
            args["config_key"], args["repository"]).items() if k != "notes"}
        with self.assertRaisesRegex(ValueError, "missing attribution"):
            build_curated_core_draft(report, **args, attribution=bad_attribution)

    def test_attribution_empty_source(self):
        report, args = self.fixture("ibex")
        bad_attribution = deepcopy(self._attribution(
            args["config_key"], args["repository"]))
        bad_attribution["name"]["source"] = ""
        with self.assertRaisesRegex(ValueError, "attribution source.*non-empty"):
            build_curated_core_draft(report, **args, attribution=bad_attribution)

    def test_attribution_empty_evidence(self):
        report, args = self.fixture("ibex")
        bad_attribution = deepcopy(self._attribution(
            args["config_key"], args["repository"]))
        bad_attribution["name"]["evidence"] = ""
        with self.assertRaisesRegex(ValueError, "attribution evidence.*non-empty"):
            build_curated_core_draft(report, **args, attribution=bad_attribution)

    def test_attribution_detached_output(self):
        """Modifying returned attribution must not affect future builds."""
        report, args = self.fixture("ibex")
        attr = self._attribution(args["config_key"], args["repository"])
        result = build_curated_core_draft(report, **args, attribution=attr)
        result["attribution"]["config_key"]["source"] = "mutated"
        result2 = build_curated_core_draft(report, **args, attribution=attr)
        self.assertEqual(result2["attribution"]["config_key"]["source"], "reviewed manifest")

    def test_attribution_with_optional_fields_omitted(self):
        """Omitting optional fields means no attribution entry needed."""
        report, args = self.fixture("ibex")
        # Build args without optional fields
        minimal_args = {k: v for k, v in args.items()
                        if k not in ("description", "license", "notes")}
        minimal_attr = {k: v for k, v in self._attribution(
            args["config_key"], args["repository"]).items()
                        if k in ("config_key", "name", "folder", "repository")}
        result = build_curated_core_draft(report, **minimal_args, attribution=minimal_attr)
        draft = result["draft"]
        self.assertNotIn("description", draft)
        self.assertNotIn("license", draft)
        self.assertNotIn("notes", draft)
        self.assertEqual(result["attribution"], minimal_attr)

    def test_attribution_for_omitted_optional_field_is_rejected(self):
        report, args = self.fixture("ibex")
        minimal_args = {k: v for k, v in args.items()
                        if k not in ("description", "license", "notes")}
        with self.assertRaisesRegex(ValueError, "attribution for omitted draft field"):
            build_curated_core_draft(
                report, **minimal_args,
                attribution=self._attribution(args["config_key"], args["repository"]),
            )


if __name__ == "__main__":
    unittest.main()
