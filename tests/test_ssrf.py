from __future__ import annotations

import pytest

from backend.app.ingest import UnsafeURLError, _validate_public_url


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "http://127.0.0.1/",
        "http://localhost:9001/2018-06-01/runtime/invocation/next",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
        "http://user:pass@example.com/",
        "http:///nohost",
    ],
)
def test_blocks_unsafe_urls(url):
    with pytest.raises(UnsafeURLError):
        _validate_public_url(url)


def test_allows_public_ip_literal():
    _validate_public_url("https://8.8.8.8/")  # no DNS lookup needed for an IP literal


def _patch_client(monkeypatch, handler, allowed_hosts):
    import httpx

    from backend.app import ingest

    def fake_validate(url):
        from urllib.parse import urlsplit

        if urlsplit(url).hostname not in allowed_hosts:
            raise UnsafeURLError(f"blocked {url}")

    monkeypatch.setattr(ingest, "_validate_public_url", fake_validate)
    monkeypatch.setattr(
        ingest,
        "_safe_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False),
    )
    return ingest


def test_redirect_to_internal_host_is_blocked(monkeypatch):
    import httpx

    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    ingest = _patch_client(monkeypatch, handler, {"docs.example.com"})
    with pytest.raises(UnsafeURLError):
        ingest.fetch_url_text("https://docs.example.com/start")


def test_public_redirect_is_followed_and_text_extracted(monkeypatch):
    import httpx

    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, html="<html><body><nav>x</nav><main><p>Hello docs</p></main></body></html>")

    ingest = _patch_client(monkeypatch, handler, {"docs.example.com"})
    assert ingest.fetch_url_text("https://docs.example.com/old") == "Hello docs"


# ── Connect-time pinning (DNS rebinding / TOCTOU) ───────────────────────────
def test_connect_time_guard_blocks_even_if_precheck_is_bypassed(monkeypatch):
    """Simulates a rebinding attacker whose name passed the pre-check: the
    pinned backend re-resolves at connect time and refuses a loopback target,
    so no socket is ever opened to it."""
    import http.server
    import threading

    from backend.app import ingest

    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<main>internal secret</main>")

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(ingest, "_validate_public_url", lambda url: None)
        with pytest.raises(UnsafeURLError):
            ingest.fetch_url_text(f"http://localhost:{server.server_address[1]}/")
        assert hits == []  # the internal server was never reached
    finally:
        server.shutdown()


def test_socket_is_opened_to_the_validated_ip_not_the_hostname(monkeypatch):
    import socket

    import httpcore

    from backend.app import ingest

    def fake_getaddrinfo(host, port, *a, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    connected = []

    def fake_connect(self, host, port, **kw):
        connected.append((host, port))
        raise httpcore.ConnectError("stop here")

    monkeypatch.setattr(ingest.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect)
    backend = ingest._PinnedPublicBackend()
    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("docs.example.com", 443)
    assert connected == [("93.184.216.34", 443)]


def test_pinned_client_ignores_proxy_env(monkeypatch):
    from backend.app import ingest

    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")
    client = ingest._safe_client()
    assert client._mounts == {}  # no env proxy mounted; pinned transport is used
    assert isinstance(client._transport, ingest._PinnedTransport)
