"""Offline checks for transport attribution, bounded metadata and safe evidence."""
import hashlib
import json

import httpx
import pytest

from src.dsh_runtime.transport import PooledTransport, classify_failure, public_error


@pytest.mark.parametrize("phase", ["connect_tcp", "start_tls"])
def test_http_connection_timing_is_isolated_per_attempt(phase):
    records = []

    def handle(request):
        if not records:
            trace = request.extensions["trace"]
            trace(f"connection.{phase}.started", {})
            trace(f"connection.{phase}.failed", {})
            raise httpx.ConnectTimeout("timed out")
        return httpx.Response(200, content=b"ok")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        transport = PooledTransport("https://api.openai.com/v1/responses",
            lambda event, **kw: records.append(kw), client=client, wait=lambda delay: None)
        with transport.stream("POST", transport.endpoint, content=b"{}", headers={}, timeout=1) as response:
            assert response.read() == b"ok"
    assert len(records) == 2 and records[0]["proven_pre_write"] and records[0]["retry"]
    assert records[0]["diagnostic"]["first_failed_phase"] == phase
    assert records[0]["diagnostic"]["phase_seconds"][phase] >= 0
    assert records[1]["phase_seconds"] == {}


@pytest.mark.parametrize('fail_upload', [False, True])
def test_http_times_upload_and_headers_without_replaying_or_logging_payloads(fail_upload):
    records, calls = [], []

    def handle(request):
        calls.append(request)
        trace = request.extensions['trace']
        info = {'return_value': 'sensitive-fixture'}
        trace('http11.send_request_body.started', info)
        trace('http11.send_request_body.failed' if fail_upload else 'http11.send_request_body.complete', info)
        trace('http11.receive_response_headers.started', info)
        if fail_upload:
            trace('http11.receive_response_headers.failed', info)
            raise httpx.RemoteProtocolError('Server disconnected without sending a response')
        trace('http11.receive_response_headers.complete', info)
        return httpx.Response(200, content=b'ok')

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        transport = PooledTransport('https://api.openai.com/v1/responses',
            lambda event, **kw: records.append({'event': event, **kw}), client=client)
        request = transport.stream('POST', transport.endpoint, content=b'sensitive-fixture', headers={}, timeout=1)
        if fail_upload:
            with pytest.raises(httpx.RemoteProtocolError), request:
                pytest.fail('unexpected response')
            assert not transport.safe_to_repeat
            assert records[0]['maybe_submitted'] and not records[0]['retry']
            evidence = transport.last_failure
            assert evidence['phase'] == 'request_or_headers'
            assert evidence['first_failed_phase'] == 'send_request_body'
        else:
            with request as response:
                assert response.read() == b'ok'
            evidence = records[0]
            assert evidence['event'] == 'upstream_http_headers'
        assert len(calls) == 1
        assert set(evidence['phase_seconds']) == {'send_request_body', 'receive_response_headers'}
        assert all(duration >= 0 for duration in evidence['phase_seconds'].values())
        assert 'sensitive-fixture' not in json.dumps(records)


@pytest.mark.parametrize('new_connection', [False, True])
def test_partial_upstream_stream_keeps_diagnosis_without_replaying_or_leaking(new_connection):
    records = []
    requests = []
    secret = 'authorization-private-fixture-token'
    private_body = 'private-response-body-fixture'

    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"type":"response.created"}\n\n'
            raise httpx.RemoteProtocolError(
                'peer closed connection without sending complete message body '
                f'(incomplete chunked read) Authorization: Bearer {secret} {private_body}')

    class Upstream(httpx.BaseTransport):
        def handle_request(self, request):
            requests.append(request)
            trace = request.extensions['trace']
            if new_connection:
                trace('connection.connect_tcp.started', {})
            trace('http11.send_request_headers.started', {})
            trace('http11.send_request_body.started', {})
            trace('http11.send_request_body.complete', {})
            trace('http11.receive_response_headers.started', {})
            trace('http11.receive_response_headers.complete', {})
            return httpx.Response(200, headers={
                'x-request-id': 'req_test-123', 'request-id': 'public:correlation.1',
                'set-cookie': secret, 'authorization': secret, 'x-private': private_body,
            }, stream=Interrupted())

    with httpx.Client(transport=Upstream()) as client:
        transport = PooledTransport('https://api.openai.com/v1/responses',
            lambda event, **fields: records.append({'event': event, **fields}), client=client)
        with pytest.raises(httpx.RemoteProtocolError):
            with transport.stream('POST', transport.endpoint, content=b'{}',
                                  headers={'Authorization': f'Bearer {secret}'}, timeout=1) as response:
                response.read()

    assert len(requests) == 1
    assert transport.safe_to_repeat is False
    failure = transport.last_failure
    assert failure['category'] == 'upstream_transport'
    assert failure['origin'] == 'unresolved'
    assert failure['phase'] == 'response_body'
    assert failure['phase_seconds'] == records[0]['phase_seconds']
    assert set(failure['phase_seconds']) == {'send_request_body', 'receive_response_headers'}
    assert failure['first_failed_phase'] is None  # No transport trace event for the synthetic body failure.
    assert failure['new_connection'] is new_connection
    assert failure['request_ids'] == {'x-request-id': 'req_test-123', 'request-id': 'public:correlation.1'}
    assert failure['causes'][0]['message_code'] == 'peer_closed_incomplete_body'
    assert records[-1]['retry'] is False
    assert records[0]['request_ids'] == failure['request_ids']
    captured = json.dumps(records)
    assert secret not in captured and private_body not in captured
    assert 'set-cookie' not in captured and 'x-private' not in captured


def test_unknown_exception_content_and_invalid_ids_are_not_retained():
    secret = 'secret-token-fixture'
    exc = httpx.RemoteProtocolError(f'unknown protocol bytes Authorization: Bearer {secret}')
    chain = public_error(exc)
    assert chain[0]['message_code'] == 'unclassified'
    assert chain[0]['message_sha256'] == hashlib.sha256(str(exc).encode()).hexdigest()
    assert secret not in json.dumps(chain)

    records = []
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            200, content=b'finished', headers={'x-request-id': f'Bearer {secret}',
                                             'request-id': 'x' * 129}))) as client:
        transport = PooledTransport('https://api.openai.com/v1/responses',
            lambda event, **fields: records.append(fields), client=client)
        transport.last_failure = {'category': 'previous_failure'}
        with transport.stream('POST', transport.endpoint, content=b'{}', headers={}, timeout=1) as response:
            assert response.read() == b'finished'
        assert transport.last_failure is None
    assert records[0]['request_ids'] == {}
    assert secret not in json.dumps(records)


@pytest.mark.parametrize('exc,category', [
    (httpx.RemoteProtocolError('peer closed'), 'upstream_transport'),
    (httpx.LocalProtocolError('invalid request'), 'local_transport'),
    (httpx.PoolTimeout('pool unavailable'), 'local_transport'),
    (ValueError('invalid application state'), 'unclassified'),
])
def test_internal_errors_are_not_attributed_to_external_disconnect(exc, category):
    assert classify_failure(exc)['category'] == category


@pytest.mark.parametrize('raw,expected', [
    (b'', 'unspecified_rejection'),
    (b'400 Bad Request', 'unspecified_rejection'),
    (b'{"error":{"type":"invalid_request_error","code":"unknown"}}', 'unspecified_rejection'),
    (b'{"error":{"type":"unsupported","message":"Bad Request"}}', 'unspecified_rejection'),
    (b'{"error":{"code":"server_is_overloaded"}}', 'transient_rejection'),
    (b'{"error":{"message":"Request timed out"}}', 'transient_rejection'),
    (b'{"error":{"code":"previous_response_not_found"}}', 'specific_error'),
    (b'{"error":{"code":"context_length_exceeded"}}', 'specific_error'),
    (b'{"error":{"type":"invalid_request_error","param":"input[0]"}}', 'explicit_parameter'),
    (b'{"error":{"message":"invalid image sent private-fixture"}}', 'specific_message'),
    (b'{"error":{"type":"invalid_request_error","message":"content policy private-fixture"}}', 'policy_or_access'),
    (b'{"error":"unsupported parameter private-fixture"}', 'specific_message'),
    (b'{"detail":[{"msg":"private-fixture"}]}', 'structured_error'),
    (b'{"errors":[{"secret":"private-fixture"}]}', 'unrecognized_body'),
    (b'{"error":{},"output":[]}', 'possible_output'),
])
def test_rejected_request_is_narrow_and_does_not_echo_the_error(tmp_path, raw, expected):
    from src.dsh_runtime import relay
    from src.dsh_runtime.rejection import rejected_request
    journal = tmp_path / 'relay.jsonl'
    journal.write_text('{"event":"request"}\n')
    evidence = rejected_request(raw, journal, 'body-hash')
    assert evidence['rejection'] == expected and evidence['response_bytes'] == len(raw)
    failure = relay.provider_failure(400, {}, {'Retry-After': '9'}, rejection=evidence)
    assert 'private-fixture' not in json.dumps(failure)
    assert failure['retryable'] == (expected in ('unspecified_rejection', 'transient_rejection'))
    if failure['retryable']:
        assert failure['retry_after_seconds'] == 9
    assert relay.provider_failure(400, {})['retryable'] is False
    assert relay.provider_failure(200, {}, rejection=evidence)['retryable'] is False


@pytest.mark.parametrize('provider,change_work,websocket,expected', [
    ('chatgpt-subscription', False, False, 'already_attempted'),
    ('chatgpt-subscription', False, True, 'already_attempted'),
    ('chatgpt-subscription', True, False, 'recovery_state_unverified'),
    ('deepseek', False, False, 'no_retry'),
])
def test_only_an_intact_subscription_checkpoint_can_retry_a_rejected_body_once(
        tmp_path, provider, change_work, websocket, expected):
    import threading
    import time
    from src.dsh_runtime import lifecycle, relay

    class Credential:
        async def get_access_token(self):
            return 'offline-token'

    shared = tmp_path / 'shared'
    shared.mkdir()
    session = tmp_path / 'private/dsh/session'
    run = tmp_path / 'private/dsh/work/bim'
    run.mkdir(parents=True)
    epoch = time.time()
    (run / 'inputs.json').write_text(json.dumps({'started_epoch': epoch}))
    (tmp_path / 'private/start.json').write_text(json.dumps({'epoch': epoch}))
    for name, value in {'initial-messages': [{'role': 'user', 'content': 'fixture'}],
                        'tools': [], 'limits': {'model_calls': 10, 'tool_calls': 10, 'wall_seconds': None}}.items():
        (shared / (name + '.json')).write_text(json.dumps(value))
    requests, protocols = [], []

    def reject(request):
        protocols.append('http')
        requests.append(json.loads(request.content))
        return httpx.Response(400, json={'error': {'type': 'invalid_request_error', 'message': 'Bad Request'}})

    control = tmp_path / 'control'
    server = relay.create_server(tmp_path, control, 'gpt-6.1-sol', Credential(), provider=provider,
                                 output_tokens=1024)
    server.auth = 'Bearer local-fixture'
    if websocket:
        from src.dsh_runtime.ws_responses import ResponsesSocket

        class Socket:
            closed = False

            def send(self, payload):
                frame = json.loads(payload)
                assert frame.pop('type') == 'response.create'
                protocols.append('websocket')
                requests.append({**frame, 'stream': True})

            def recv(self, timeout):
                return json.dumps({'type': 'error', 'status': 400, 'error': {'code': 'unknown'}})

            def close(self):
                self.closed = True

        sock = Socket()
        server.responses_socket = ResponsesSocket(relay.audit, connect=lambda *args, **kwargs: sock)
    server.transport.client.close()
    server.transport.client = httpx.Client(transport=httpx.MockTransport(reject))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def host(case, directory, config, url, nonce, attempt, mode):
        assert attempt <= 2
        raw = {'model': relay.MODEL, 'stream': True, 'reasoning': {'effort': 'high'},
               'input': [], 'tools': []}
        if mode:
            raw['input'].append({'role': 'user', 'content': [{'type': 'input_text', 'text': relay.RESUME_MARKER}]})
        with httpx.Client(trust_env=False) as client:
            response = client.post(url, headers={'Authorization': server.auth}, json=raw)
        assert response.status_code == 400
        if change_work:
            (run / 'inputs.json').write_text('{"changed":true}')
        out = lifecycle.attempt_directory(directory, attempt)
        out.mkdir(parents=True, exist_ok=True)
        (out / 'events.jsonl').write_text(
            '{"type":"status","phase":"turn_end","turn":1,"reason":{"kind":"error"}}\n')
        return 1

    try:
        url = f'http://127.0.0.1:{server.server_port}/dsh/v1/responses'
        result = lifecycle.drive(tmp_path, session, {}, server, url, '', 1, False, host,
                                 wait=lambda delay: None)
    finally:
        server.shutdown()
        server.server_close()
        server.transport.client.close()

    assert not result['delivered'] and result['tool_calls_reserved'] == 0
    assert len(requests) == result['model_requests'] == (2 if expected == 'already_attempted' else 1)
    assert result['automatic_recoveries'] == len(requests) - 1
    if expected == 'already_attempted':
        assert requests[0] == requests[1]
        if websocket:
            assert protocols == ['websocket', 'http'] and sock.closed
        assert result['failure']['diagnostic']['recovery'] == expected
        assert not result['pending'] and not (control / 'pending.json').exists()
    elif change_work:
        assert result['failure']['code'] == expected
    else:
        assert 'diagnostic' not in result['failure'] and not result['pending']
