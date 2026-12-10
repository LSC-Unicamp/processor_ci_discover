import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.sources.top_selection import rank_top_candidates
from processor_discover.lang.bluespec_manager import (
    find_top_module as find_bluespec_top_module,
)
from processor_discover.lang.chisel_manager import (
    find_top_module as find_chisel_top_module,
)


class TopSelectionRegressionTests(unittest.TestCase):
    def test_repository_named_leaf_receives_name_evidence(self) -> None:
        graph = {"top": ["Project32"], "Processor": []}
        inverse = {"top": [], "Project32": ["top"], "Processor": []}
        ranked, _ = rank_top_candidates(
            graph, inverse, repo_name="Project",
            modules=[("top", "rtl/top.v"), ("Project32", "rtl/Project32.v"),
                     ("Processor", "tutorials/Processor.v")],
        )
        self.assertEqual(ranked[0], "Project32")

    def test_variant_named_repository_prefers_declared_family_top(self) -> None:
        graph = {"top": [], "Processor": []}
        inverse = {"top": [], "Processor": []}
        ranked, _ = rank_top_candidates(
            graph, inverse, repo_name="Project_electron",
            modules=[("top", "boards/top.v"), ("Project32", "rtl/Project32.v"),
                     ("Processor", "tutorials/Processor.v")],
        )
        self.assertEqual(ranked[0], "Project32")

    def test_active_declaration_precedes_archived_same_name(self) -> None:
        records = []
        ranked, _ = rank_top_candidates(
            {"top": []}, {"top": []}, repo_name="Project_electron",
            modules=[("Project32", "Attic/Project32.v"),
                     ("Project32", "rtl/Project32.v"), ("top", "boards/top.v")],
            ranking_records=records,
        )
        self.assertIn("Project32", ranked)
        project_files = [r["top_file"] for r in records if r["top_module"] == "Project32"]
        self.assertEqual(project_files, ["rtl/Project32.v", "Attic/Project32.v"])

    def test_variant_file_precedes_other_active_same_name(self) -> None:
        records = []
        rank_top_candidates(
            {}, {}, repo_name="Project_gracilis",
            modules=[("Project32", "rtl/project32_electron.v"),
                     ("Project32", "rtl/project32_gracilis.v")],
            ranking_records=records,
        )
        self.assertEqual(records[0]["top_file"], "rtl/project32_gracilis.v")

    def test_core_ranking_prefers_cpu_core_over_peripheral_wrapper(self) -> None:
        module_graph = {
            "SoC": ["CpuCore", "uart"],
            "CpuCore": ["ALU"],
            "ALU": [],
            "uart": [],
        }
        module_graph_inverse = {
            "SoC": [],
            "CpuCore": ["SoC"],
            "ALU": ["CpuCore"],
            "uart": ["SoC"],
        }
        modules = [(name, f"{name}.sv") for name in module_graph]

        candidates, _ = rank_top_candidates(
            module_graph,
            module_graph_inverse,
            repo_name="demo",
            modules=modules,
        )

        self.assertEqual(candidates[0], "CpuCore")

    def test_distinct_interface_families_prefer_core_over_video_memory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            core = Path(directory, "core_4t.sv")
            video = Path(directory, "vga_mem.sv")
            core.write_text("module core_4t(input PcQ100H, input InstFetchQ101H, output MemAdrsQ103H); endmodule")
            video.write_text("module vga_mem(input address_a, input address_b, output q_a); endmodule")
            graph = {"core_4t": [], "vga_mem": []}
            records = []
            ranked, _ = rank_top_candidates(
                graph, {name: [] for name in graph}, repo_name="riscv-multi-core-lotr",
                modules=[("core_4t", str(core)), ("vga_mem", str(video))],
                ranking_records=records,
            )
            self.assertEqual(ranked[0], "core_4t")
            self.assertEqual({row["top_module"]: row["kind"] for row in records},
                             {"core_4t": "cpu_core", "vga_mem": "unknown"})

    def test_chisel_top_selection_keeps_core_choice(self) -> None:
        module_graph = {
            "Top": ["Core", "Uart"],
            "Core": ["ALU"],
            "ALU": [],
            "Uart": [],
        }
        module_graph_inverse = {
            "Top": [],
            "Core": ["Top"],
            "ALU": ["Core"],
            "Uart": ["Top"],
        }

        top_module = find_chisel_top_module(
            module_graph,
            module_graph_inverse,
            [(name, f"{name}.scala") for name in module_graph],
            repo_name="rocket",
        )

        self.assertEqual(top_module, "Core")

    def test_bluespec_top_selection_keeps_core_choice(self) -> None:
        module_graph = {
            "mkTop": ["mkCore", "mkUart"],
            "mkCore": ["mkALU"],
            "mkALU": [],
            "mkUart": [],
        }
        module_graph_inverse = {
            "mkTop": [],
            "mkCore": ["mkTop"],
            "mkALU": ["mkCore"],
            "mkUart": ["mkTop"],
        }

        top_module = find_bluespec_top_module(
            module_graph,
            module_graph_inverse,
            [(name, f"/repo/Core/{name}.bsv") for name in module_graph],
            repo_name="rocket",
        )

        self.assertEqual(top_module, "mkCore")

    def test_bluespec_add_to_config_uses_save_config(self) -> None:
        with (
            tempfile.TemporaryDirectory() as repo_dir,
            tempfile.TemporaryDirectory() as config_dir,
        ):
            with (
                patch(
                    "processor_discover.core.config_generator._handle_dependency_manager",
                    return_value=False,
                ),
                patch(
                    "processor_discover.core.config_generator._find_and_log_files",
                    return_value=(["Core.bsv"], ".bsv"),
                ),
                patch(
                    "processor_discover.core.config_generator.process_bluespec_project",
                    return_value={"name": "demo", "top_module": "mkCore"},
                ),
                patch(
                    "processor_discover.core.config_generator.save_usable_config",
                ) as save_usable_config,
            ):
                config = generate_processor_config(
                    "https://example.invalid/demo.git",
                    config_dir,
                    add_to_config=True,
                    local_repo=repo_dir,
                )

        self.assertEqual(config["repository"], "https://example.invalid/demo.git")
        save_usable_config.assert_called_once()
        central_config_path, saved_config, processor_name = save_usable_config.call_args.args
        self.assertEqual(central_config_path, config_dir)
        self.assertEqual(saved_config["top_module"], "mkCore")
        self.assertEqual(processor_name, "demo")


if __name__ == "__main__":
    unittest.main()
