from pathlib import Path

from processor_discover.sources.vhdl_library_plan import plan_vhdl_libraries


def test_source_owned_manifests_select_order_and_libraries(tmp_path: Path) -> None:
    for library in ("alpha", "beta"):
        directory = tmp_path / "lib" / library / "rtl"
        directory.mkdir(parents=True)
        (directory.parent / "dirs.txt").write_text("rtl\n")
    alpha = tmp_path / "lib/alpha/rtl"
    beta = tmp_path / "lib/beta/rtl"
    (alpha / "vhdlsyn.txt").write_text("pkg.vhd\n")
    (beta / "vhdlsyn.txt").write_text("top.vhd\n")
    (alpha / "pkg.vhd").write_text("package helper is constant X: integer := 1; end;\n")
    (beta / "top.vhd").write_text(
        "library alpha; use alpha.helper.all; entity top is end; "
        "architecture rtl of top is begin end;\n"
    )
    plan = plan_vhdl_libraries(str(tmp_path), "lib/beta/rtl/top.vhd")
    assert plan is not None
    assert plan.files == ("lib/alpha/rtl/pkg.vhd", "lib/beta/rtl/top.vhd")
    assert plan.libraries == {
        "lib/alpha/rtl/pkg.vhd": "alpha", "lib/beta/rtl/top.vhd": "beta"
    }


def test_manifest_path_escape_fails_closed(tmp_path: Path) -> None:
    directory = tmp_path / "lib/alpha/rtl"
    directory.mkdir(parents=True)
    (directory.parent / "dirs.txt").write_text("rtl\n")
    (directory / "top.vhd").write_text("entity top is end;\n")
    (directory / "vhdlsyn.txt").write_text("top.vhd\n../../../../other.vhd\n")
    assert plan_vhdl_libraries(str(tmp_path), "lib/alpha/rtl/top.vhd") is None
