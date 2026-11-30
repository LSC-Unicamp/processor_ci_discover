"""Focused detached DIS-D draft checks against the neutral CFG-01 contract."""
from copy import deepcopy
import unittest
import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport
from processor_discover.core.curated_core_draft import build_curated_core_draft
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

    def test_two_core_shapes_roundtrip_and_detachment(self):
        for family in ("ibex", "vexriscv"):
            with self.subTest(family=family):
                report, args = self.fixture(family)
                before = deepcopy(report)
                result = build_curated_core_draft(report, **args)
                draft = result["draft"]
                self.assertEqual(report, before)
                self.assertEqual(result["report_id"], report.to_dict()["report_id"])
                self.assertEqual(result["candidate_id"], report.successful_candidate.candidate_id)
                self.assertEqual(load_core(draft, config_key=args["config_key"]).raw, draft)
                self.assertEqual(draft["source_sets"]["files"], report.successful_candidate.files)
                self.assertEqual(draft["source_sets"]["source_files"], [report.successful_candidate.files[0]])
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
                build_curated_core_draft(bad, **args)
        with self.assertRaises(ValueError):
            build_curated_core_draft(report, **(args | {"config_key": "made_up"}))
        with self.assertRaises(ValueError):
            build_curated_core_draft(report, **args, preparation_records=({"kind": "mystery"},))
        with self.assertRaises(ValueError):
            build_curated_core_draft(report, **args, preparation_records=(
                {"kind": "reviewed_patch", "value": {"path": "p.patch"}},))

    def test_effective_sources_and_vhdl_library_must_have_evidence(self):
        report, args = self.fixture("ibex")
        report.successful_candidate.source_sets["simulation"]["effective_files"] = ["other.sv"]
        with self.assertRaisesRegex(ValueError, "simulation resolution differs"):
            build_curated_core_draft(report, **args)

        report, args = self.fixture("ibex")
        report.successful_candidate.source_sets["files"] = ["rtl/core.vhd"]
        report.successful_candidate.source_sets["simulation"] = {
            "exclude": [], "include": [], "effective_files": ["rtl/core.vhd"]}
        with self.assertRaisesRegex(ValueError, "VHDL library"):
            build_curated_core_draft(report, **args)


if __name__ == "__main__":
    unittest.main()
