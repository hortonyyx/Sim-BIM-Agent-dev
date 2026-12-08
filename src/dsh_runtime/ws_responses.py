"""One authenticated, serial Responses chain. The caller keeps full replay history."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import time

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as ws_connect

from src.agent_runtime.responses import ENDPOINT

_CLOSED = (OSError, WebSocketException, EOFError)
_TERMINAL = {'response.completed', 'response.incomplete', 'response.failed', 'error'}


def _text(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _hash(obj):
    return sha256(_text(obj).encode()).digest()


def _settings(body):
    return {k: v for k, v in body.items() if k != 'input'}


def _auth(headers):
    return {k: headers[k] for k in ('Authorization', 'session_id')}


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise httpx.ReadTimeout('Responses turn deadline expired')
    return left


class _Events:
    """Present the existing SSE parser with one complete sequence of events."""

    is_success = True
    status_code = 200
    headers = {}

    def __init__(self, owner, first, deadline, *, incremental=False):
        self.owner, self.first, self.deadline = owner, first, deadline
        self.incremental = incremental
        self.interrupted_delta = False

    def iter_lines(self):
        item = self.first
        while True:
            kind = item['type']
            if kind == 'response.completed':
                self.owner.completed = (item.get('response') or {}).get('id')
            yield 'event: ' + kind
            yield 'data: ' + _text(item)
            yield ''
            if kind in _TERMINAL:
                return
            try:
                item = self.owner.receive(self.deadline)
            except httpx.RemoteProtocolError as exc:
                # Only an actual disconnect while reading a live delta. A bad
                # frame, a provider rejection or a caller error is ineligible.
                self.interrupted_delta = self.incremental and isinstance(exc.__cause__, _CLOSED)
                raise


class ResponsesSocket:
    """Only advance the connection-local parent after relay validation."""

    def __init__(self, audit, *, connect=ws_connect):
        self.audit = audit
        self.connect = connect
        self.sock = self.parent = self.completed = self.scope = None
        self.interrupted_delta = None
        self.created = 0
        self.disabled = False
        self.write_failures = 0

    def close(self):
        sock, self.sock = self.sock, None
        self.parent = self.completed = self.scope = None
        self.interrupted_delta = None
        if sock is not None:
            try:
                sock.close()
            except _CLOSED:
                pass

    def accept(self, body, reply):
        rid = reply.get('id')
        if (self.sock is None or not isinstance(rid, str) or not rid or rid != self.completed
                or reply.get('status') != 'completed' or not isinstance(reply.get('output'), list)):
            self.parent = None
            return
        history = body['input'] + reply['output']
        self.parent = (rid, _hash(_settings(body)), len(history), _hash(history))
        self.completed = None

    def receive(self, deadline):
        try:
            item = json.loads(self.sock.recv(timeout=_remaining(deadline)))
            if not isinstance(item, dict) or not isinstance(item.get('type'), str):
                raise ValueError('invalid event')
            return item
        except (ValueError, *_CLOSED) as exc:
            self.close()
            raise httpx.RemoteProtocolError('Interrupted Responses WebSocket') from exc

    def open(self, body, headers, timeout, turn):
        if self.disabled or body.get('store') is not False or body.get('stream') is not True:
            return None
        if 'previous_response_id' in body or not isinstance(body.get('input'), list):
            raise ValueError('Expected complete, stateless Responses input')
        deadline = time.monotonic() + (timeout.read or 1500)
        auth = _auth(headers)
        scope = _hash(auth)
        if self.sock is not None and (scope != self.scope or time.monotonic() - self.created >= 3300
                or getattr(getattr(self.sock, 'state', None), 'name', 'OPEN') != 'OPEN'):
            self.close()
        fresh = self.sock is None
        if fresh:
            try:
                self.sock = self.connect(ENDPOINT.replace('https://', 'wss://', 1),
                    proxy=None, additional_headers=auth, open_timeout=min(timeout.connect or 20, _remaining(deadline)),
                    close_timeout=2, ping_timeout=90, max_size=32 * 1024 * 1024)
            except _CLOSED as exc:
                # A failed handshake has not submitted a model request.
                self.disabled = True
                self.audit('websocket_unavailable', turn=turn, reason=type(exc).__name__)
                return None
            self.scope, self.created = scope, time.monotonic()
        parent, self.parent, self.completed = self.parent, None, None
        full = {'type': 'response.create', **{k: v for k, v in body.items() if k != 'stream'}}
        frame = full
        if parent:
            rid, config, n, digest = parent
            if (len(body['input']) > n and config == _hash(_settings(body))
                    and digest == _hash(body['input'][:n])):
                frame = {**full, 'previous_response_id': rid, 'input': body['input'][n:]}
        for attempt in (1, 2):
            delta = frame is not full
            payload = _text(frame)
            _remaining(deadline)
            start = time.monotonic()
            try:
                self.sock.send(payload)
            except _CLOSED as exc:
                self.close()
                # The failed frame may have reached the provider. Leave its
                # recovery to the host, but avoid cycling back from HTTP to a
                # broken socket route on every subsequent turn of this case.
                self.write_failures += 1
                if self.write_failures >= 2:
                    self.disabled = True
                    self.audit('websocket_unavailable', turn=turn, reason='repeated_write_failure')
                raise httpx.WriteError('Responses WebSocket write interrupted') from exc
            self.write_failures = 0
            self.audit('upstream_payload', turn=turn, protocol='websocket', incremental=delta,
                       new_connection=fresh and attempt == 1, attempt=attempt,
                       bytes=len(payload.encode()), send_s=time.monotonic()-start,
                       items=len(frame['input']))
            first = self.receive(deadline)
            if first['type'] != 'error':
                return _Events(self, first, deadline, incremental=delta)
            error = first.get('error') if isinstance(first.get('error'), dict) else first
            code = error.get('code')
            # Only a definitive refusal before any output can be resubmitted.
            if delta and code == 'previous_response_not_found':
                self.audit('websocket_parent_missing', turn=turn)
                frame = full
                continue
            if code == 'websocket_connection_limit_reached':
                self.close()
                self.audit('websocket_expired', turn=turn)
                return None
            status = first.get('status')
            if type(status) is int and 400 <= status < 600:
                return httpx.Response(status, json={'error': error})
            return _Events(self, first, deadline)


@contextmanager
def upstream(transport, socket, *, body, headers, timeout, force_http=False,
             recovering=False, body_sha256=None):
    """Never switch transports on a possibly submitted request."""
    transport.last_failure = None
    transport.safe_to_repeat = False
    if socket is not None:
        # A transport hint only. The native host must already have verified
        # and admitted a separate recovery request. Never reuse a dead parent.
        hint, socket.interrupted_delta = socket.interrupted_delta, None
        if recovering or force_http:
            socket.close()
        if recovering and not force_http:
            force_http = not (hint and hint == (transport.turn - 1, body_sha256, _hash(_auth(headers))))
            if not force_http:
                transport.audit('websocket_recovery_reconnect', turn=transport.turn,
                                prior_turn=transport.turn - 1)
        if not force_http:
            result = None
            try:
                result = socket.open(body, headers, timeout, transport.turn)
                if result is not None:
                    yield result
                    return
            except Exception:
                socket.close()
                if isinstance(result, _Events) and result.interrupted_delta and body_sha256:
                    socket.interrupted_delta = (transport.turn, body_sha256, _hash(_auth(headers)))
                raise
    data = _text(body).encode()
    transport.audit('upstream_payload', turn=transport.turn, protocol='http', incremental=False,
                    bytes=len(data), attempt=1)
    with transport.stream('POST', transport.endpoint, content=data, headers=headers, timeout=timeout) as r:
        yield r
