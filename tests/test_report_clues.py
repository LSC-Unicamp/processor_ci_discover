"""Selected-top interface evidence and read-only Wrapper handoff."""

import importlib.util
import hashlib
import json
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport, RunContext
from processor_discover.core.config_generator import _save_report_with_context


SCHEMA = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
READER = Path(__file__).parent / "fixtures/wrapper_reader.py"


def _save(tmp_path, file_name, content):
    tmp_path.mkdir(parents=True, exist_ok=True)
    if content is not None:
        (tmp_path / file_name).write_text(content)
    candidate = CandidateResult(top_module="Cpu", top_file=file_name, files=[file_name],
                                status="compilation_success")
    report = DiscoveryReport(repo_name="cpu", candidates=[candidate],
                             successful_candidate=candidate,
                             provenance={"repository_revision": "a" * 40, "repository_dirty": False})
    core = tmp_path / "cpu.json"
    core.write_bytes(b'{"schema_version":"core-config/v1"}\n')
    before_id = report.to_dict()["report_id"]
    path = Path(_save_report_with_context(report, str(tmp_path / "out"), "cpu",
                                          RunContext(repo_root=tmp_path), str(core)))
    saved = json.loads(path.read_bytes())
    assert saved["report_id"] == before_id
    jsonschema.validate(saved, SCHEMA)
    return path, core, saved


@pytest.mark.parametrize("file_name,content,port,detail", [
    ("cpu.sv", "module Other(input logic stray); endmodule\n"
     "module Cpu(input logic [7:0] data_i, output logic axi_awvalid); endmodule\n",
     "data_i", "[7:0]"),
    ("cpu.vhd", "entity Cpu is\nport(data_i : in std_logic_vector(7 downto 0); ready_o : out std_logic);\nend Cpu;\n",
     "data_i", "std_logic_vector(7 downto 0)"),
])
def test_selected_top_clue_and_read_only_reference(tmp_path, file_name, content, port, detail):
    path, core, saved = _save(tmp_path, file_name, content)
    item = next(p for p in saved["interface_clues"]["ports"] if p["name"] == port)
    assert saved["interface_clues"]["top_file_sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert item["direction"] in {"input", "in"}
    assert item["width_or_type_text"] == detail
    assert item["source_location"].startswith(file_name + ":")
    assert item["source_revision"] == "a" * 40
    assert item["status"] == "observed"
    assert all(p["name"] != "stray" for p in saved["interface_clues"]["ports"])
    assert all("protocol" not in p and "connection" not in p and "topology" not in p
               for p in saved["interface_clues"]["ports"])
    assert "integration" not in saved
    spec = importlib.util.spec_from_file_location("wrapper_reader", READER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    handoff = path.parent / saved["wrapper_handoff"]["path"]
    before = (path.read_bytes(), core.read_bytes(), handoff.read_bytes())
    assert any(p["name"] == port for p in module.inspect_clues(path))
    assert (path.read_bytes(), core.read_bytes(), handoff.read_bytes()) == before
    changed = json.loads(path.read_bytes())
    changed["interface_clues"]["ports"][0]["name"] = "tampered"
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="clue payload mismatch"):
        module.inspect_clues(path)


def test_missing_and_conflicting_declarations_are_unknown(tmp_path):
    _, _, saved = _save(tmp_path / "missing", "absent.sv", None)
    assert saved["interface_clues"]["status"] == "unknown"
    assert saved["interface_clues"]["ports"] == []
    _, _, saved = _save(tmp_path / "conflict", "cpu.sv",
                        "module Cpu(input [7:0] data_i, output [3:0] data_i); endmodule\n")
    assert saved["interface_clues"]["ports"][0]["status"] == "unknown"
    assert saved["interface_clues"]["ports"][0]["width_or_type_text"] is None
