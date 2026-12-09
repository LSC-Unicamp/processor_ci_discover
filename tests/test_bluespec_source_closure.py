from pathlib import Path

from processor_discover.core.config_generator import _bluespec_rtl_closure


def test_bsc_closure_selects_emitted_modules_and_shortest_static_provider(tmp_path):
    authored = tmp_path / "authored"
    staged = tmp_path / "staged"
    for root in (authored, staged):
        (root / "src/lib").mkdir(parents=True)
        (root / "vendor/fpga/hdl").mkdir(parents=True)
        (root / "src/lib/FIFO.v").write_text("module FIFO; endmodule\n")
        (root / "vendor/fpga/hdl/FIFO.v").write_text("module FIFO; endmodule\n")
        (root / "src/lib/Unused.v").write_text("module Unused; endmodule\n")
        (root / "vendor/fpga/hdl/mkCore.v").write_text("module mkCore; endmodule\n")
    (staged / "src/mkCore.v").write_text("module mkCore; mkCPU cpu(); endmodule\n")
    (staged / "src/mkCPU.v").write_text("module mkCPU; FIFO fifo(); endmodule\n")

    closure, emitted = _bluespec_rtl_closure(staged, authored, "mkCore")
    assert closure == ["src/mkCPU.v", "src/mkCore.v", "src/lib/FIFO.v"]
    assert emitted == ["src/mkCPU.v", "src/mkCore.v"]
