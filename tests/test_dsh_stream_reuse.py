"""Transport completion is bounded and cannot change tool semantics."""
import threading
import time
import httpx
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
