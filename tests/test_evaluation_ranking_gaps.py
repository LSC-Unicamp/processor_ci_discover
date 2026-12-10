"""Small source-backed cases for bounded autonomous candidate ranking."""

from processor_discover.sources.top_selection import (
    _candidate_source_priority,
    _readme_source_roots,
    rank_top_candidates,
)


def test_board_deployment_shells_do_not_exhaust_cpu_attempts(tmp_path):
    root = tmp_path
    pipeline = root / "pipeline.v"
    pipeline.write_text("module Pipeline(input instr_addr, output mem_addr); endmodule\n")
    modules = [("Pipeline", str(pipeline))]
    for tool in ("icestorm", "quartus", "vivado", "libero", "diamond"):
        board = root / "scripts" / tool / "board.v"
        board.parent.mkdir(parents=True)
        board.write_text("module top(input clk); Pipeline cpu(); endmodule\n")
        modules.append(("top", str(board)))
    graph = {"top": ["Pipeline"], "Pipeline": []}
    inverse = {"top": [], "Pipeline": ["top", "helper_a", "helper_b"]}
    records = []
    ranked, _ = rank_top_candidates(graph, inverse, repo_name="board-demo",
                                    modules=modules, ranking_records=records)
    assert ranked[0] == "Pipeline"
    assert next(row for row in records if row["top_module"] == "Pipeline")["eligible"]
    assert not any(row["eligible"] for row in records if row["top_module"] == "top")


def test_latest_numbered_lab_source_is_first_same_name_variant():
    paths = ["Lab2/SourceCode/Core.v", "Lab4/lab4-1-Srccode/Core.v",
             "Lab4/lab4-2-Srccode/Core.v", "Lab3/CPUSrcCode/Core.v"]
    ordered = sorted(paths, key=_candidate_source_priority)
    assert ordered[0] == "Lab4/lab4-2-Srccode/Core.v"
    assert ordered[-1] == "Lab2/SourceCode/Core.v"


def test_root_readme_link_prioritizes_authored_same_name_source(tmp_path):
    preferred = tmp_path / "rtl" / "linux"
    alternative = tmp_path / "rtl" / "mcycle"
    preferred.mkdir(parents=True)
    alternative.mkdir(parents=True)
    (tmp_path / "README.md").write_text(
        "[Linux core](https://example.org/project/tree/main/rtl/linux)\n")
    linux_file = preferred / "CpuCore.v"
    other_file = alternative / "CpuCore.v"
    for file in (linux_file, other_file):
        file.write_text("module CpuCore(input clk); endmodule\n")
    roots = _readme_source_roots(str(tmp_path))
    assert roots == (preferred.as_posix(),)
    assert sorted([str(other_file), str(linux_file)],
                  key=lambda path: _candidate_source_priority(path, "project", roots))[0] == str(linux_file)
    records = []
    rank_top_candidates({"CpuCore": []}, {"CpuCore": []}, repo_name="project",
                        modules=[("CpuCore", str(other_file)), ("CpuCore", str(linux_file))],
                        ranking_records=records, preferred_source_roots=roots)
    assert records[0]["top_file"] == str(linux_file)


def test_board_shell_remains_available_when_it_is_the_only_top(tmp_path):
    board = tmp_path / "scripts" / "vivado" / "top.v"
    board.parent.mkdir(parents=True)
    board.write_text("module top(input clk); endmodule\n")
    ranked, _ = rank_top_candidates({"top": []}, {"top": []}, repo_name="board-demo",
                                    modules=[("top", str(board))])
    assert ranked == ["top"]


def test_bus_wrapper_with_processor_pipeline_remains_eligible(tmp_path):
    wrapper = tmp_path / "wb_vscale.v"
    wrapper.write_text("module wb_vscale(input clk, output ready); vscale_pipeline cpu(); endmodule\n")
    pipeline = tmp_path / "vscale_pipeline.v"
    pipeline.write_text("module vscale_pipeline(input clk); endmodule\n")
    records = []
    ranked, _ = rank_top_candidates(
        {"wb_vscale": ["vscale_pipeline"], "vscale_pipeline": []},
        {"wb_vscale": [], "vscale_pipeline": ["wb_vscale"]},
        repo_name="wb_riscvscale", modules=[("wb_vscale", str(wrapper)),
                                             ("vscale_pipeline", str(pipeline))],
        ranking_records=records,
    )
    assert "wb_vscale" in ranked
    assert next(row for row in records if row["top_module"] == "wb_vscale")["kind"] == "cpu_core"


def test_distinctive_repository_model_token_surfaces_hdl_wrapper(tmp_path):
    modules = []
    for name in ("openE902", "cr_iu_top", "cr_had_top", "cr_clic_top",
                 "cr_cp0_top", "cr_pmp_top", "cr_bmu_top"):
        path = tmp_path / f"{name}.v"
        path.write_text(f"module {name}(input clk); endmodule\n")
        modules.append((name, str(path)))
    graph = {name: [] for name, _ in modules}
    inverse = {name: [] for name, _ in modules}
    records = []
    ranked, _ = rank_top_candidates(graph, inverse, repo_name="T-Head_E902",
                                    modules=modules, ranking_records=records)
    assert ranked.index("openE902") < 5
    wrapper = next(row for row in records if row["top_module"] == "openE902")
    assert wrapper["score_components"]["repository_match"] == 2500

    generic_records = []
    rank_top_candidates(graph, inverse, repo_name="vendor-rv32", modules=modules,
                        ranking_records=generic_records)
    generic = next(row for row in generic_records if row["top_module"] == "openE902")
    assert not generic["score_components"].get("repository_match")


def test_structural_processor_top_survives_generic_wrapper_penalty(tmp_path):
    top = tmp_path / "src" / "riscv_soc_top.v"
    top.parent.mkdir()
    top.write_text("module riscv_soc_top(input clk, output ready); "
                   "fetch_stage f(); decode_stage d(); execute_stage e(); endmodule\n")
    core = tmp_path / "src" / "riscv_core.v"
    core.write_text("module riscv_core(input clk); endmodule\n")
    modules = [("riscv_soc_top", str(top)), ("riscv_core", str(core))]
    graph = {"riscv_soc_top": ["fetch_stage", "decode_stage", "execute_stage"],
             "riscv_core": [], "fetch_stage": [], "decode_stage": [], "execute_stage": []}
    inverse = {"riscv_soc_top": [], "riscv_core": [],
               "fetch_stage": ["riscv_soc_top"],
               "decode_stage": ["riscv_soc_top"],
               "execute_stage": ["riscv_soc_top"]}
    records = []
    ranked, _ = rank_top_candidates(graph, inverse, repo_name="processor-project",
                                    modules=modules, ranking_records=records)
    assert "riscv_soc_top" in ranked
    row = next(item for item in records if item["top_module"] == "riscv_soc_top")
    assert row["eligible"] and row["kind"] == "cpu_core"
