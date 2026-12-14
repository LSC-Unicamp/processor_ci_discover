from pathlib import Path

from processor_discover.sources.verilog_dependencies import discover_verilog_dependencies


def test_preprocessed_top_expands_transitive_module_sources(tmp_path: Path) -> None:
    root = tmp_path / "core"
    root.mkdir()
    top = root / "top.sv"
    middle = root / "middle.sv"
    leaf = root / "nested" / "leaf.v"
    leaf.parent.mkdir()
    unused = root / "unused.sv"
    top.write_text("module top; middle u_middle(); endmodule\n")
    middle.write_text("module middle; leaf u_leaf(); endmodule\n")
    leaf.write_text("module leaf; endmodule\n")
    unused.write_text("module unused; endmodule\n")

    selected = discover_verilog_dependencies(
        top.read_text().splitlines(), [str(top)], str(root)
    )

    assert selected == sorted([str(top), str(middle), str(leaf)])
    assert str(unused) not in selected
