"""Read-only example of a Wrapper consumer of a saved Discover clue reference."""

import json
import hashlib
from pathlib import Path

from processor_discover.reporting.wrapper_handoff import verify_handoff_reference


def inspect_clues(report_path: Path) -> list[dict]:
    report = json.loads(report_path.read_bytes())
    handoff_path = report_path.parent / report["wrapper_handoff"]["path"]
    handoff = json.loads(handoff_path.read_bytes())
    if not verify_handoff_reference(handoff):
        raise ValueError("invalid saved handoff")
    if handoff["digest"] != report["wrapper_handoff"]["digest"]:
        raise ValueError("handoff digest mismatch")
    reference = handoff["interface_clue_ref"]
    if reference["report_id"] != report["report_id"] or reference["json_pointer"] != "/interface_clues":
        raise ValueError("clue reference mismatch")
    clues = report["interface_clues"]
    if reference["candidate_id"] != clues["candidate_id"]:
        raise ValueError("selected candidate mismatch")
    clue_bytes = json.dumps(clues, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False).encode("utf-8")
    if hashlib.sha256(clue_bytes).hexdigest() != reference["sha256"]:
        raise ValueError("clue payload mismatch")
    return list(clues["ports"])
