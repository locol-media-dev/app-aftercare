"""The outbound delivery client (CORE-03) against a local test server.

The plugin is built directly, not loaded from plugins.yaml, because the egress rules
(rightly) refuse 127.0.0.1. Those rules are covered in test_egress.py. This file is
about what happens on the wire.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from plugins import delivery
from plugins.contract import PLUGIN_CONTRACT_VERSION
from plugins.registry import Plugin, Secret
from plugins.signing import verify

SECRET = b"k" * 40
BODY_MARKER = "do-not-log-this-body"


class _Handler(BaseHTTPRequestHandler):
    received: list = []

    def log_message(self, *args):  # keep test output clean
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        _Handler.received.append((self.path, dict(self.headers), body))

        if self.path == "/ok":
            self._reply(200, json.dumps({"decision": "allow", "echo": BODY_MARKER}).encode())
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/error":
            self._reply(500, b"internal detail " + BODY_MARKER.encode())
        elif self.path == "/big":
            self._reply(200, b"x" * (delivery.MAX_RESPONSE_BYTES + 1))
        elif self.path == "/big-chunked":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for _ in range(5):
                chunk = b"y" * 20000
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        elif self.path == "/slow":
            time.sleep(1.5)
            self._reply(200, b"{}")

    def _reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    delivery.close()


@pytest.fixture(autouse=True)
def _clear_received():
    _Handler.received.clear()


def _plugin(url):
    return Plugin(name="example-plugin", url=url, contract="^2.0", signing_secret=Secret(SECRET))


def _deliver(server, path, timeout=2, body=None):
    payload = body if body is not None else json.dumps({"secret": BODY_MARKER}).encode()
    return delivery.deliver(_plugin(server + path), "user.registered", "delivery-1", payload, timeout)


def test_success_returns_body_and_sends_signed_headers(server):
    result = _deliver(server, "/ok")
    assert result.ok and result.status == 200
    assert json.loads(result.body)["decision"] == "allow"

    _, headers, body = _Handler.received[0]
    assert headers["X-Aftercare-Event"] == "user.registered"
    assert headers["X-Aftercare-Delivery"] == "delivery-1"
    assert headers["X-Aftercare-Contract-Version"] == PLUGIN_CONTRACT_VERSION
    assert verify(SECRET, headers["X-Aftercare-Timestamp"], headers["X-Aftercare-Signature"], body)
    assert not verify(b"wrong" * 8, headers["X-Aftercare-Timestamp"], headers["X-Aftercare-Signature"], body)


def test_redirect_is_a_failure_and_is_not_followed(server):
    result = _deliver(server, "/redirect")
    assert not result.ok and result.status == 302 and result.error == "redirect_not_followed"
    assert len(_Handler.received) == 1


def test_non_2xx_is_a_failure_without_the_body(server):
    result = _deliver(server, "/error")
    assert not result.ok and result.status == 500 and result.body == b""


@pytest.mark.parametrize("path", ["/big", "/big-chunked"])
def test_oversized_response_is_a_failure(server, path):
    result = _deliver(server, path)
    assert not result.ok and result.error == "response_too_large"


def test_timeout(server):
    started = time.monotonic()
    result = _deliver(server, "/slow", timeout=0.3)
    assert not result.ok and result.error == "timeout"
    assert time.monotonic() - started < 1.4


def test_unreachable_plugin_is_a_failure_not_an_exception():
    result = delivery.deliver(_plugin("http://127.0.0.1:1/hook"), "user.registered", "d", b"{}", 1)
    # Windows retries a refused connect before giving up, so this can surface as a
    # connect timeout rather than a refusal. Either way it is a result, not a raise.
    assert not result.ok
    assert result.error == "timeout" or result.error.startswith("transport_error")


def test_timeout_is_capped(server, monkeypatch):
    seen = {}
    real_stream = delivery._get_client().stream

    def spy(*args, **kwargs):
        seen["timeout"] = kwargs["timeout"]
        return real_stream(*args, **kwargs)

    monkeypatch.setattr(delivery._get_client(), "stream", spy)
    _deliver(server, "/ok", timeout=60)
    assert seen["timeout"].read == delivery.MAX_TIMEOUT_SECONDS


def test_logs_have_no_bodies_or_signatures(server, capsys):
    for path in ("/ok", "/error", "/redirect"):
        _deliver(server, path)
    out = capsys.readouterr().out
    assert out.count("[PLUGINS] delivery plugin=example-plugin event=user.registered delivery=delivery-1") == 3
    assert BODY_MARKER not in out
    for _, headers, _ in _Handler.received:
        assert headers["X-Aftercare-Signature"] not in out


def test_environment_proxies_are_ignored(server, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    delivery.close()  # a fresh client must still ignore them
    assert _deliver(server, "/ok").ok
