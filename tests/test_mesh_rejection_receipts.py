"""Failed parametric saves expose repair locations without altering evidence."""

import copy
import hashlib
import json

from scripts.tool_scripts.bim_agent_parametric import _alignment_spaces
from scripts.tool_scripts.bim_agent_replies import compact_reply, read_report


def test_repeated_geometry_failures_keep_width_step_and_legacy_lines(tmp_path):
    plan = {"templates": {"T": {"spaces": [{"id": n} for n in ("Office05", "Office11", "Core")]}},
            "instances": [{"id": f"F{i}", "template": "T", "height": 3, "z": 3 * i} for i in range(16)]}
    rows = [{"type": "thin_space", "space_id": f"F{i}:Office05", "width_m": 0.4,
             "tolerance_m": 0.6, "minimum_width_location": {"axis": "x", "coordinate_m": 9.6},
             "fix": "Check the floor plan.", "objects": [{"space_id": f"F{i}:Office05"}]}
            for i in range(16)]
    rows.extend({"type": "small_step", "objects": [{"space_id": f"F{i}:Office11"}],
                 "width_m": 0.2, "tolerance_m": 0.3, "endpoints_m": [[35.5, 22.1], [35.7, 22.1]]}
                for i in range(16))
    rows.append({"type": "alignment", "lines": [{"source_space_ids": ["F0:Core"]}]})
    reg = {"status": "rejected", "rejections": rows, "axis_rule_applicability": {"trace": "x" * 40000},
           "read": {"arguments": {"report_file": "separate-report", "json_pointer": ""}}}
    locations = _alignment_spaces(plan, reg)
    assert locations["affected_source_space_count"] == 33
    assert {r["parametric_space"]: r["affected_instances"] for r in locations["shown"]} == {
        "/templates/T/spaces/0": 16, "/templates/T/spaces/1": 16, "/templates/T/spaces/2": 1}
    assert locations["read_all_rejections"] == {"report_file": "separate-report", "json_pointer": "/rejections"}
    result = {"status": "error", "error_stage": "source_hard_constraints",
              "regularization": reg, "error_details": {"alignment_spaces": locations},
              "draft": "failed.json", "draft_sha256": "a" * 64, "saved_candidate": None}
    snapshot = copy.deepcopy(result)
    reply = compact_reply(tmp_path, "build_bim", result)
    assert result == snapshot and reply["error_details"]["alignment_spaces"] == locations
    assert reply["draft"] == "failed.json" and reply["draft_sha256"] == "a" * 64
    issues = reply["error_details"]["source_constraints"]
    assert issues["counts_by_type"] == {"thin_space": 16, "small_step": 16, "alignment": 1}
    assert issues["rejections"] == [rows[0], rows[16], rows[32]]
    assert issues["omitted_count"] == 30
    report = (tmp_path / reply["details_file"]).read_bytes()
    assert json.loads(report) == snapshot and hashlib.sha256(report).hexdigest() == reply["details_sha256"]
    page = read_report(tmp_path, reply["details_file"], 0, 2, json_pointer=issues["full_rejections_pointer"])
    assert page["next"]["json_pointer"] == "/regularization/rejections"
    assert page["next"]["offset"] == 2
    assert len(json.dumps(reply, ensure_ascii=False).encode()) <= 24000


def test_error_receipt_preserves_role_and_opening_pointers_without_alignment_metadata(tmp_path):
    role = {"code": "invalid_role", "pointer": "/templates/T/spaces/1/role", "message": "invalid role"}
    opening = {"code": "invalid_field", "pointer": "/templates/T/doors/2/state",
               "message": "Set state to open.", "allowed_values": ["open"]}
    fields = [{"code": "missing_field", "pointer": f"/templates/T/spaces/{i}/source_refs"} for i in range(300)]
    result = {"status": "error", "error_stage": "source_hard_constraints",
              "error_details": {"field_diagnostics": [*fields, role, opening], "audit": "x" * 50000},
              "regularization": {"rejections": [{"type": "thin_space", "floor_id": "L1",
                                                  "space_id": "L1:Office", "objects": [{"tag": "x" * 20000}]}]},
              **{f"extra_{i}": "x" * 2000 for i in range(20)}}
    reply = compact_reply(tmp_path, "build_bim", result)
    errors = reply["error_details"]
    assert role in errors["field_diagnostics"] and opening in errors["field_diagnostics"]
    assert errors["field_diagnostic_count"] == len(fields) + 2
    assert errors["full_field_diagnostics_pointer"] == "/error_details/field_diagnostics"
    assert errors["source_constraints"]["rejections"][0]["space_id"] == "L1:Office"
    assert json.loads((tmp_path / reply["details_file"]).read_bytes()) == result
    assert len(json.dumps(reply, ensure_ascii=False).encode()) <= 24000


def test_legacy_rejection_without_details_or_report_reader(tmp_path):
    row = {"type": "small_step", "space_id": "L:step", "width_m": 0.2, "tolerance_m": 0.3}
    result = {"status": "error", "error_stage": "source_hard_constraints",
              "regularization": {"status": "rejected", "rejections": [row]}}
    assert _alignment_spaces({}, {}) is None
    reply = compact_reply(tmp_path, "build_bim", result)
    assert reply["error_details"]["source_constraints"]["rejections"] == [row]
    assert json.loads((tmp_path / reply["details_file"]).read_bytes()) == result
