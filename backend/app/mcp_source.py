"""MCP servers as a knowledge-base data source.

Wayfinder acts as an MCP *client*: it connects to each configured MCP server,
reads its resources (optionally filtered by URI glob) and/or calls configured
read-only tools, and ingests the returned text through the normal
chunk/embed/upsert pipeline.

Security model (OWASP API Top 10, SSRF Prevention, LLM Top 10):

* **Operator-defined targets only.** Servers come from ``MCP_SERVERS_JSON`` /
  ``MCP_SERVERS_FILE``. Callers pass server *names*; they can never supply a
  URL or command (API7 SSRF, injection).
* **Network egress pinned to public IPs.** HTTP servers must use ``https``;
  every connection is resolved and validated at connect time and the socket is
  opened to the validated IP (no DNS-rebinding window). No env proxies.
  ``MCP_ALLOW_PRIVATE_NETWORK=true`` lifts this for local development only.
* **Least privilege.** Only tools the server annotates ``readOnlyHint: true``
  are called (explicitly destructive tools never are). stdio servers spawn a
  local process, so they are disabled unless ``MCP_ALLOW_STDIO=true``. The
  server is never offered sampling, elicitation or roots, so it cannot drive
  our LLM or read our filesystem.
* **Secrets stay out of config.** Header/env values may reference
  ``${ENV_VAR}`` or ``${ssm:/wayfinder/mcp/...}`` (SSM SecureString, path
  restricted to ``MCP_SSM_PREFIX``). Values are resolved at connect time and
  never logged, stored or returned.
* **Bounded consumption (API4).** Per-document and per-server size caps,
  resource count caps and an overall timeout.
* **No error detail leaks.** Callers get generic error messages; detail is
  logged server-side.

Ingested text is untrusted: ``rag.py`` fences retrieved chunks and instructs
the model to treat them as data (LLM01 indirect prompt injection).
"""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Literal

import anyio
from pydantic import BaseModel, Field, field_validator, model_validator

from .config import ROOT_DIR, settings

logger = logging.getLogger("wayfinder.mcp")

NAME_PATTERN = r"^[A-Za-z0-9_-]+$"
MAX_DOC_CHARS = 500_000  # one resource or tool result
MAX_SERVER_CHARS = 5_000_000  # everything from one server in one run
MAX_URI_LEN = 1024
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,128}$")  # RFC 9110 token
_REF = re.compile(r"\$\{(ssm:[A-Za-z0-9_./-]+|[A-Za-z_][A-Za-z0-9_]*)\}")
_SSM_NAME = re.compile(r"^/[A-Za-z0-9_./-]{1,1010}$")


class McpConfigError(ValueError):
    """Invalid MCP server configuration, or a secret that cannot be resolved.

    ``code`` is a stable machine-readable reason (see ``ERROR_CODES``).
    """

    def __init__(self, message: str, code: str = "config_invalid"):
        super().__init__(message)
        self.code = code


# Stable error codes returned to callers. Messages are specific and actionable
# but never include raw exception text, resolved IPs, or secret values.
ERROR_CODES = {
    "config_invalid", "secret_missing", "secret_forbidden", "secret_unreadable",
    "stdio_disabled", "command_not_found", "url_not_https", "url_not_public",
    "dns_failed", "tls_failed", "connect_failed", "timeout", "auth_failed",
    "forbidden", "endpoint_not_found", "rate_limited", "server_http_error",
    "protocol_error", "resource_not_found", "resource_read_failed",
    "tool_not_found", "tool_not_readonly", "tool_error", "tool_call_failed",
    "doc_too_large", "budget_exhausted", "unknown_server", "unexpected_error",
}


def _err(code: str, message: str, **where: str) -> dict:
    return {**where, "code": code, "error": message}


def _leaves(exc: BaseException) -> list[BaseException]:
    """Flatten (nested) ExceptionGroups and ``__cause__`` chains."""
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for e in exc.exceptions for leaf in _leaves(e)]
    out = [exc]
    if exc.__cause__ is not None and exc.__cause__ is not exc:
        out += _leaves(exc.__cause__)
    return out


def _mcp_message(exc: BaseException) -> str:
    """The remote server's own error text (third-party, not our internals),
    truncated and stripped of control characters."""
    msg = getattr(exc, "message", "") or ""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(msg))[:200].strip()


def _status_error(status: int) -> tuple[str, str]:
    if status == 401:
        return "auth_failed", "server rejected the credentials (HTTP 401); check the configured token"
    if status == 403:
        return "forbidden", "server denied access (HTTP 403); the token lacks permission"
    if status in (404, 405):
        return "endpoint_not_found", f"no MCP endpoint at the configured url (HTTP {status}); check the path, e.g. /mcp"
    if status == 429:
        return "rate_limited", "server rate-limited the request (HTTP 429); retry later"
    return "server_http_error", f"server returned HTTP {status}"


def classify(
    exc: BaseException, *, timeout_s: float | None = None, http_status: int | None = None
) -> tuple[str, str]:
    """Map an exception to ``(code, specific message)``.

    ``http_status`` is the last HTTP error status seen on the connection: the
    MCP SDK turns non-2xx replies into a generic JSON-RPC error, losing it.
    """
    import ssl

    import httpx2
    from mcp.shared.exceptions import MCPError

    from .ingest import UnsafeURLError

    leaves = _leaves(exc)
    for e in leaves:  # most specific first
        if isinstance(e, McpConfigError):
            return e.code, str(e)
        if isinstance(e, UnsafeURLError):
            if "cannot resolve" in str(e) or "no addresses" in str(e):
                return "dns_failed", "server hostname could not be resolved"
            if "scheme" in str(e):
                return "url_not_https", "server url must use https"
            return "url_not_public", (
                "server url resolves to a private, loopback or link-local address "
                "(blocked to prevent SSRF; set MCP_ALLOW_PRIVATE_NETWORK=true for local dev only)"
            )
        if isinstance(e, httpx2.HTTPStatusError):
            return _status_error(e.response.status_code)
        if isinstance(e, ssl.SSLCertVerificationError):
            return "tls_failed", "TLS certificate verification failed for the server"
        if isinstance(e, ssl.SSLError):
            return "tls_failed", "TLS handshake with the server failed"
        if isinstance(e, MCPError):
            if http_status is not None and http_status >= 400:
                return _status_error(http_status)
            if e.code == -32601:
                return "protocol_error", "server does not support this MCP method"
            return "protocol_error", f"server returned MCP error {e.code}: {_mcp_message(e)}"
        if isinstance(e, FileNotFoundError):
            return "command_not_found", "stdio command was not found on PATH"
    for e in leaves:
        if isinstance(e, (TimeoutError, httpx2.TimeoutException)):
            limit = f" after {timeout_s:g}s" if timeout_s else ""
            return "timeout", f"server did not respond{limit}; raise timeout_seconds or check the server"
        if isinstance(e, httpx2.ConnectError):
            return "connect_failed", "could not connect to the server (refused or unreachable)"
        if isinstance(e, (httpx2.RemoteProtocolError, httpx2.DecodingError, json.JSONDecodeError)):
            return "protocol_error", "server sent a malformed MCP response"
        if isinstance(e, httpx2.TransportError):
            return "connect_failed", f"network error talking to the server ({type(e).__name__})"
    return "unexpected_error", f"unexpected error ({type(leaves[0]).__name__}); see server logs"


class McpToolCall(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)


class McpServerConfig(BaseModel):
    name: str = Field(..., pattern=NAME_PATTERN, max_length=64)
    transport: Literal["http", "stdio"] = "http"
    # http
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    # stdio
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    # what to ingest
    category: str = Field("mcp", pattern=NAME_PATTERN, max_length=40)
    resources: bool = True
    include: list[str] = Field(default_factory=lambda: ["*"])
    exclude: list[str] = Field(default_factory=list)
    max_resources: int = Field(200, ge=1, le=5000)
    tools: list[McpToolCall] = Field(default_factory=list)
    timeout_seconds: float = Field(120.0, gt=0, le=900)

    @field_validator("headers")
    @classmethod
    def _header_names(cls, v: dict[str, str]) -> dict[str, str]:
        for name in v:
            if not _HEADER_NAME.match(name):
                raise ValueError(f"invalid header name: {name!r}")
        return v

    @model_validator(mode="after")
    def _check_transport(self) -> McpServerConfig:
        if self.transport == "http":
            if not self.url or not self.url.startswith(("https://", "http://")):
                raise ValueError(f"server {self.name!r}: http transport needs an http(s) url")
        elif not self.command:
            raise ValueError(f"server {self.name!r}: stdio transport needs a command")
        return self

    def wants(self, uri: str) -> bool:
        return any(fnmatch.fnmatchcase(uri, p) for p in self.include) and not any(
            fnmatch.fnmatchcase(uri, p) for p in self.exclude
        )


class McpServersFile(BaseModel):
    servers: list[McpServerConfig] = Field(default_factory=list)


# ── Config loading ───────────────────────────────────────────────────────────
def load_servers() -> dict[str, McpServerConfig]:
    """Return configured servers by name (``{}`` when none are configured)."""
    raw: str | None = settings.mcp_servers_json.strip() or None
    if raw is None:
        path = Path(settings.mcp_servers_file)
        path = path if path.is_absolute() else ROOT_DIR / path
        if not path.exists():
            return {}
        raw = path.read_text(encoding="utf-8")
    try:
        parsed = McpServersFile.model_validate(json.loads(raw))
    except (json.JSONDecodeError, ValueError) as exc:
        raise McpConfigError(f"invalid MCP server config: {exc}") from exc
    servers: dict[str, McpServerConfig] = {}
    for server in parsed.servers:
        if server.name in servers:
            raise McpConfigError(f"duplicate MCP server name {server.name!r}")
        servers[server.name] = server
    return servers


# ── Secrets ──────────────────────────────────────────────────────────────────
def _ssm_get(name: str) -> str:
    """Read one SecureString. Isolated so tests can replace it."""
    import boto3

    client = boto3.client("ssm", region_name=settings.aws_region)
    return client.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def _resolve_refs(value: str) -> str:
    """Expand ``${ENV}`` and ``${ssm:/path}``. Missing values are errors, never
    empty strings. Error messages name the reference, never its value."""

    def sub(m: re.Match[str]) -> str:
        ref = m.group(1)
        if ref.startswith("ssm:"):
            name = ref[4:]
            prefix = settings.mcp_ssm_prefix
            if not (_SSM_NAME.match(name) and name.startswith(prefix) and ".." not in name):
                raise McpConfigError(
                    f"SSM parameter {name!r} is outside the allowed prefix {prefix!r}", "secret_forbidden"
                )
            try:
                return _ssm_get(name)
            except Exception as exc:  # noqa: BLE001
                err = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
                if err == "ParameterNotFound":
                    raise McpConfigError(f"SSM parameter {name!r} does not exist", "secret_missing") from exc
                if err in ("AccessDeniedException", "AccessDenied"):
                    raise McpConfigError(
                        f"access denied reading SSM parameter {name!r}; check ssm:GetParameter on the role",
                        "secret_unreadable",
                    ) from exc
                raise McpConfigError(f"could not read SSM parameter {name!r}", "secret_unreadable") from exc
        if ref not in os.environ:
            raise McpConfigError(f"environment variable {ref} is not set", "secret_missing")
        return os.environ[ref]

    resolved = _REF.sub(sub, value)
    if "\r" in resolved or "\n" in resolved:  # header injection
        raise McpConfigError("a resolved header/env value contains a line break", "config_invalid")
    return resolved


# ── Network: SSRF-safe transport for HTTP servers ────────────────────────────
def _pinned_http_client(headers: dict[str, str]) -> Any:
    """An httpx2 client whose every connection goes to a validated public IP.

    Same design as ``ingest._PinnedPublicBackend`` (for the httpx stack), built
    on httpcore2 for the MCP SDK's httpx2 client. Redirects stay off at the
    client level; the MCP transport follows same-origin redirects only, and
    each hop reconnects through this backend.
    """
    import httpcore2
    import httpx2

    from .ingest import UnsafeURLError, _resolve_public_ips

    class PinnedBackend(httpcore2.AnyIOBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            ips = await anyio.to_thread.run_sync(_resolve_public_ips, host, port)
            last_exc: Exception | None = None
            for ip in ips:
                try:
                    return await super().connect_tcp(
                        str(ip), port, timeout=timeout, local_address=local_address,
                        socket_options=socket_options,
                    )
                except httpcore2.ConnectError as exc:
                    last_exc = exc
            raise last_exc or UnsafeURLError(f"could not connect to {host}")

    transport = httpx2.AsyncHTTPTransport(trust_env=False)
    transport._pool = httpcore2.AsyncConnectionPool(
        ssl_context=httpx2.create_ssl_context(trust_env=False),
        network_backend=PinnedBackend(),
    )
    return httpx2.AsyncClient(
        transport=transport,
        trust_env=False,  # never route via an env proxy (it would resolve DNS itself)
        follow_redirects=False,
        headers=headers or None,
        timeout=httpx2.Timeout(30.0, read=300.0),
    )


class _HttpStatus:
    """Holds the last HTTP error status seen on one server connection."""

    def __init__(self) -> None:
        self.status: int | None = None

    async def hook(self, response: Any) -> None:
        if response.status_code >= 400:
            self.status = response.status_code


def _client_target(server: McpServerConfig, seen: _HttpStatus | None = None) -> Any:
    """Build what :class:`mcp.client.Client` connects to. Secrets are resolved
    here, at connect time, so they are never stored on the config object."""
    if server.transport == "http":
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        from .ingest import _validate_public_url

        headers = {k: _resolve_refs(v) for k, v in server.headers.items()}
        if settings.mcp_allow_private_network:
            # Local development only (e.g. http://localhost MCP servers).
            http_client = create_mcp_http_client(headers=headers or None)
        else:
            if not server.url.startswith("https://"):
                raise McpConfigError("server url must use https", "url_not_https")
            _validate_public_url(server.url)  # fail fast; enforced again at connect
            http_client = _pinned_http_client(headers)
        if seen is not None:
            http_client.event_hooks = {"request": [], "response": [seen.hook]}
        return streamable_http_client(server.url, http_client=http_client)

    if not settings.mcp_allow_stdio:
        raise McpConfigError(
            "stdio servers are disabled; set MCP_ALLOW_STDIO=true where spawning processes is acceptable",
            "stdio_disabled",
        )
    from mcp.client.stdio import StdioServerParameters

    # Minimal environment: only PATH (so npx/uvx resolve) plus what the config
    # names. Our own AWS credentials and other secrets are NOT inherited.
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    env.update({k: _resolve_refs(v) for k, v in server.env.items()})
    return StdioServerParameters(command=server.command, args=server.args, env=env)


# ── Content extraction ───────────────────────────────────────────────────────
_TEXTUAL_MIME = ("application/json", "application/xml", "application/yaml", "application/x-yaml")


def _resource_text(contents: list[Any]) -> str:
    parts: list[str] = []
    for item in contents:
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(text)
            continue
        blob, mime = getattr(item, "blob", None), getattr(item, "mime_type", None) or ""
        if blob and (mime.startswith("text/") or mime in _TEXTUAL_MIME):
            if len(blob) > MAX_DOC_CHARS * 2:  # base64 ~1.33x; don't decode huge blobs
                continue
            parts.append(base64.b64decode(blob).decode("utf-8", errors="replace"))
    return "\n\n".join(p for p in parts if p.strip())


def _tool_text(result: Any) -> str:
    text = "\n\n".join(
        c.text for c in result.content if getattr(c, "type", None) == "text" and c.text.strip()
    )
    if not text and result.structured_content:
        text = json.dumps(result.structured_content, indent=2, sort_keys=True)
    return text


def _tool_source(server: str, call: McpToolCall) -> str:
    source = f"mcp://{server}/tool/{call.name}"
    if call.arguments:
        digest = hashlib.sha256(json.dumps(call.arguments, sort_keys=True).encode()).hexdigest()[:12]
        source += f"#{digest}"
    return source


def _readonly_tools(tools: list[Any]) -> set[str]:
    """Names of tools the server declares read-only and not destructive."""
    allowed = set()
    for tool in tools:
        ann = getattr(tool, "annotations", None)
        if ann and getattr(ann, "read_only_hint", None) is True and getattr(ann, "destructive_hint", None) is not True:
            allowed.add(tool.name)
    return allowed


# ── Fetching ─────────────────────────────────────────────────────────────────
async def _collect(
    server: McpServerConfig, target: Any = None, seen: _HttpStatus | None = None
) -> tuple[list[tuple[str, str]], list[dict]]:
    """Return ``([(source, text), ...], errors)`` for one server.

    ``target`` overrides the connection (tests pass an in-process server).
    """
    from mcp.client import Client

    docs: list[tuple[str, str]] = []
    errors: list[dict] = []
    budget = MAX_SERVER_CHARS

    def add(source: str, text: str) -> None:
        nonlocal budget
        if not text.strip():
            return
        if len(text) > MAX_DOC_CHARS:
            errors.append(_err("doc_too_large", f"skipped: {len(text):,} characters exceeds the {MAX_DOC_CHARS:,} limit", source=source))
            return
        if len(text) > budget:
            errors.append(_err("budget_exhausted", f"skipped: the {MAX_SERVER_CHARS:,}-character per-server budget is used up", source=source))
            return
        budget -= len(text)
        docs.append((source, text))

    def fail(source: str, default_code: str, exc: BaseException) -> None:
        logger.warning("MCP request failed for %s: %r", source, exc)
        code, message = classify(exc)
        if code == "unexpected_error":
            code = default_code
        if code == "protocol_error" and default_code == "resource_read_failed" and "-32002" in message:
            code, message = "resource_not_found", "server says the resource does not exist"
        errors.append(_err(code, message, source=source))

    with anyio.fail_after(server.timeout_seconds):
        # No sampling / elicitation / roots callbacks: the server gets no
        # capability to call our model or see our files.
        async with Client(
            target if target is not None else _client_target(server, seen),
            read_timeout_seconds=min(server.timeout_seconds, 60.0),
        ) as client:
            if server.resources:
                uris: list[str] = []
                cursor: str | None = None
                for _ in range(100):  # page cap: a server cannot loop us forever
                    page = await client.list_resources(cursor=cursor)
                    uris.extend(
                        str(r.uri) for r in page.resources
                        if len(str(r.uri)) <= MAX_URI_LEN and server.wants(str(r.uri))
                    )
                    cursor = page.next_cursor
                    if not cursor or len(uris) >= server.max_resources:
                        break
                for uri in uris[: server.max_resources]:
                    source = f"mcp://{server.name}/{uri}"
                    try:
                        result = await client.read_resource(uri)
                    except Exception as exc:  # noqa: BLE001 - one bad resource must not stop the rest
                        fail(source, "resource_read_failed", exc)
                        continue
                    add(source, _resource_text(result.contents))

            if server.tools:
                listed = await client.list_tools()
                allowed = _readonly_tools(listed.tools)
                known = {t.name for t in listed.tools}
                for call in server.tools:
                    source = _tool_source(server.name, call)
                    if call.name not in known:
                        errors.append(_err("tool_not_found", f"server has no tool named {call.name!r}", source=source))
                        continue
                    if call.name not in allowed:
                        errors.append(_err(
                            "tool_not_readonly",
                            f"refused to call {call.name!r}: the server does not annotate it readOnlyHint=true "
                            "(only read-only tools are called, for least privilege)",
                            source=source,
                        ))
                        continue
                    try:
                        result = await client.call_tool(call.name, call.arguments)
                    except Exception as exc:  # noqa: BLE001
                        fail(source, "tool_call_failed", exc)
                        continue
                    if result.is_error:
                        detail = re.sub(r"[\x00-\x1f\x7f]+", " ", _tool_text(result))[:200].strip()
                        logger.warning("MCP tool %s returned an error: %s", source, detail)
                        errors.append(_err("tool_error", f"tool reported an error: {detail or 'no detail'}", source=source))
                    else:
                        add(source, _tool_text(result))
    return docs, errors


def collect_documents(
    servers: list[McpServerConfig], targets: dict[str, Any] | None = None
) -> tuple[list[tuple[str, str, str]], list[str], list[dict]]:
    """Fetch every server. Returns ``(docs, ok_servers, errors)``, where each
    doc is ``(source, text, category)``. A failing server is reported in
    ``errors`` and does not stop the others."""
    targets = targets or {}
    docs: list[tuple[str, str, str]] = []
    ok: list[str] = []
    errors: list[dict] = []
    for server in servers:
        seen = _HttpStatus()
        try:
            got, errs = anyio.run(_collect, server, targets.get(server.name), seen)
        except Exception as exc:  # noqa: BLE001
            # Full detail (hosts, IPs, stack) is logged; callers get a specific
            # code + message that names no internals or secret values.
            code, message = classify(exc, timeout_s=server.timeout_seconds, http_status=seen.status)
            logger.warning(
                "MCP server %s failed [%s]: %r", server.name, code, exc,
                exc_info=exc if code == "unexpected_error" else None,
            )
            errors.append(_err(code, message, server=server.name))
            continue
        ok.append(server.name)
        docs.extend((source, text, server.category) for source, text in got)
        errors.extend({"server": server.name, **e} for e in errs)
    return docs, ok, errors
