"""Responses prefix stability, exact historical evidence and recovery."""
import copy
import hashlib
import json
import pytest
from src.dsh_runtime import relay, result_history
from src.dsh_runtime.image_history import ImageHistory, native_tool


def _raw(session, **kwargs):
    return {'model': relay.MODEL, 'stream': True, 'reasoning': {'effort': 'high'},
            'tools': [{'type': 'function', 'name': relay.native_name(n)} for n in sorted(session.names)],
            'input': [], **kwargs}


def _session(history=None, **kwargs):
    return relay.Session([{'role': 'user', 'content': 'fixture'}], [], {}, history, **kwargs)


def test_subscribed_session_preserves_one_native_key_never_copies_unreviewed_options():
    state = _session()
    raw = _raw(state, prompt_cache_key='local-session', service_tier='untrusted', metadata={'foo': 1})
    body = state.request(raw)
    assert body['prompt_cache_key'] == 'local-session'
    assert 'metadata' not in body and 'service_tier' not in body
    state.requests = 1
    state.observed(body, {'output': [{'type': 'function_call', 'name': 'inputs', 'call_id': 'a'}]})
    raw.update(prompt_cache_key='unexpected', input=[{'type': 'function_call_output', 'call_id': 'a', 'output': 'ok'}])
    assert state.request(raw)['prompt_cache_key'] == 'local-session'
    second = _session()
    assert second.request(_raw(second, prompt_cache_key='other'))['prompt_cache_key'] == 'other'
    for v in (None, [], ' ', 'key\n', 's' * 65):
        session = _session()
        assert 'prompt_cache_key' not in session.request(_raw(session, prompt_cache_key=v))
    foreign = _session(provider='deepseek', output_tokens=32000)
    assert 'prompt_cache_key' not in foreign.request(_raw(foreign, prompt_cache_key='no'))


def _items():
    items = [{'role': 'user', 'content': 'unchanged'}]
    for i in range(6):
        items.append({'type': 'function_call', 'call_id': str(i), 'name': 'inspect_candidate', 'arguments': '{}'})
        text = str(i) + 'é\r\n入口。' * 5000
        items.append({'type': 'function_call_output', 'call_id': str(i), 'output':
                      [{'type': 'input_text', 'text': text}] if i % 2 else text})
    return items


def test_text_checkpoint_exact_paged_read_and_integrity(tmp_path):
    hist = ImageHistory(tmp_path, compact_results=True)
    original = {'input': _items()}
    canonical = copy.deepcopy(original)
    projected, evidence = hist.project(original)
    assert original == canonical and evidence['result_history']['archived_parts'] > 0
    assert projected['input'][-4:] == original['input'][-4:]
    assert hist.restore_full(projected) == original
    assert ImageHistory(tmp_path, compact_results=True).project(original)[0] == projected
    assert ImageHistory(tmp_path).project(original)[0] == original
    handle = json.loads(projected['input'][2]['output'])['archived_tool_text']
    assert handle['read']['tool'] == result_history.NAME
    key = handle['sha256']
    pages, offset = [], 0
    while offset is not None:
        page = hist.results.read({'sha256': key, 'offset': offset})
        pages.append(page['text'])
        offset = page['next_offset']
    assert len(pages) > 1 and ''.join(pages) == original['input'][2]['output']
    assert hashlib.sha256(''.join(pages).encode()).hexdigest() == key
    with pytest.raises(ValueError, match='Unknown'):
        hist.results.read({'sha256': 'f' * 64})
    with pytest.raises(ValueError, match='Offset'):
        hist.results.read({'sha256': key, 'offset': len(''.join(pages))})
    (tmp_path / 'results' / key).write_bytes(b'damaged')
    with pytest.raises(ValueError, match='digest mismatch'):
        hist.restore_full(projected)


def test_old_errors_keep_classification_and_are_recoverable_while_current_errors_stay_full(tmp_path):
    hist = ImageHistory(tmp_path, compact_results=True)
    original = {'input': _items()}
    for item in original['input']:
        if item.get('type') == 'function_call_output':
            item['output'] = 'Error: constraint at ' + item['call_id'] + ' x' * 34000
    sent, _ = hist.project(original)
    ref = json.loads(sent['input'][2]['output'])['archived_tool_text']
    assert ref['error_receipt'] and ref['start'].startswith('Error: constraint at 0')
    assert sent['input'][-4:] == original['input'][-4:]
    assert hist.restore_full(sent) == original


def test_projected_pending_resume_has_identical_key_tools_and_text(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, 'CONTROL', tmp_path)
    monkeypatch.setattr(relay, 'audit', lambda *a, **k: None)
    hist = ImageHistory(tmp_path, compact_results=True)
    session = _session(hist)
    raw = _raw(session, prompt_cache_key='native-session')
    raw['tools'] = [native_tool() if t['name'] == native_tool()['name'] else t for t in raw['tools']]
    assert 'mcp__sim_bim_context__read_context_result' in {t['name'] for t in raw['tools']}
    full = {**session.request(raw), 'input': _items()}
    sent, _ = hist.project(full)
    state = _session(hist)
    state.pending = {'raw': raw, 'body': sent, 'turn': 6, 'body_sha256': relay.digest(relay.encoded(sent))}
    marker = {'role': 'user', 'content': [{'type': 'input_text', 'text': relay.RESUME_MARKER}]}
    restored = state.request({**raw, 'input': [marker]})
    assert restored == full and hist.project(restored)[0] == sent
    assert state.initial['prompt_cache_key'] == 'native-session'
