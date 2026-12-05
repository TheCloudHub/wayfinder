"""Ingestion pipeline: read local docs or fetch web docs, chunk, embed, upsert."""
from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx
from bs4 import BeautifulSoup
from langchain_text_splitters import RecursiveCharacterTextSplitter

from .bedrock import embed_batch
from .config import ROOT_DIR, settings
from .mcp_source import collect_documents, load_servers
from .vectorstore import Chunk, get_vector_store

TEXT_EXTENSIONS = {".md", ".markdown", ".txt", ".rst"}


def _splitter() -> RecursiveCharacterTextSplitter:
    return RecursiveCharacterTextSplitter(
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
        separators=["\n## ", "\n### ", "\n\n", "\n", ". ", " ", ""],
    )


def _chunk(text: str, source: str, extra: dict | None = None) -> list[Chunk]:
    docs = _splitter().split_text(text)
    chunks: list[Chunk] = []
    for i, piece in enumerate(docs):
        meta = {"source": source, "chunk": i}
        if extra:
            meta.update(extra)
        chunks.append(Chunk(text=piece, metadata=meta))
    return chunks


def _embed_and_store(chunks: list[Chunk]) -> int:
    if not chunks:
        return 0
    store = get_vector_store()
    store.ensure_ready()
    embeddings = embed_batch([c.text for c in chunks])
    store.upsert(chunks, embeddings)
    return len(chunks)


def ingest_directory(directory: str | Path | None = None) -> dict:
    """Ingest every supported text file under ``directory`` (recursively)."""
    base = Path(directory) if directory else ROOT_DIR / "data" / "knowledge_base"
    if not base.exists():
        return {"files": 0, "chunks": 0, "message": f"No such directory: {base}"}

    all_chunks: list[Chunk] = []
    files = 0
    for path in sorted(base.rglob("*")):
        if path.suffix.lower() not in TEXT_EXTENSIONS or not path.is_file():
            continue
        files += 1
        rel = path.relative_to(base)
        category = rel.parts[0] if len(rel.parts) > 1 else "general"
        all_chunks.extend(
            _chunk(path.read_text(encoding="utf-8"), source=str(rel), extra={"category": category})
        )

    stored = _embed_and_store(all_chunks)
    return {"files": files, "chunks": stored}


MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MiB of HTML is plenty for a docs page


class UnsafeURLError(ValueError):
    """Raised when a URL targets a non-public address or a disallowed scheme."""


def _resolve_public_ips(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve ``host`` and return its addresses, failing closed unless EVERY
    address is public (globally routable). Blocks loopback, RFC1918, link-local
    (incl. the 169.254.169.254 metadata endpoint), CGNAT, multicast, etc.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:  # fail closed on DNS errors
        raise UnsafeURLError(f"cannot resolve host {host!r}") from exc
    ips = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise UnsafeURLError(f"host {host!r} resolves to non-public address {ip}")
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise UnsafeURLError(f"host {host!r} has no addresses")
    return ips


def _validate_public_url(url: str) -> None:
    """Early, cheap rejection of obviously unsafe URLs (OWASP SSRF guidance):
    http(s) only, no embedded credentials, host must resolve to public IPs.

    This check alone is NOT sufficient (the client would resolve DNS again);
    the real enforcement is :class:`_PinnedPublicBackend` at connect time.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError(f"scheme not allowed: {parts.scheme or '(none)'}")
    if not parts.hostname:
        raise UnsafeURLError("URL has no host")
    if parts.username or parts.password:
        raise UnsafeURLError("credentials in URL are not allowed")
    _resolve_public_ips(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))


class _PinnedPublicBackend(httpcore.SyncBackend):
    """httpcore network backend that closes the DNS-rebinding / TOCTOU gap.

    The hostname is resolved and validated *at connect time*, and the socket
    is opened to one of those validated IPs: no second, unchecked DNS lookup
    happens. TLS is unaffected: httpcore still passes the original hostname as
    ``server_hostname``, so SNI and certificate verification use the real name.
    """

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        last_exc: Exception | None = None
        for ip in _resolve_public_ips(host, port):
            try:
                return super().connect_tcp(
                    str(ip), port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options,
                )
            except httpcore.ConnectError as exc:  # try the next validated address
                last_exc = exc
        raise last_exc or httpcore.ConnectError(f"could not connect to {host}")


class _PinnedTransport(httpx.HTTPTransport):
    """httpx transport whose connection pool uses :class:`_PinnedPublicBackend`."""

    def __init__(self) -> None:
        super().__init__()
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            network_backend=_PinnedPublicBackend(),
        )


def _safe_client() -> httpx.Client:
    # trust_env=False: never route through an env-configured proxy, which would
    # do its own (unchecked) DNS resolution and bypass the pinned backend.
    return httpx.Client(
        transport=_PinnedTransport(),
        trust_env=False,
        follow_redirects=False,
        timeout=30.0,
        headers={"User-Agent": "rag-onboarding/1.0"},
    )


def fetch_url_text(url: str) -> str:
    """Fetch a web page and return readable text content.

    Redirects are followed manually so every hop is re-validated, connections
    are pinned to validated public IPs, and the body is size-capped.
    """
    with _safe_client() as client:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            _validate_public_url(current)
            with client.stream("GET", current) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise httpx.HTTPError(f"redirect without Location from {current}")
                    current = urljoin(current, location)
                    continue
                resp.raise_for_status()
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise httpx.HTTPError(f"response larger than {MAX_RESPONSE_BYTES} bytes")
                encoding = resp.encoding or "utf-8"
                html = body.decode(encoding, errors="replace")
                break
        else:
            raise httpx.HTTPError(f"too many redirects (> {MAX_REDIRECTS})")

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    return "\n".join(line.strip() for line in main.get_text("\n").splitlines() if line.strip())


def ingest_mcp(server_names: list[str] | None = None) -> dict:
    """Ingest resources / tool output from configured MCP servers.

    ``server_names`` selects servers by name; ``None`` means all configured.
    """
    servers = load_servers()
    if not servers:
        return {"chunks": 0, "ingested": [], "errors": [], "message": "No MCP servers configured"}
    unknown = sorted(set(server_names or []) - servers.keys())
    if unknown:
        return {"chunks": 0, "ingested": [], "errors": [
            {"server": n, "code": "unknown_server", "error": f"no MCP server named {n!r} is configured"}
            for n in unknown
        ]}
    selected = [servers[n] for n in server_names] if server_names else list(servers.values())

    docs, _ok, errors = collect_documents(selected)
    all_chunks: list[Chunk] = []
    for source, text, category in docs:
        all_chunks.extend(_chunk(text, source=source, extra={"category": category}))
    stored = _embed_and_store(all_chunks)
    return {"ingested": [source for source, _, _ in docs], "chunks": stored, "errors": errors}


def ingest_urls(urls: list[str], category: str = "web") -> dict:
    """Fetch and ingest a list of documentation URLs."""
    all_chunks: list[Chunk] = []
    ingested: list[str] = []
    errors: list[dict] = []
    for url in urls:
        try:
            text = fetch_url_text(url)
            all_chunks.extend(_chunk(text, source=url, extra={"category": category}))
            ingested.append(url)
        except Exception as exc:  # noqa: BLE001 - surface per-URL failures
            errors.append({"url": url, "error": str(exc)})

    stored = _embed_and_store(all_chunks)
    return {"ingested": ingested, "chunks": stored, "errors": errors}
