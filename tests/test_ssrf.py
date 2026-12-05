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

    real_client = httpx.Client

    def fake_validate(url):
        from urllib.parse import urlsplit

        if urlsplit(url).hostname not in allowed_hosts:
            raise UnsafeURLError(f"blocked {url}")

    monkeypatch.setattr(ingest, "_validate_public_url", fake_validate)
    monkeypatch.setattr(
        ingest.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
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
