import unittest

from processor_discover.compatibility.consumer_compare import compare, consumer_rule_rows, field_state


class Shadow:
    def __init__(self, raw):
        self.raw = raw

    def field_state(self, name):
        return field_state(self.raw, name)

    def rtl_paths(self, stage="normal"):
        entries = self.raw.get("files") or []
        if stage == "simulation":
            entries = self.raw.get("sim_files") or entries
        return [x["file"] if isinstance(x, dict) else x for x in entries]

    def authored_source_paths(self):
        return self.raw.get("source_files") or []

    def compatibility_value(self, name):
        return (self.raw.get(name, "rv32i" if name == "march" else False), "default")

    def wrapper_pre_discovery(self, processor):
        return {"selected_rtl": self.raw.get("files") or self.raw.get("sim_files") or [],
                "selected_top": self.raw.get("top_module", processor),
                "simulation_flags": self.raw.get("extra_flags", []) +
                                    self.raw.get("simulation_extra_flags", []),
                "include_dirs": self.raw.get("include_dirs", []),
                "generic_map": self.raw.get("generic_map")}


class CompareTest(unittest.TestCase):
    def test_order_and_defaults(self):
        raw = {"files": ["b.sv", "a.sv"], "sim_files": ["a.sv", "b.sv"]}
        rows = compare(raw, Shadow(raw), "cpu")
        self.assertTrue(all(r.status == "equal" for r in rows))
        self.assertEqual(next(r.legacy for r in rows if r.field == "normal_rtl"),
                         ["b.sv", "a.sv"])

    def test_difference_is_blocker(self):
        class Changed(Shadow):
            def rtl_paths(self, stage="normal"):
                return list(reversed(super().rtl_paths(stage)))

        rows = compare({"files": ["a.sv", "b.sv"]}, Changed({"files": ["a.sv", "b.sv"]}), "cpu")
        self.assertEqual(next(r.status for r in rows if r.field == "normal_rtl"), "blocker")

    def test_null_and_omitted_distinct(self):
        self.assertNotEqual(field_state({}, "generic_map"),
                            field_state({"generic_map": None}, "generic_map"))

    def test_conditional_wrapper_flags_and_mode_limits(self):
        raw = {"files": ["pkg.vhd"], "extra_flags": ["-A"],
               "simulation_extra_flags": ["-B"]}
        rows = consumer_rule_rows(raw, Shadow(raw), "cpu")
        self.assertEqual(next(r["native"] for r in rows if r["consumer"] == "wrapper" and r["field"] == "simulation_flags"), ["-A", "-B"])
        self.assertEqual(next(r["status"] for r in rows if r["consumer"] == "perf_fpga" and r["field"] == "selected_top"), "unavailable")

    def test_rule_rows_cover_states_flags_parameters_and_objects(self):
        raw = {"files": [{"file": "pkg.vhd", "library": "grlib"}],
               "sim_files": ["sim.vhd"], "prefer_sim_files": True,
               "extra_flags": ["-A"], "simulation_extra_flags": ["-B"],
               "rvbench_vhdl_generics": {"WIDTH": 8}, "generic_map": None}
        class ObjectShadow(Shadow):
            def wrapper_pre_discovery(self, processor):
                raise ValueError("unsupported_legacy_entry")
        rows = consumer_rule_rows(raw, ObjectShadow(raw), "NOEL-V")
        self.assertTrue(any(r["consumer"] == "wrapper" and r["status"] == "blocker" for r in rows))
        self.assertEqual({r["field"] for r in rows if r["consumer"] == "wrapper" and r["status"] == "unavailable"},
                         {"selected_top", "simulation_flags", "generic_map", "include_dirs",
                          "override_hdl_type simulation_flags"})
        self.assertEqual(next(r["native"] for r in rows if r["consumer"] == "rvbench" and r["field"] == "diagnostic_source_entries"), raw["sim_files"])
        self.assertEqual(next(r["native"] for r in rows if r["consumer"] == "inspector" and r["field"] == "normalized_files"), ["sim.vhd"])
        self.assertEqual(next(r["status"] for r in rows if r["consumer"] == "inspector" and r["field"] == "normalized_files"), "equal")

    def test_inspector_reread_and_ntv_detection_are_distinct(self):
        raw = {"files": ["rtl/core.sv"], "sim_files": [{"file": "pkg.vhd", "library": "grlib"}],
               "prefer_sim_files": True, "rvbench_verilog_top_params": {"WIDTH": 8}}
        rows = consumer_rule_rows(raw, Shadow(raw), "cpu")
        lookup = {(r["consumer"], r["field"]): r for r in rows}
        self.assertEqual(lookup["inspector", "normalized_files"]["native"], raw["sim_files"])
        self.assertEqual(lookup["inspector", "simulate_raw_files"]["native"], raw["files"])
        self.assertTrue(lookup["ntv", "detection_has_vhdl"]["native"])
        self.assertEqual(lookup["ntv", "all_files_paths"]["native"], ["pkg.vhd"])
        self.assertEqual(lookup["inspector", "rvbench_verilog_top_params"]["status"], "unavailable")

    def test_absent_inspector_verilog_params_match_no_parameter_branch(self):
        raw = {"files": ["cpu.sv"]}
        rows = consumer_rule_rows(raw, Shadow(raw), "cpu")
        row = next(r for r in rows if r["consumer"] == "inspector" and r["field"] == "rvbench_verilog_top_params")
        self.assertEqual((row["native"], row["neutral"], row["status"]),
                         ("omitted", "omitted", "equal"))

    def test_independent_shadow_mismatch_is_blocker(self):
        class Changed(Shadow):
            def rtl_paths(self, stage="normal"):
                return ["different.v"]
        rows = consumer_rule_rows({"files": ["real.v"]}, Changed({"files": ["real.v"]}), "cpu")
        self.assertEqual(next(r["status"] for r in rows if r["consumer"] == "rvbench" and r["field"] == "files"), "blocker")

    def test_changed_native_read_site_rule_is_detected(self):
        class ChangedNative(dict):
            def get(self, name, default=None):
                if name == "files":
                    return ["wrong.v"]
                return super().get(name, default)

        rows = consumer_rule_rows(ChangedNative(files=["real.v"]), Shadow({"files": ["real.v"]}), "cpu")
        self.assertEqual(next(r["status"] for r in rows if r["consumer"] == "rvbench" and r["field"] == "files"), "blocker")


if __name__ == "__main__":
    unittest.main()
