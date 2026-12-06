"""Compact model-facing summaries with hash-bound access to complete replies. Preserve IDs, draft hashes, calibration, coordinates and opening heights."""
from __future__ import annotations

import copy
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

COMPACT_TOOLS = frozenset({'build_bim', 'build_plan_bim', 'revise_bim', 'revise_plan_bim',
                          'build_parametric_bim', 'patch_parametric_bim', 'assemble_plan_bim', 'check_openings', 'finish_bim',
                          'claim_transaction', 'view_pixel_profile'})


def pick(value, keys):
    return {key: value[key] for key in keys if key in value}


def measurement_summary(result):
    """Presentation only; keep every query, numeric conclusion and caveat."""
    summary = copy.deepcopy(result)
    omitted = []
    for key in ("pixel_buffer_npz", "samples", "segments", "coplanar_triangles", "point_touches"):
        if key in summary:
            value = summary.pop(key)
            omitted.append({"field": key, **({"count": len(value)} if isinstance(value, list) else {})})
    for query in summary.get("queries", ()):
        triangle = query.pop("triangle_surface_evidence", None)
        if triangle is not None:
            query["surface_summary"] = {key: triangle[key] for key in (
                "global_face_id", "triangle_normal_xyz", "plane_tilt_from_vertical_degrees",
                "horizontal_surface_trace_direction_degrees", "material_alpha_mode",
                "material_geometry_caveat") if key in triangle}
    if any("triangle_surface_evidence" in row for row in result.get("queries", ())):
        omitted.append({"field": "queries[].triangle_surface_evidence"})
    if omitted:
        summary["omitted_detail_fields"] = omitted
    return summary


def table(rows):
    """Keep every selected value and its column while writing repeated keys once."""
    if not rows:
        return rows
    columns = list(dict.fromkeys(key for row in rows for key in row))
    return dict(columns=columns, rows=[[row.get(key) for key in columns] for row in rows])


def compilation_summary(value, *, inventory_present=False):
    result = pick(value, ('mode', 'floor_id', 'image_name', 'image_size', 'space_count', 'footprint'))
    result['calibration'] = pick(value.get('calibration', {}),
        ('status', 'world_metres_per_pixel', 'x_anchors', 'y_anchors'))
    result['partition_mapping'] = [pick(row, ('id', 'partition_id', 'pixel_points', 'world_points_m'))
                                   for row in value.get('partition_mapping', [])]
    result['space_mapping'] = [pick(row, ('space_id', 'seed', 'source_refs'))
                               for row in value.get('space_mapping', [])]
    result['opening_hosts'] = [pick(row, ('opening_id', 'p1_pixel', 'p2_pixel', 'width_m')) if inventory_present
                               else {k: v for k, v in row.items() if k != 'source_refs'}
                               for row in value.get('opening_hosts', [])]
    for key in ('partition_mapping', 'space_mapping', 'opening_hosts'):
        result[key] = table(result[key])
    return result


def inventory_summary(value):
    result = pick(value, ('counts', 'opening_count', 'scope'))
    result['floors'] = []
    for floor in value.get('floors', []):
        row = pick(floor, ('floor_id', 'counts', 'opening_count'))
        columns = ('id', 'kind', 'space_ids', 'plan_endpoints', 'z_m', 'exterior')
        if any('floor_ids' in opening for opening in floor.get('openings', [])):
            columns += ('floor_ids',)
        row['columns'], row['rows'] = list(columns), []
        for opening in floor.get('openings', []):
            item = dict(opening)
            zs = [v[2] for v in opening.get('vertices', [])]
            if zs:
                item['z_m'] = [min(zs), max(zs)]
            row['rows'].append([item.get(key) for key in columns])
        result['floors'].append(row)
    result['spaces'] = table([pick(row, ('space_id', 'floor_id', 'opening_count', 'counts'))
                             for row in value.get('spaces', [])])
    return result


def projection_summary(value):
    # The image itself is still delivered, so retain its coordinate frame/legend.
    rows = []
    for row in value:
        summary = pick(row, ('candidate', 'floor_id', 'image', 'image_sha256', 'source_model_sha256', 'anchors',
            'box_original_pixels', 'original_size', 'returned_size', 'original_pixels_per_returned_pixel',
            'overlay_image', 'overlay_metadata', 'legend', 'out_of_image', 'calibration_unverified',
            'drawing_fidelity', 'automatic_projection', 'trigger_action'))
        if 'reused_calibration' in row:
            summary['reused_calibration'] = pick(row['reused_calibration'],
                ('calibration_id', 'registered_by_candidate', 'image', 'floor_id'))
        evidence = row.get('wall_evidence_projection', {})
        if evidence.get('endpoints') or evidence.get('walls'):
            summary['wall_evidence_projection'] = evidence
        rows.append(summary)
    return rows



def height_summary(report):
    result = copy.deepcopy(report)
    rows = result.get('openings', [])
    # Missing bindings are a coverage limit, not an individual geometric fault.
    retained = [r for r in rows if r.get('evidence') or r.get('status') != 'missing'
                or set(r.get('issues', [])) - {'no_current_height_binding'}]
    result['openings'] = retained
    result['unbound_without_other_issues'] = len(rows) - len(retained)
    return result


def change_fields(rows):
    result = []
    for row in rows:
        if 'before' not in row and 'after' not in row:
            result.append(row)
            continue
        before, after = row.get('before'), row.get('after')
        if not isinstance(before, dict) or not isinstance(after, dict):
            fields = sorted((before or after or {}).keys())
        else:
            fields = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        result.append(dict(kind=row.get('kind'), id=row['id'], fields=fields,
            change='added' if before is None else 'removed' if after is None else 'updated'))
    return result


def precision_summary(report):
    if report.get('status') not in {'reported', 'pass', 'rejected'}:
        return report
    result = pick(report, ('schema', 'status', 'source_model_sha256', 'total', 'counts', 'evidence_errors',
                           'axis_rule_applicability', 'warnings', 'warning_count', 'warning_counts',
                           'policy_classification'))
    placement = copy.deepcopy(report.get('wall_placement', {}))
    if placement:
        # No truncation, including serious placement findings after the fourth.
        if placement.get('status') == 'not_assessed' and not placement.get('total'):
            placement = pick(placement, ('status', 'checked_positions', 'total', 'reason', 'skipped', 'calibration_errors'))
        elif not placement.get('total'):
            placement.pop('items', None)
        result['wall_placement'] = placement
    changes = report.get('changes', {})
    result['comparison'] = pick(changes, ('status', 'previous_candidate'))
    if not report.get('items') and not changes.get('resolved'):
        c = report.get('coverage', {})
        tolerances = {f: t.get('default_m') for f, t in report.get('tolerances', {}).items()}
        finding_label = "0 blocking precision findings" if report.get('warning_count') or report.get('warnings') else "0 findings"
        result['coverage'] = (f"{finding_label}; floors {c.get('floors', [])}, tolerances m {tolerances}, "
            f"storey pairs {c.get('adjacent_storey_pairs', [])}, {c.get('orthogonal_wall_lines', 0)} wall lines; "
            f"unassessed floors {c.get('floors_without_tolerance', [])}, "
            f"nonorthogonal walls {c.get('nonorthogonal_walls_not_checked', 0)}; "
            f"not checked: {', '.join(report.get('not_checked', []))}; source/basis in details_file.")
        return result
    result.update(pick(report, ('coverage', 'tolerances', 'not_checked', 'meaning')))
    lines, identities, groups = {}, {}, defaultdict(list)
    def line_id(line):
        key = json.dumps(line, sort_keys=True)
        if key not in identities:
            identity = 'L' + str(len(lines) + 1)
            identities[key] = identity
            lines[identity] = line
        return identities[key]
    rows = [(row, 'new' if i in changes.get('new', []) else 'unchanged'
             if i in changes.get('unchanged', []) else 'current') for i, row in enumerate(report['items'])]
    rows += [(row, 'resolved') for row in changes.get('resolved', [])]
    for row, state in rows:
        item = {k: v for k, v in row.items() if k != 'type'}
        for key in ('lines', 'align_to_options'):
            if key in item:
                item[key] = [line_id(v) for v in item[key]]
        if 'align_to' in item:
            item['align_to'] = line_id(item['align_to'])
        groups[(row['type'], state)].append(item)
    result['wall_lines'] = table([dict(line_id=identity, **line) for identity, line in lines.items()])
    result['groups'] = []
    for (kind, state), rows in groups.items():
        common = {key: value for key, value in rows[0].items()
                  if len(rows) > 1 and all(row.get(key) == value for row in rows[1:])}
        result['groups'].append(dict(type=kind, change=state, common=common,
            **table([{k: v for k, v in row.items() if k not in common} for row in rows])))
    return result


def profile_summary(result):
    reply = copy.deepcopy(result)
    for key in ('panel_note', 'evidence_note', 'display_note'):
        reply.pop(key, None)
    positive = reply.pop('positive_support_runs', [])
    reply['positive_support_summary'] = dict(run_count=len(positive),
        local_peak_count=sum(len(row.get('support_peaks', [])) for row in positive),
        max_count=max((row.get('max_count', 0) for row in positive), default=0))
    def excluded(value):
        return {**pick(value, ('coordinate_count', 'matching_pixels', 'minimum_count', 'support_length')),
                'interval_count': len(value.get('intervals', []))}
    reply['threshold_excluded_support'] = excluded(result.get('threshold_excluded_support', {}))
    cross = result.get('cross_axis_profile', {})
    reply['cross_axis_profile'] = {**pick(cross, ('axis', 'min_fraction', 'minimum_count', 'support_length')),
        'run_count': len(cross.get('runs', [])),
        'max_count': max((r.get('max_count', 0) for r in cross.get('runs', [])), default=0),
        'threshold_excluded_support': excluded(cross.get('threshold_excluded_support', {}))}
    crop = reply.get('crop_context', {})
    crop.pop('note', None)
    edges = crop.pop('edge_support_intervals', {})
    crop['edge_interval_counts'] = {k: len(v) for k, v in edges.items()}
    return reply


def _repair_examples(rows, budget):
    """Show different failure types before repeated instances of the same problem."""
    examples = {}
    for index, row in enumerate(rows):
        kind = row.get('type') or row.get('code') or 'unknown'
        field = row.get('pointer', '').rsplit('/', 1)[-1]
        examples.setdefault((kind, field), (index, row))
    shown = []
    ordered = sorted(examples, key=lambda key: key[1] not in ('role', 'kind', 'state'))
    for key in ordered:
        index, row = examples[key]
        if len(shown) >= 6:
            break
        if _reply_bytes(row) > 1800:
            # Keep a large issue locatable even when its object or pointer list spans many floors.
            excerpt = {'report_index': index, 'partial': True}
            for key in ('type', 'code', 'pointer', 'space_id', 'floor_id', 'path', 'minimum_width_location',
                        'width_m', 'tolerance_m', 'endpoints_m', 'message', 'fix', 'allowed_values',
                        'objects', 'lines', 'related_pointers'):
                if key in row:
                    value = row[key][:2] if key in ('objects', 'lines', 'related_pointers') else row[key]
                    if _reply_bytes({**excerpt, key: value}) <= 1800:
                        excerpt[key] = value
            row = excerpt
        if _reply_bytes([*shown, row]) <= budget:
            shown.append(row)
    return shown


def _repair_feedback(reply):
    # Keep the unmodified arrays in the hash-bound report. Model-visible errors
    # must fit alongside the draft handle, even if the generic report view pages.
    details = reply.get('error_details') or {}
    reg = reply.get('regularization') or {}
    rows = reg.get('rejections') if isinstance(reg, dict) else None
    if reply.get('error_stage') == 'source_hard_constraints' and rows:
        examples = _repair_examples(rows, 4200)
        counts = defaultdict(int)
        for row in rows:
            counts[row.get('type', 'unknown')] += 1
        details['source_constraints'] = {
            'rejected_count': len(rows), 'counts_by_type': dict(counts),
            'rejections': examples, 'omitted_count': len(rows) - len(examples),
            'full_rejections_pointer': '/regularization/rejections'}
        reply['regularization'] = pick(reg, ('status', 'rule_version', 'rejected_count', 'report_file',
                                             'report_sha256', 'read'))
    fields = details.get('field_diagnostics')
    if fields and _reply_bytes(fields) > 5000:
        details['field_diagnostics'] = _repair_examples(fields, 5000)
        details['field_diagnostic_count'] = len(fields)
        details['full_field_diagnostics_pointer'] = '/error_details/field_diagnostics'
    if (fields or 'source_constraints' in details) and _reply_bytes(details) > 16000:
        # A verbose sibling (e.g. an audit history) must not crowd out the actual fields.
        bounded = {'full_details_pointer': '/error_details'}
        for key in ('field_diagnostics', 'field_diagnostic_count', 'full_field_diagnostics_pointer',
                    'alignment_spaces', 'source_constraints', 'host_diagnostics', 'reciprocal_openings', *details):
            if key in details and _reply_bytes({**bounded, key: details[key]}) <= 16000:
                bounded[key] = details[key]
        details = bounded
    if details:
        reply['error_details'] = details


def summarize_reply(result):
    """Pure presentation: errors, findings, IDs, heights and geometry stay explicit."""
    reply = copy.deepcopy(result)
    architectural = reply.get('architectural_diagnostics', {})
    for row in architectural.get('rejections', []):
        if row['code'] == 'volume_contact_changed' and row.get('members'):
            reply['error_details'] = {**reply.get('error_details', {}), 'volume_contact': row,
                                      'submitted_proposal': architectural.get('submitted_proposal')}
            break
    reciprocal = (reply.get('error_details') or {}).get('reciprocal_openings')
    if reciprocal:
        shown = []
        for pair in reciprocal['pairs']:
            if _reply_bytes([*shown, pair]) > 3600:
                break
            shown.append(pair)
        if len(shown) < reciprocal['pair_count']:
            reciprocal.update(pairs=shown, omitted_pair_count=reciprocal['pair_count'] - len(shown),
                full_pairs_pointer='/error_details/reciprocal_openings/pairs')
    _repair_feedback(reply)
    mesh_feedback = reply.get('mesh_feedback')
    if isinstance(mesh_feedback, dict):
        # Images have already been attached. Keep all selected overlay IDs and
        # their current source binding visible, rather than hiding them behind a
        # generic large-field reference that requires another collection call.
        mesh_feedback['overlays'] = [
            pick(row, ('overlay_id', 'candidate', 'observation', 'image_file', 'source_file_sha256'))
            for row in mesh_feedback.get('overlays', [])]
        mesh_feedback['overlay_ids'] = [row['overlay_id'] for row in mesh_feedback['overlays']]
        if _reply_bytes(mesh_feedback) > 2800 and mesh_feedback['overlays']:
            rows = mesh_feedback['overlays']
            for key in ('candidate', 'source_file_sha256'):
                if key in rows[0] and all(row.get(key) == rows[0][key] for row in rows):
                    mesh_feedback[key] = rows[0][key]
                    for row in rows:
                        row.pop(key)
        mesh_feedback['details'] = 'Full overlay metadata is in this reply details_file and mesh_overlays/<overlay_id>.json.'
    route = reply.get('edit_route')
    if isinstance(route, dict) and _reply_bytes(route) > 2800:
        for target in route.get('targeted_parametric_paths', []):
            affected = target.pop('affected_object_ids', [])
            target['affected_object_count'] = len(affected)
            target['affected_object_id_sample'] = affected[:3]
            target['omitted_affected_object_count'] = max(0, len(affected) - 3)
            for key in ('current_declaration', 'coordinate_contract', 'apply_condition'):
                target.pop(key, None)
        route['scope_condition'] = (
            'Shared paths affect every declared instance. Apply proposed_patch only for that scope; '
            'untranslated_changes still require a parameter decision. Full declarations and IDs are in details_file.')
    precision = reply.get('building_precision')
    if isinstance(precision, dict):
        reply['building_precision'] = precision_summary(precision)
    if isinstance(reply.get('height_coverage'), dict):
        reply['height_coverage'] = height_summary(reply['height_coverage'])
    for key in ('opening_inventory', 'inventory'):
        if isinstance(reply.get(key), dict):
            reply[key] = inventory_summary(reply[key])
    if isinstance(reply.get('plan_compilation'), dict):
        reply['plan_compilation'] = compilation_summary(reply['plan_compilation'], inventory_present='opening_inventory' in reply)
    if isinstance(reply.get('source_image_projections'), list):
        reply['source_image_projections'] = projection_summary(reply['source_image_projections'])
    if isinstance(reply.get('provenance'), dict):
        # plan_input and assembly already exist at the top level; hash bindings
        # and claim application file references remain in their original places.
        reply['provenance'] = {k: v for k, v in reply['provenance'].items()
                               if k not in {'plan_input', 'plan_assembly'}}
    application = reply.get('claim_application')
    if (isinstance(application, dict) and 'submitted_operations' in application
            and application['submitted_operations'] == application.get('resolved_operations')):
        # These are the exact operations the caller just supplied, not new facts.
        application.pop('submitted_operations')
        application.pop('resolved_operations')
        application['submitted_operations_equal_resolved'] = True
    if isinstance(application, dict):
        if 'changes' in application:
            application['changes'] = change_fields(application['changes'])
        if isinstance(application.get('outside_declared_scope'), list):
            application['outside_declared_scope'] = change_fields(application['outside_declared_scope'])
    return reply


def _reply_bytes(value):
    return len(json.dumps(value, ensure_ascii=False).encode('utf-8'))


def _mesh_patch_receipt(reply, document):
    """Prefer the actual edit handle and delta over previews of audit JSON.

    Only fold static contracts on a verified parametric save with a full
    hash-bound report. Keep errors, repair evidence and non-passing audits.
    """
    selection = document.get("source_plan_selection") or {}
    if not isinstance(selection, dict):
        return reply
    if selection.get("deferred_floor_ids"):
        attachments = pick(selection, ("attached_floor_ids", "deferred_floor_ids", "read_any_floor"))
        if not isinstance(reply.get("source_plan_selection", {}).get("attached_floor_ids"), list):
            reply["plan_attachments"] = attachments
    plan = document.get("parametric") or {}
    if (not isinstance(plan, dict) or not document.get("mesh_frame") or not document.get("source_geometry_ready")
            or plan.get("status") != "current" or not plan.get("patch")
            or (document.get("source_validation") or {}).get("status") != "pass"
            or (document.get("edit_route") or {}).get("patch_allowed") is not True):
        return reply
    route = reply.get("edit_route")
    if isinstance(route, dict) and route.get("patch_allowed") is True:
        for key in ("generic_contract", "patch_contract"):
            route.pop(key, None)
    if isinstance(reply.get("parametric"), dict) and "reference" in reply["parametric"]:
        reply["parametric"] = pick(plan, ("status", "plan_sha256", "patch", "fidelity"))
    precision = document.get("building_precision") or {}
    placement = precision.get("wall_placement") or {}
    if (precision.get("status") == "pass" and precision.get("total") == 0
            and not any(precision.get(k) for k in ("items", "evidence_errors", "warnings", "warning_count"))
            and not placement.get("items") and not placement.get("delivery_blocked")
            and not (precision.get("changes") or {}).get("resolved")
            and isinstance(reply.get("building_precision"), dict) and "reference" in reply["building_precision"]):
        reply["building_precision"] = {
            **pick(precision, ("status", "total", "counts", "not_checked")),
            "wall_placement": pick(placement, ("status", "reason", "checked_positions", "total")),
            "coverage": pick(precision.get("coverage") or {}, ("floors_without_tolerance",
                "orthogonal_wall_lines", "nonorthogonal_walls_not_checked", "nonorthogonal_space_ids_not_checked")),
        }
    # All sections remain readable by JSON pointer on the original details_file.
    if "report_view" in reply and "details_file" in reply:
        reply.pop("report_view")
    reply["details_read"] = ('read_candidate_items(candidate="", collection="report", report_file=details_file, '
                             'json_pointer="/edit_route/patch_contract"); use any report pointer or "" for root.')
    return reply


def compact_reply(run: Path, tool: str, result: dict, *, full_result: dict | None = None,
                  force: bool = False) -> dict:
    if tool not in COMPACT_TOOLS and not force:
        return result
    # Even a small failed transaction must expose its complete diagnostics via
    # the same hash-bound report reader as a compacted large result.
    force = force or bool(result.get('failure_summary'))
    reply = profile_summary(result) if tool == 'view_pixel_profile' else summarize_reply(result)
    large = _reply_bytes(reply) > 24000
    if reply == result and full_result is None and not large and not force:
        return result
    raw = (json.dumps(result if full_result is None else full_result, ensure_ascii=False, indent=2) + '\n').encode()
    sha = hashlib.sha256(raw).hexdigest()
    label = re.sub(r'[^A-Za-z0-9_-]', '_', tool)[:80] or 'tool'
    relative = f'tool_reports/{label}_{sha}.json'
    path = run / relative
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        path.write_bytes(raw)
    if large:
        from src.agent.runtime_roles.trial_feedback import bounded_json_view

        document = result if full_result is None else full_result
        for key, value in list(reply.items()):
            if key not in {'closeout', 'error_details', 'edit_route', 'mesh_feedback', 'save_facts'} and key in document and _reply_bytes(value) > 3000:
                pointer = '/' + key.replace('~', '~0').replace('/', '~1')
                reply[key] = bounded_json_view(document, pointer=pointer,
                    reference_for=lambda at, item: report_reference(relative, sha, at, item))
    reply.update(details_file=relative, details_sha256=sha,
        details_read='read_candidate_items(candidate="", collection="report", report_file=details_file); offset/limit page by characters.')
    if _reply_bytes(reply) > 24000:
        from src.agent.runtime_roles.trial_feedback import bounded_json_view
        document = result if full_result is None else full_result
        bounded = {key: reply[key] for key in ('details_file', 'details_sha256', 'details_read')}
        if 'closeout' in reply:
            # Closeout is already a bounded domain projection. Keep its current
            # blockers/unknowns/actions visible even when inventories are huge.
            bounded['closeout'] = reply['closeout']
        # Domain diagnostics and save facts are already bounded projections. A
        # large inventory must not hide the location/host needed for a repair or
        # the scope of a just-saved change behind another report-reading call.
        for key in ('error_details', 'revision_inspection', 'edit_route', 'save_facts', 'mesh_feedback'):
            if key in reply and _reply_bytes({**bounded, key: reply[key]}) <= 18000:
                bounded[key] = reply[key]
        bounded['report_view'] = bounded_json_view(document,
            reference_for=lambda at, item: report_reference(relative, sha, at, item))
        if _reply_bytes(bounded) > 22000:
            bounded['report_view'] = {'reference': report_reference(relative, sha, '', document)}
        # Verdicts, repair locations and saved identities remain immediately useful;
        # every other field is available in the bound report, including its keys.
        for key in ('status', 'source_geometry_ready', 'candidate', 'saved_candidate', 'save_effects',
                    'source_model_sha256', 'source_file_sha256', 'source_validation',
                    'error_details', 'edit_route', 'save_facts', 'mesh_feedback', 'inference_batch',
                    'result_candidate', 'failure_summary', 'height_conflicts',
                    'reading_id', 'image', 'facade', 'artifact_sha256',
                    'matched_openings', 'all_readings_consistent', 'comparison_summary',
                    'saved_reviews', 'process_review', 'space_relation_revalidation', 'opening_review_revalidation',
                    'error', 'error_stage', 'error_type', 'tool_name', 'repair_hint', 'remaining_seconds',
                    'plan_input', 'plan_revision', 'regularization', 'parametric', 'draft', 'draft_sha256', 'plan_sha256',
                    'source_plan_selection', 'drawing_differences', 'building_precision', 'counts'):
            if key in reply and _reply_bytes({**bounded, key: reply[key]}) <= 24000:
                bounded[key] = reply[key]
        reply = bounded
    if large and tool in {"build_bim", "build_parametric_bim", "patch_parametric_bim", "revise_bim"}:
        reply = _mesh_patch_receipt(reply, document)
    return reply


def report_reference(report_file: str, sha256: str, pointer: str, value) -> dict:
    """Bind a JSON value to the exact immutable tool reply that owns it."""
    from src.agent.runtime_roles.trial_feedback import _bytes
    raw = _bytes(value)
    result = {'report_file': report_file, 'report_sha256': sha256, 'json_pointer': pointer,
              'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
              'read': {'tool': 'read_candidate_items', 'arguments': {
                  'candidate': '', 'collection': 'report', 'report_file': report_file,
                  'json_pointer': pointer}}}
    if isinstance(value, (list, dict)):
        result['item_count'] = len(value)
    return result


def read_report(run: Path, report_file: str, offset: int, limit: int | None, *, json_pointer: str | None = None) -> dict:
    """Read only an immutable tool reply; cannot reach arbitrary run/private files."""
    path = (run / report_file).resolve()
    folder = (run / 'tool_reports').resolve()
    if path.parent != folder or path.suffix != '.json' or not path.is_file():
        raise ValueError('report_file must be a saved tool_reports/*.json path from a tool reply')
    if offset < 0 or limit is not None and not 1 <= limit <= 12000:
        raise ValueError('report requires offset >= 0 and limit 1..12000; omit limit to use its default')
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if not path.stem.endswith('_' + sha):
        raise ValueError('saved tool report hash mismatch')
    if json_pointer is not None:
        from src.agent.runtime_roles.trial_feedback import bounded_json_view
        result = {'report_file': report_file, 'sha256': sha,
                  **bounded_json_view(json.loads(raw), pointer=json_pointer, offset=offset, limit=limit,
                      reference_for=lambda at, item: report_reference(report_file, sha, at, item))}
        if 'next_offset' in result:
            result['next'] = {'candidate': '', 'collection': 'report', 'report_file': report_file,
                              'json_pointer': json_pointer, 'offset': result['next_offset']}
            if limit is not None:
                result['next']['limit'] = limit
        return result
    if limit is None:
        limit = 8000
    text = raw.decode()
    page = text[offset:offset + limit]
    return dict(report_file=report_file, sha256=sha, text=page, offset=offset,
                next_offset=offset+len(page) if offset+len(page)<len(text) else None,
                total_characters=len(text), page_is_partial=bool(offset or len(page)<len(text)))
