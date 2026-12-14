# Verilog dependency closure

`processor_discover.sources.verilog_dependencies.discover_verilog_dependencies`
owns the checkout scan for Verilog and SystemVerilog modules referenced by
preprocessed HDL. It accepts the frontend's preprocessed lines, selected
source paths, and checkout root; it returns a sorted transitive set of source
paths. The caller owns preprocessing and supplies its selected include paths
to that frontend. The scan searches the checkout for module declarations;
include directories are used by preprocessing to resolve headers and do not
limit this scan.

Wrapper imports this Discover API after its existing Verilator `-E` step. The
module-search behavior was moved without changing its matching rules, so
existing Wrapper commands keep the same initial selection and final source
order. The result is a heuristic source proposal: compilation and validation
still establish whether the resulting set is sufficient.

The Python package is installable with `pip install -e .` from this checkout.
Wrapper pins a Discover commit in its requirements for reproducible use.
