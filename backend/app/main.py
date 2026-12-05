"""FastAPI application: REST API + static chat UI."""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT_DIR, settings
from .ingest import ingest_directory, ingest_mcp, ingest_urls
from .mcp_source import McpConfigError, load_servers
from .models import ChatRequest, ChatResponse, IngestMcpRequest, IngestResponse, IngestUrlsRequest
from .rag import answer

logger = logging.getLogger("wayfinder")

app = FastAPI(title="Developer Onboarding RAG", version="1.0.0")

# CORS is opt-in and restrictive by default. The chat UI is served same-origin,
# so no cross-origin access is granted unless CORS_ALLOW_ORIGINS is configured.
if settings.cors_origins_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

FRONTEND_DIR = ROOT_DIR / "frontend"


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "vector_backend": settings.vector_backend, "llm": settings.bedrock_llm_model_id}


@app.post("/api/chat", response_model=ChatResponse)
def chat_endpoint(req: ChatRequest) -> ChatResponse:
    try:
        result = answer(req.question, top_k=req.top_k)
    except Exception as exc:  # noqa: BLE001
        # Log the full error server-side; never echo raw exception text (ARNs,
        # account ids, model ids, stack details) back to the client.
        logger.exception("chat generation failed")
        raise HTTPException(
            status_code=502, detail="The assistant could not generate an answer. Please try again."
        ) from exc
    return ChatResponse(**result)


@app.post("/api/ingest/local", response_model=IngestResponse)
def ingest_local_endpoint() -> IngestResponse:
    return IngestResponse(**ingest_directory())


@app.post("/api/ingest/urls", response_model=IngestResponse)
def ingest_urls_endpoint(req: IngestUrlsRequest) -> IngestResponse:
    return IngestResponse(**ingest_urls(req.urls, category=req.category))


@app.get("/api/ingest/mcp/servers")
def list_mcp_servers() -> dict:
    """Configured MCP data sources (names and what they ingest; no secrets)."""
    if not settings.mcp_ingest_api_enabled:
        raise HTTPException(status_code=403, detail="MCP ingestion over the API is disabled")
    try:
        servers = load_servers()
    except McpConfigError as exc:
        logger.error("MCP config invalid: %s", exc)
        raise HTTPException(status_code=500, detail=f"MCP server configuration is invalid: {exc}") from exc
    return {
        "servers": [
            {"name": s.name, "transport": s.transport, "category": s.category,
             "resources": s.resources, "tools": [t.name for t in s.tools]}
            for s in servers.values()
        ]
    }


@app.post("/api/ingest/mcp", response_model=IngestResponse)
def ingest_mcp_endpoint(req: IngestMcpRequest | None = None) -> IngestResponse:
    if not settings.mcp_ingest_api_enabled:
        raise HTTPException(
            status_code=403,
            detail="MCP ingestion over the API is disabled (MCP_INGEST_API_ENABLED=false); "
            "use scripts/ingest_docs.py --mcp, or enable it behind AWS_IAM auth.",
        )
    try:
        result = ingest_mcp((req.servers if req else None) or None)
    except McpConfigError as exc:
        # Config errors name fields and refs, never secret values.
        logger.error("MCP config invalid: %s", exc)
        raise HTTPException(status_code=500, detail=f"MCP server configuration is invalid: {exc}") from exc
    return IngestResponse(**result)


# ── Static chat UI ───────────────────────────────────────────────────────────
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(str(FRONTEND_DIR / "index.html"))


def main() -> None:
    import uvicorn

    uvicorn.run("backend.app.main:app", host=settings.host, port=settings.port, reload=True)


if __name__ == "__main__":
    main()
