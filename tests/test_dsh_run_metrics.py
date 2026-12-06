"""Small offline fixtures for comparable, non-overlapping workbench timings."""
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

