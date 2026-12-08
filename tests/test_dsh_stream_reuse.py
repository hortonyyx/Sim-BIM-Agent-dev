"""Transport completion is bounded and cannot change tool semantics."""
import copy
import json
import threading
import time
import httpx
import pytest
from src.dsh_runtime.transport import PooledTransport, finish_stream
from src.dsh_runtime.relay import provider_events


def test_tail_limits_and_errors_are_nonfatal():
    def stuck():
        gate.wait()
        yield 'data: [DONE]'
    gate = threading.Event()
    start = time.monotonic()
    try:
        assert finish_stream(stuck(), timeout=.02) == 'timeout'
        assert time.monotonic() - start < 1
    finally:
        gate.set()

    def broken():
        yield ''
        raise httpx.ReadTimeout('after commit')
    assert finish_stream(broken()) == 'disconnected'
    assert finish_stream(iter([''] * 20)) == 'limit'
    assert finish_stream(iter(['a' * 17000])) == 'limit'
    assert finish_stream(iter(['data: [DONE]', ''])) == 'eof'


def test_consuming_the_terminal_tail_returns_http11_connection_to_pool():
    # Local transport only. A complete chunked stream has an HTTP terminator
    # after the business event, even when no further SSE data is sent.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Server(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            data = b'data: response.completed\n\ndata: [DONE]\n\n'
            self.wfile.write(b'%x\r\n' % len(data) + data + b'\r\n0\r\n\r\n')

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(('127.0.0.1', 0), Server)
    server = threading.Thread(target=http.serve_forever, daemon=True)
    server.start()
    url = f'http://127.0.0.1:{http.server_port}/probe'
    logs = []
    transport = PooledTransport(url, lambda event, **kw: logs.append((event, kw)))
    try:
        for i in range(2):
            transport.turn = i
            with transport.stream('POST', url, content=b'{}', headers={}, timeout=httpx.Timeout(3)) as response:
                lines = response.iter_lines()
                events = provider_events(lines)
                assert next(events)[1] == 'response.completed'
                assert finish_stream(lines) == 'eof'
        assert [kw['new_connection'] for event, kw in logs if event == 'upstream_http_headers'] == [True, False]
    finally:
        transport.client.close()
        http.shutdown()
        http.server_close()
        server.join(timeout=2)


class _Socket:
    """Record frames exactly as sent. Any unplanned read fails offline."""

    def __init__(self):
        self.sent = []
        self.inbox = []
        self.closed = False

    def send(self, text):
        assert not self.closed
        assert isinstance(text, str)
        self.sent.append(json.loads(text))

    def recv(self, timeout):
        assert not self.closed and 0 < timeout <= 20
        event = self.inbox.pop(0)
        if isinstance(event, BaseException):
            raise event
        return json.dumps(event)

    def close(self):
        self.closed = True


_HEADERS = {'Authorization': 'Bearer fixture-only-token', 'session_id': 'fixture-local-session'}


def _body():
    return {'model': 'gpt-6.1-sol', 'store': False, 'stream': True,
            'input': [{'role': 'developer', 'content': 'Inspect a plan'},
                      {'role': 'user', 'content': 'fixture-' * 1000}],
            'reasoning': {'effort': 'high'},
            'tools': [{'type': 'function', 'name': 'view', 'parameters': {'type': 'object'}}]}


def _reply(index):
    return {'id': f'resp_{index}', 'status': 'completed', 'output': [
        {'type': 'reasoning', 'id': f'rs_{index}', 'encrypted_content': 'opaque-fixture'},
        {'type': 'function_call', 'id': f'fc_{index}', 'name': 'view',
         'arguments': '{}', 'call_id': f'call_{index}', 'namespace': 'runtime'}]}


def _completed(index):
    return {'type': 'response.completed', 'response': _reply(index)}


def _receipt(index):
    return {'type': 'function_call_output', 'call_id': f'call_{index}', 'output': '测量完成'}


@pytest.fixture
def ws():
    from src.dsh_runtime.ws_responses import ResponsesSocket
    sock, log, connects = _Socket(), [], []

    def connect(url, **kwargs):
        connects.append((url, kwargs))
        return sock

    transport = ResponsesSocket(lambda event, **fields: log.append((event, fields)), connect=connect)
    try:
        yield transport, sock, connects, log
    finally:
        transport.close()


def _events(transport, body, turn):
    reply = transport.open(body, _HEADERS, httpx.Timeout(20), turn)
    assert reply is not None and reply.is_success
    return [json.loads(data) for _, data in provider_events(reply.iter_lines())]


def _first_turn(ws, *, accept=True):
    transport, sock, _, _ = ws
    body = _body()
    before = copy.deepcopy(body)
    sock.inbox.extend([{'type': 'response.created', 'response': {'id': 'resp_1'}}, _completed(1)])
    events = _events(transport, body, 1)
    assert [event['type'] for event in events] == ['response.created', 'response.completed']
    assert events[-1] == _completed(1)
    if accept:
        transport.accept(body, events[-1]['response'])
    assert body == before
    assert sock.sent == [{'type': 'response.create', **{k: v for k, v in body.items() if k != 'stream'}}]
    return {**before, 'input': before['input'] + _reply(1)['output'] + [_receipt(1)]}


def test_ws_only_sends_new_receipts_after_exact_accepted_prefix(ws):
    transport, sock, connects, log = ws
    body = _first_turn(ws)
    for turn in (2, 3):
        before = copy.deepcopy(body)
        sock.inbox.append(_completed(turn))
        assert _events(transport, body, turn) == [_completed(turn)]
        transport.accept(body, _reply(turn))
        assert body == before
        sent = sock.sent[-1]
        assert sent['previous_response_id'] == f'resp_{turn - 1}'
        assert sent['input'] == [_receipt(turn - 1)]
        assert 'stream' not in sent and sent['store'] is False
        assert sent['tools'] == body['tools'] and sent['model'] == body['model']
        body = {**body, 'input': body['input'] + _reply(turn)['output'] + [_receipt(turn)]}
    assert len(connects) == 1 and connects[0][0] == 'wss://api.openai.com/v1/responses'
    assert len(sock.sent) == 3 and not sock.inbox
    payloads = [kw for event, kw in log if event == 'upstream_payload']
    assert [p['incremental'] for p in payloads] == [False, True, True]
    assert [p['new_connection'] for p in payloads] == [True, False, False]
    assert [p['bytes'] for p in payloads] == [
        len(json.dumps(frame, ensure_ascii=False, separators=(',', ':')).encode()) for frame in sock.sent]
    assert payloads[1]['bytes'] < payloads[0]['bytes'] // 10
    captured = json.dumps(log)
    for private in ('fixture-only-token', 'fixture-local-session', 'opaque-fixture', 'Inspect a plan'):
        assert private not in captured


@pytest.mark.parametrize('change', ['input', 'reasoning', 'function', 'tools', 'effort', 'unaccepted'])
def test_ws_replays_full_body_when_sending_a_delta_would_change_history(ws, change):
    transport, sock, _, _ = ws
    body = _first_turn(ws, accept=change != 'unaccepted')
    if change == 'input':
        body['input'][1]['content'] = 'archived view reference'
    elif change == 'reasoning':
        body['input'][2]['encrypted_content'] = 'changed'
    elif change == 'function':
        body['input'][3]['arguments'] = '{"floor":2}'
    elif change == 'tools':
        body['tools'][0]['parameters']['required'] = ['floor']
    elif change == 'effort':
        body['reasoning']['effort'] = 'medium'
    sock.inbox.append(_completed(2))
    assert _events(transport, body, 2) == [_completed(2)]
    assert len(sock.sent) == 2 and sock.sent[-1]['input'] == body['input']
    assert 'previous_response_id' not in sock.sent[-1]


def test_ws_failed_handshake_returns_control_before_any_request_is_sent():
    from src.dsh_runtime.ws_responses import ResponsesSocket
    log = []

    def unavailable(*args, **kwargs):
        raise OSError('fixture-only-token')

    transport = ResponsesSocket(lambda event, **fields: log.append((event, fields)), connect=unavailable)
    try:
        assert transport.open(_body(), _HEADERS, httpx.Timeout(20), 1) is None
        assert 'fixture-only-token' not in json.dumps(log)
    finally:
        transport.close()


def test_repeated_ws_write_failure_keeps_later_turns_on_http_without_inline_retry(ws):
    from src.dsh_runtime.relay import digest, encoded
    from src.dsh_runtime.ws_responses import upstream

    socket, first, _, log = ws
    body = _first_turn(ws)
    second, http, attempted = _Socket(), [], []

    def interrupted(text):
        attempted.append(len(text.encode()))
        raise ConnectionResetError('fixture-only-token')

    def fallback(request):
        http.append(json.loads(request.content))
        return httpx.Response(200, content=b'data: {"type":"response.completed"}\n\n')

    def exchange(turn, *, recovering=False):
        transport.turn = turn
        with upstream(transport, socket, body=body, headers=_HEADERS, timeout=httpx.Timeout(20),
                      recovering=recovering, body_sha256=digest(encoded(body))) as response:
            list(provider_events(response.iter_lines()))

    first.send = second.send = interrupted
    socket.connect = lambda *a, **kw: second
    with httpx.Client(transport=httpx.MockTransport(fallback)) as client:
        transport = PooledTransport('https://api.openai.com/v1/responses', socket.audit, client=client)
        with pytest.raises(httpx.WriteError):
            exchange(2)
        assert first.closed and not socket.disabled and not http
        assert socket.interrupted_delta is None
        exchange(3, recovering=True)
        with pytest.raises(httpx.WriteError):
            exchange(4)
        assert second.closed and socket.disabled and http == [body]
        assert socket.parent is None and not transport.safe_to_repeat
        socket.connect = lambda *a, **kw: pytest.fail('unexpected reconnect')
        exchange(5, recovering=True)
        exchange(6)
        assert http == [body] * 3
        assert [f for e, f in log if e == 'websocket_unavailable'] == [
            {'turn': 4, 'reason': 'repeated_write_failure'}]
        failures = [f for e, f in log if e == 'websocket_write_failed']
        assert len(failures) == len(attempted) == 2 and attempted[0] < attempted[1]
        for failure, turn, size in zip(failures, (2, 4), attempted):
            assert failure['send_s'] >= 0
            assert failure == dict(turn=turn, attempt=1, incremental=turn == 2,
                                   new_connection=turn == 4, attempted_frame_bytes=size,
                                   send_s=failure['send_s'])
        assert [f['turn'] for e, f in log if e == 'upstream_payload'] == [1, 3, 5, 6]
        for secret in ('fixture-only-token', 'fixture-local-session', 'opaque-fixture', '测量完成'):
            assert secret not in json.dumps(log, ensure_ascii=False)


def test_successful_ws_send_breaks_the_write_failure_streak(ws):
    socket, first, _, _ = ws
    second = _Socket()

    def interrupted(text):
        raise BrokenPipeError()

    first.send = interrupted
    with pytest.raises(httpx.WriteError):
        _events(socket, _body(), 1)
    socket.connect = lambda *a, **kw: second
    second.inbox.append(_completed(2))
    assert _events(socket, _body(), 2) == [_completed(2)]
    second.send = interrupted
    with pytest.raises(httpx.WriteError):
        _events(socket, _body(), 3)
    assert not socket.disabled


def test_ws_missing_parent_replays_once_before_exposing_any_events(ws):
    transport, sock, _, _ = ws
    body = _first_turn(ws)
    missing = {'type': 'error', 'status': 400, 'error': {'code': 'previous_response_not_found'}}
    sock.inbox.extend([missing, _completed(2)])
    assert _events(transport, body, 2) == [_completed(2)]
    assert len(sock.sent) == 3
    assert sock.sent[1]['previous_response_id'] == 'resp_1'
    assert 'previous_response_id' not in sock.sent[2]
    assert sock.sent[2]['input'] == body['input']
    transport.accept(body, _reply(2))
    following = {**body, 'input': body['input'] + _reply(2)['output'] + [_receipt(2)]}
    sock.inbox.append(_completed(3))
    assert _events(transport, following, 3) == [_completed(3)]
    assert sock.sent[-1]['previous_response_id'] == 'resp_2'
    assert sock.sent[-1]['input'] == [_receipt(2)]


@pytest.mark.parametrize('partial', [False, True])
def test_ws_disconnect_after_send_never_submits_again(ws, partial):
    transport, sock, _, log = ws
    body = _first_turn(ws)
    if partial:
        sock.inbox.append({'type': 'response.output_item.added', 'output_index': 0,
                           'item': _reply(2)['output'][-1]})
    sock.inbox.append(ConnectionResetError('fixture-only-token'))
    with pytest.raises(httpx.TransportError):
        _events(transport, body, 2)
    assert len(sock.sent) == 2
    assert 'fixture-only-token' not in json.dumps(log)


@pytest.mark.parametrize('code,count', [('previous_response_not_found', 2), ('invalid_api_key', 1)])
def test_ws_rejection_is_bounded_and_only_missing_parent_can_replay(ws, code, count):
    transport, sock, _, _ = ws
    body = _first_turn(ws)
    error = {'type': 'error', 'status': 400, 'error': {'code': code}}
    sock.inbox.extend([error] * count)
    response = transport.open(body, _HEADERS, httpx.Timeout(20), 2)
    assert response is not None
    if response.is_success:
        events = [json.loads(data) for _, data in provider_events(response.iter_lines())]
        assert len(events) == 1 and events[0]['type'] == 'error'
    else:
        assert response.status_code == 400
    assert len(sock.sent) == 1 + count
    assert not sock.inbox


def test_ws_parent_error_after_output_is_never_replayed(ws):
    transport, sock, _, _ = ws
    body = _first_turn(ws)
    emitted = {'type': 'response.output_item.added', 'output_index': 0, 'item': _reply(2)['output'][-1]}
    error = {'type': 'error', 'status': 400, 'error': {'code': 'previous_response_not_found'}}
    sock.inbox.extend([emitted, error])
    assert _events(transport, body, 2) == [emitted, error]
    assert len(sock.sent) == 2


@pytest.mark.parametrize('missing_parent', [False, True])
def test_ws_rejected_delta_and_disconnected_full_replacement_leave_no_hint(ws, missing_parent):
    from src.dsh_runtime.relay import digest, encoded

    socket, sock, _, _ = ws
    body = _first_turn(ws)
    code = 'previous_response_not_found' if missing_parent else 'invalid_api_key'
    sock.inbox.append({'type': 'error', 'status': 400, 'error': {'code': code}})
    if missing_parent:
        sock.inbox.append(ConnectionResetError())
        with pytest.raises(httpx.RemoteProtocolError):
            socket.open(body, _HEADERS, httpx.Timeout(20), 2, body_sha256=digest(encoded(body)))
        assert len(sock.sent) == 3 and 'previous_response_id' not in sock.sent[-1]
    else:
        response = socket.open(body, _HEADERS, httpx.Timeout(20), 2, body_sha256=digest(encoded(body)))
        assert response.status_code == 400 and len(sock.sent) == 2
    assert socket.interrupted_delta is None


def test_ws_delta_uses_relay_assembled_parallel_calls_and_preserves_output_order(ws):
    from src.dsh_runtime.relay import assembled, collect_item

    transport, sock, _, _ = ws
    body = _body()
    first, second = _reply(1)['output'][1], _reply(2)['output'][1]
    # This terminal omits calls. The relay reconstructs them from earlier done events.
    done = [{'type': 'response.output_item.done', 'output_index': i, 'item': call}
            for i, call in enumerate((first, second))]
    completed = {'type': 'response.completed', 'response': {'id': 'resp_a', 'status': 'completed', 'output': []}}
    sock.inbox.extend([*done, completed])
    events = _events(transport, body, 1)
    collected = {}
    for event in events[:-1]:
        collect_item(collected, event)
    accepted = assembled(events[-1]['response'], collected)
    assert accepted['output'] == [first, second]
    transport.accept(body, accepted)
    receipts = [_receipt(2), _receipt(1)]
    follow = {**body, 'input': body['input'] + accepted['output'] + receipts}
    sock.inbox.append(_completed(3))
    assert _events(transport, follow, 2) == [_completed(3)]
    assert sock.sent[-1]['previous_response_id'] == 'resp_a'
    assert sock.sent[-1]['input'] == receipts


@pytest.mark.parametrize('change', ['Authorization', 'session_id', 'aged'])
def test_ws_new_connection_cannot_reuse_old_parent(ws, change):
    transport, previous, _, _ = ws
    body = _first_turn(ws)
    replacement = _Socket()
    headers = {**_HEADERS, 'Cookie': 'never-forward'}
    if change == 'aged':
        transport.created -= 3600
    else:
        headers[change] = 'rotated-fixture'

    def reconnect(url, **kwargs):
        assert previous.closed
        assert kwargs['additional_headers'] == {key: headers[key] for key in _HEADERS}
        return replacement

    transport.connect = reconnect
    replacement.inbox.append(_completed(2))
    reply = transport.open(body, headers, httpx.Timeout(20), 2)
    assert [json.loads(data) for _, data in provider_events(reply.iter_lines())] == [_completed(2)]
    assert len(replacement.sent) == 1 and 'previous_response_id' not in replacement.sent[0]
    assert replacement.sent[0]['input'] == body['input']


@pytest.mark.parametrize('failure', ['handshake', 'expired', 'force', 'send', 'recv', 'malformed'])
def test_ws_upstream_falls_back_only_for_definitive_pre_output_rejections(ws, failure):
    from src.dsh_runtime.ws_responses import upstream

    socket, sock, _, log = ws
    body = _first_turn(ws)
    sent_http = []

    def http_handler(request):
        sent_http.append(json.loads(request.content))
        return httpx.Response(200, content=b'data: {"type":"response.completed"}\n\n')

    def disconnected(*args, **kwargs):
        raise OSError('fixture-only-token')

    if failure == 'handshake':
        socket.close()
        socket.connect = disconnected
    if failure == 'expired':
        sock.inbox.append({'type': 'error', 'error': {'code': 'websocket_connection_limit_reached'}})
    if failure == 'send':
        sock.send = disconnected
    if failure == 'recv':
        sock.inbox.append(ConnectionResetError())
    if failure == 'malformed':
        sock.inbox.append({'missing_type': True})
    with httpx.Client(transport=httpx.MockTransport(http_handler)) as client:
        transport = PooledTransport('https://api.openai.com/v1/responses',
                                    lambda event, **fields: log.append((event, fields)), client=client)
        transport.turn = 2
        transport.safe_to_repeat = True
        transport.last_failure = {'category': 'stale'}

        def start():
            with upstream(transport, socket, body=body, headers=_HEADERS, timeout=httpx.Timeout(20),
                          force_http=failure == 'force') as response:
                assert response.is_success
                list(provider_events(response.iter_lines()))

        if failure in ('handshake', 'expired', 'force'):
            start()
            assert sent_http == [body]
            assert 'previous_response_id' not in sent_http[0] and sock.closed
        else:
            with pytest.raises(httpx.TransportError):
                start()
            assert not sent_http and sock.closed
        assert transport.safe_to_repeat is False and transport.last_failure is None
        assert 'fixture-only-token' not in json.dumps(log)


@pytest.mark.parametrize('before_first', [True, False])
@pytest.mark.parametrize('mode', ['same', 'auth', 'session', 'input', 'turn', 'restart',
                                  'malformed', 'timeout', 'handshake', 'second_disconnect', 'no_digest'])
def test_only_verified_same_session_delta_disconnect_can_seed_one_fresh_socket(ws, mode, before_first):
    from src.dsh_runtime.relay import encoded, digest
    from src.dsh_runtime.ws_responses import upstream

    socket, old, _, log = ws
    body = _first_turn(ws)
    fresh, http = _Socket(), []
    headers = dict(_HEADERS)

    def connect(*args, **kwargs):
        assert old.closed
        if mode == 'handshake':
            raise OSError('offline')
        return fresh

    def fallback(request):
        http.append(json.loads(request.content))
        return httpx.Response(200, content=b'data: {"type":"response.completed"}\n\n')

    def exchange(turn, *, recovering=False):
        transport.turn = turn
        sha = None if mode == 'no_digest' else digest(encoded(body))
        with upstream(transport, socket, body=body, headers=headers, timeout=httpx.Timeout(20),
                      recovering=recovering, body_sha256=sha) as response:
            return [json.loads(data) for _, data in provider_events(response.iter_lines())]

    with httpx.Client(transport=httpx.MockTransport(fallback)) as client:
        transport = PooledTransport('https://api.openai.com/v1/responses', socket.audit, client=client)
        if not before_first:
            old.inbox.append({'type': 'response.created'})
        failures = {'malformed': {'missing_type': 1}, 'timeout': TimeoutError()}
        old.inbox.append(failures.get(mode, ConnectionResetError()))
        with pytest.raises(httpx.RemoteProtocolError):
            exchange(2)
        assert old.closed and len(old.sent) == 2 and not http
        assert socket.parent is None and not transport.safe_to_repeat
        socket.connect = connect
        if mode == 'auth':
            headers['Authorization'] = 'Bearer other'
        elif mode == 'session':
            headers['session_id'] = 'other'
        elif mode == 'input':
            body['input'][-1]['output'] = 'changed'
        elif mode == 'restart':
            socket.close()
        if mode == 'second_disconnect':
            if not before_first:
                fresh.inbox.append({'type': 'response.created'})
            fresh.inbox.append(ConnectionResetError())
            with pytest.raises(httpx.RemoteProtocolError):
                exchange(3, recovering=True)
            assert fresh.closed and len(fresh.sent) == 1 and not http
            assert 'previous_response_id' not in fresh.sent[0]
            exchange(4, recovering=True)
            assert http == [body] and socket.parent is None
        elif mode != 'same':
            exchange(4 if mode == 'turn' else 3, recovering=True)
            assert not fresh.sent and http == [body] and socket.parent is None
        else:
            fresh.inbox.append(_completed(3))
            assert exchange(3, recovering=True) == [_completed(3)]
            assert fresh.sent == [{'type': 'response.create', **{k: v for k, v in body.items() if k != 'stream'}}]
            assert socket.parent is None
            socket.accept(body, _reply(3))
            body['input'] += _reply(3)['output'] + [_receipt(3)]
            fresh.inbox.append(_completed(4))
            assert exchange(4) == [_completed(4)]
            assert not http and fresh.sent[-1]['previous_response_id'] == 'resp_3'
            assert fresh.sent[-1]['input'] == [_receipt(3)]
        assert socket.interrupted_delta is None
        assert 'fixture-only-token' not in json.dumps(log)


@pytest.mark.parametrize('before_first', [True, False])
def test_relay_recovers_delta_once_through_native_checkpoint_then_appends(tmp_path, monkeypatch, before_first):
    from src.dsh_runtime import lifecycle, relay
    from websockets.exceptions import ConnectionClosedError

    class Credential:
        async def get_access_token(self):
            return 'fixture-only-token'

    monkeypatch.setattr(relay, 'IO_TIMEOUT', 15)
    shared, control = tmp_path / 'shared', tmp_path / 'control'
    session = tmp_path / 'private/dsh/session'
    run = tmp_path / 'private/dsh/work/bim'
    run.mkdir(parents=True)
    shared.mkdir()
    (run / 'inputs.json').write_text('{}')
    (tmp_path / 'private/start.json').write_text(json.dumps({'epoch': time.time()}))
    for name, value in {'initial-messages': [{'role': 'user', 'content': 'fixture'}],
                        'tools': [], 'limits': {'model_calls': 5, 'tool_calls': 5, 'wall_seconds': None}}.items():
        (shared / (name + '.json')).write_text(json.dumps(value))
    server = relay.create_server(tmp_path, control, 'gpt-6.1-sol', Credential(), incremental=True)
    server.auth = 'Bearer local-fixture'
    old, fresh = _Socket(), _Socket()
    old.inbox.append(_completed(1))
    if not before_first:
        old.inbox.append({'type': 'response.created'})
    old.inbox.append(ConnectionClosedError(None, None))
    # Stop the fixture explicitly after observing the next incremental request.
    fresh.inbox.extend([_completed(3), {'type': 'error', 'status': 403, 'error': {'code': 'fixture_end'}}])
    sockets = iter([old, fresh])
    server.responses_socket.connect = lambda *args, **kwargs: next(sockets)
    server.transport.client.close()
    server.transport.client = httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail('unexpected HTTP')))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def host(case, directory, config, url, nonce, attempt, mode):
        assert attempt in (1, 2) and bool(mode) == (attempt == 2)
        with httpx.Client(trust_env=False) as client:
            def post(items):
                raw = {'model': relay.MODEL, 'stream': True, 'reasoning': {'effort': 'high'},
                       'input': items, 'tools': []}
                return client.post(url, headers={'Authorization': server.auth}, json=raw)

            if attempt == 1:
                assert 'response.completed' in post([]).text
                interrupted = post([_receipt(1)])
                if before_first:
                    assert interrupted.status_code == 502
                else:
                    assert 'response.created' in interrupted.text
            else:
                marker = {'role': 'user', 'content': [{'type': 'input_text', 'text': relay.RESUME_MARKER}]}
                assert 'response.completed' in post([_receipt(1), marker]).text
                assert post([_receipt(3)]).status_code == 403
        out = lifecycle.attempt_directory(directory, attempt)
        out.mkdir(parents=True, exist_ok=True)
        (out / 'events.jsonl').write_text('{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error"}}\n')
        return 1

    try:
        url = f'http://127.0.0.1:{server.server_port}/dsh/v1/responses'
        result = lifecycle.drive(tmp_path, session, {}, server, url, '', 1, False, host, wait=lambda _: None)
    finally:
        server.shutdown()
        server.server_close()
        server.responses_socket.close()
        server.transport.client.close()
    assert result['model_requests'] == 4 and result['automatic_recoveries'] == 1
    assert result['tool_calls_reserved'] == 2 and result['failure']['code'] == 'fixture_end'
    assert len(old.sent) == len(fresh.sent) == 2 and old.closed
    assert old.sent[1]['previous_response_id'] == 'resp_1'
    assert 'previous_response_id' not in fresh.sent[0]
    assert fresh.sent[0]['input'] == old.sent[0]['input'] + _reply(1)['output'] + [_receipt(1)]
    assert fresh.sent[1]['previous_response_id'] == 'resp_3' and fresh.sent[1]['input'] == [_receipt(3)]
    audit = [json.loads(line) for line in (control / 'relay.jsonl').read_bytes().splitlines()]
    requests = [row for row in audit if row['event'] == 'request']
    assert requests[1]['body_sha256'] == requests[2]['body_sha256']
    assert [row['turn'] for row in audit if row['event'] == 'websocket_recovery_reconnect'] == [3]
