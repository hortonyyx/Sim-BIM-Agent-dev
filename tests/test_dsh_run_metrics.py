"""Small offline fixtures for comparable, non-overlapping workbench timings."""
import gzip
import hashlib
import json

from scripts.dev import dsh_run_metrics as metrics


def test_streaming_journal_counts_reused_connections_and_does_not_invent_cache_hits():
    def events():
        for turn, first in [(1, True), (2, False)]:
            yield {'time': turn, 'event': 'request', 'turn': turn, 'prompt_cache_key_present': True}
            yield {'time': turn + .1, 'event': 'upstream_http_headers', 'turn': turn, 'new_connection': first}
            yield {'time': turn + .2, 'event': 'first_event', 'turn': turn}
            yield {'time': turn + .5, 'event': 'response', 'turn': turn, 'usage': {'input_tokens': 200}}
            yield {'time': turn + .6, 'event': 'completed_stream_tail', 'turn': turn, 'outcome': 'eof'}
    rows, summary, _ = metrics.relay(events(), 0, 3)
    assert len(rows) == 2 and summary['successful_request_s'] == 1
    assert summary['connections'] == {'new': 1, 'reused': 1, 'unknown': 0}
    assert summary['stream_tails'] == {'eof': 2}
    assert summary['tokens']['input'] == 400
    assert summary['tokens']['cache_pct'] is None


def test_payload_evidence_counts_both_a_refused_delta_and_its_full_recovery():
    events = [
        {'event': 'request', 'turn': 1, 'time': 0, 'bytes': 1000},
        {'event': 'upstream_payload', 'turn': 1, 'time': 1, 'protocol': 'websocket',
         'bytes': 102, 'incremental': True, 'send_s': 0.1, 'new_connection': False},
        {'event': 'upstream_payload', 'turn': 1, 'time': 2, 'protocol': 'websocket',
         'bytes': 1011, 'incremental': False, 'send_s': 0.2, 'new_connection': False},
        {'event': 'response', 'turn': 1, 'time': 3},
    ]
    rows, summary, _ = metrics.relay(events, 0, 4)
    assert rows[0]['payload_bytes'] == 1113 and not rows[0]['incremental']
    assert summary['transfer'] == {'logical_bytes': 1000, 'recorded_payload_bytes': 1113,
                                   'requests_with_payload': 1, 'incremental_frames': 1,
                                   'protocols': {'websocket': 2}}
    assert metrics.relay([events[0]], 0, 4)[1]['transfer']['recorded_payload_bytes'] is None


def test_rejected_or_incomplete_turn_is_neither_pending_nor_a_zero_hit():
    events = [
        {'time': 0, 'turn': 1, 'event': 'request'},
        {'time': 2, 'turn': 1, 'event': 'response', 'finish_reason': 'completed',
         'usage': {'input_tokens': 100, 'input_tokens_details': {'cached_tokens': 75}}},
        {'time': 3, 'turn': 2, 'event': 'request'},
        {'time': 4, 'turn': 2, 'event': 'response', 'finish_reason': 'incomplete'},
        {'time': 5, 'turn': 2, 'event': 'relay_error'},
        {'time': 6, 'turn': 3, 'event': 'request'},
        {'time': 8, 'turn': 3, 'event': 'provider_error', 'status': 400},
    ]
    rows, summary, spans = metrics.relay(events, 0, 9)
    assert [r['state'] for r in rows] == ['response', 'response_incomplete', 'provider_error']
    assert rows[-1]['http_status'] == 400 and 'in_flight_s' not in rows[-1]
    assert summary['successful'] == 1 and summary['tokens']['cache_pct'] == 75
    assert summary['failed_request_through_next_start_s'] == 6 and spans == [(0, 2)]


def test_drafts_compare_only_viewable_models_and_include_rejections(tmp_path):
    for i in (1, 3):
        directory = tmp_path / ('candidate_%02d' % i)
        directory.mkdir()
        (directory / 'source_model.json').write_text('{}')
        (directory / 'viewer.html').write_text('<html></html>')
        (directory / 'report.json').write_text('{"counts":{"spaces":%d}}' % i)
    entries = [{'time': i * 10, 'data': {'candidate': 'candidate_%02d' % i}} for i in (1, 2, 3)]
    rows = metrics.draft_metrics(tmp_path, entries, 1)
    assert [r['viewable'] for r in rows] == [True, False, True]
    assert [r['since_prior_draft_s'] for r in rows] == [9, 10, 10]
    assert rows[-1]['delta_from_prior_viewable'] == {'spaces': 2}


def _turn(directory, n, items, *, state='response', inputs=100, cached=None):
    request = gzip.compress(json.dumps({'input': items, 'prompt_cache_key': 'request-secret'}).encode())
    for side in ('in', 'out'):
        (directory / f'{n:02}-{side}.json.gz').write_bytes(request)
    return {'turn': n, 'state': state, 'input': inputs, 'cached': cached,
            'projection_matches_request': None}


def test_wire_counts_only_top_level_reply_keys_and_never_discloses_values(tmp_path):
    rows = []
    for n, key in enumerate(('reply-one', 'reply-one', 'reply-two', '', None, ['invalid']), 1):
        rows.append(_turn(tmp_path, n, list(range(n)), cached=0 if n == 2 else 40))
        reply = {'prompt_cache_key': key, 'metadata': {'prompt_cache_key': 'nested-secret'}}
        (tmp_path / f'{n:02}-reply.json').write_text(json.dumps(reply))
    result = metrics.wire_audit(tmp_path, rows)
    assert result['readable'] == {'in': 6, 'out': 6, 'reply': 6}
    assert result['key_present'] == {'in': 6, 'out': 6, 'reply': 3}
    assert result['distinct_nonempty_keys'] == {'in': 1, 'out': 1, 'reply': 2}
    assert result['preserved'] == 6 and result['append_only'] == 5
    assert result['append_coverage'] == {'eligible': 5, 'zero': 1, 'unmeasured': 0,
                                         'previous_input': 500, 'cached': 160}
    output = json.dumps([result, rows])
    for value in ('request-secret', 'reply-one', 'reply-two', 'nested-secret'):
        assert value not in output and hashlib.sha256(value.encode()).hexdigest() not in output


def test_wire_coverage_respects_failures_rewrites_missing_files_and_unreported_usage(tmp_path):
    rows = [_turn(tmp_path, 1, [1]), _turn(tmp_path, 2, [1, 2], state='relay_error'),
            _turn(tmp_path, 3, [1, 2, 3], cached=0), _turn(tmp_path, 4, [4], cached=0),
            _turn(tmp_path, 5, [4, 5], inputs=None), _turn(tmp_path, 6, [4, 5, 6], cached=0),
            _turn(tmp_path, 7, [4, 5, 6, 7], cached=0), _turn(tmp_path, 8, [4, 5, 6, 7, 8], cached=0),
            _turn(tmp_path, 10, [4, 5, 6, 7, 8, 10], cached=0)]
    (tmp_path / '07-out.json.gz').unlink()
    (tmp_path / '01-reply.json').write_bytes(b'{"prompt_cache_key":')
    (tmp_path / '02-assembled-reply.json').write_text('{"prompt_cache_key":"ignored"}')
    (tmp_path / '03-reply.json').write_text('[]')
    result = metrics.wire_audit(tmp_path, rows)
    assert result['key_present']['reply'] == result['distinct_nonempty_keys']['reply'] == 0
    assert result['append_only'] == 5 and result['rewritten'] == 1
    assert result['append_coverage'] == {'eligible': 0, 'zero': 0, 'unmeasured': 2,
                                         'previous_input': None, 'cached': None}



def test_stage_costs_separate_shell_and_first_openings_and_count_mixed_batches_once():
    drafts = [{"viewable": False, "time_s": 2, "counts": {}},
              {"viewable": True, "time_s": 4, "counts": {"spaces": 2, "openings": 0}},
              {"viewable": True, "time_s": 11, "counts": {"spaces": 5, "openings": 10}}]
    def success(start, tools, output):
        return dict(state="response", start=start, tools=tools, output=output,
                    input=10, cached=None, seconds=1, gap_s=2)
    rows = [success(1, ["build_parametric_bim"], 5), {"state": "provider_error"},
            success(5, ["get_bim_reference", "read_worker"], 1),
            success(9, ["patch_parametric_bim"], 12), success(13, ["finish_bim"], 3)]
    result = metrics.stage_costs(rows, drafts)
    assert result["first_viewable_with_openings_s"] == 11
    assert result["first_viewable_counts"]["openings"] == 0
    assert result["after_first_viewable"]["output"] == 16
    assert result["after_observer_read_gap_s"] == 2
    assert sum(g["responses"] for g in result["by_response_batch"].values()) == 4
    rows[2]["output"] = None
    assert metrics.stage_costs(rows, drafts)["after_first_viewable"]["output"] is None
    assert metrics.stage_costs(rows, [])["after_first_viewable"] is None
