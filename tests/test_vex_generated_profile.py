import pytest

from processor_discover.core.config_generator import normalize_generated_config


def test_vex_profile_uses_native_order_and_preserves_default(tmp_path, monkeypatch):
    (tmp_path / "VexRiscv.v").write_text("module VexRiscv; endmodule\n")
    commands = []

    def run(command, **kwargs):
        commands.append((command, kwargs["cwd"]))
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr("processor_discover.core.config_generator.subprocess.run", run)
    base = {"is_simulable": True, "files": ["VexRiscv.v"], "top_module": "VexRiscv"}
    evidence = []
    normalize_generated_config(base.copy(), str(tmp_path), invocation_sink=evidence,
                               comparison_profile="rv_bench_rtl_validation")
    profile = commands[-1][0]
    assert profile[:11] == ["verilator", "--lint-only", "-Wall", "--no-timing",
                             "-Wno-PROCASSWIRE", "--relative-includes", "-DEN_EXCEPT",
                             "-DEN_RVZICSR", "--language", "1800-2017", "--sv"]
    assert profile[-3:] == ["--top-module", "VexRiscv", str(tmp_path / "VexRiscv.v")]
    assert evidence[0]["argv"] == profile and evidence[0]["cwd"] == str(tmp_path)
    normalize_generated_config(base.copy(), str(tmp_path))
    assert commands[-1][0] == ["verilator", "--lint-only", "--no-timing",
                               "-Wno-fatal", "--top-module", "VexRiscv", "VexRiscv.v"]


def test_vex_profile_rejects_other_inputs(tmp_path):
    with pytest.raises(ValueError, match="unsupported generated RTL comparison profile"):
        normalize_generated_config({}, str(tmp_path), comparison_profile="other")
    (tmp_path / "VexRiscv.v").write_text("module VexRiscv; endmodule\n")
    with pytest.raises(ValueError, match="unsupported pinned VexRiscv"):
        normalize_generated_config({"is_simulable": True, "files": ["VexRiscv.v"],
                                    "top_module": "Other"}, str(tmp_path),
                                   comparison_profile="rv_bench_rtl_validation")
