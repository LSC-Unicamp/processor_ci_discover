import unittest

from processor_discover.compatibility.consumer_compare import compare, consumer_jobs, field_state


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

    def test_consumer_source_precedence_and_ordered_flags(self):
        raw = {"files": ["a.sv", "b.sv"], "sim_files": ["c.sv"],
               "prefer_sim_files": True, "extra_flags": ["-A", "-B"],
               "simulation_extra_flags": ["-B", "-C"]}
        jobs = consumer_jobs(raw, "cpu")
        self.assertEqual(jobs["wrapper_job"]["files"], ["a.sv", "b.sv"])
        self.assertEqual(jobs["inspector_job"]["files"], ["c.sv"])
        self.assertEqual(jobs["ntv_source_job"]["files"], ["c.sv"])
        self.assertEqual(jobs["wrapper_job"]["extra_flags"], ["-A", "-B"])
        self.assertEqual(jobs["wrapper_job"]["simulation_extra_flags"], ["-B", "-C"])


if __name__ == "__main__":
    unittest.main()
