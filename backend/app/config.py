"""Application configuration loaded from environment variables."""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # AWS / Bedrock
    aws_region: str = "us-east-1"
    aws_profile: str | None = None
    bedrock_llm_model_id: str = "us.amazon.nova-2-lite-v1:0"
    bedrock_embed_model_id: str = "amazon.titan-embed-text-v2:0"
    bedrock_embed_dim: int = 1024

    # Vector store
    vector_backend: str = "local"  # "local" | "s3vectors"
    s3_vector_bucket: str = "devonboarding-rag"
    s3_vector_index: str = "knowledge-base"
    local_store_path: str = "data/vector_store.json"

    # Retrieval / generation
    retrieval_top_k: int = 5
    chunk_size: int = 1200
    chunk_overlap: int = 150
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1024

    # Evaluation (scripts/eval.py): a different, stronger model judges the
    # generator's answers, to avoid self-preference bias. Amazon Ergo reasons
    # before answering and rejects `temperature`, so the judge samples several
    # times and takes the median instead.
    eval_judge_model_id: str = "us.amazon.ergo-1.0"
    eval_judge_samples: int = 3
    eval_judge_max_tokens: int = 4000

    # MCP data sources: inline JSON (wins if set) or a JSON file path.
    # See backend/app/mcp_source.py for the format.
    mcp_servers_json: str = ""
    mcp_servers_file: str = "mcp_servers.json"
    # Least privilege: everything below is off unless explicitly enabled.
    mcp_ingest_api_enabled: bool = False  # POST /api/ingest/mcp (CLI always works)
    mcp_allow_stdio: bool = False  # stdio servers spawn local processes
    mcp_allow_private_network: bool = False  # local dev only: http + private IPs
    mcp_ssm_prefix: str = "/wayfinder/mcp/"  # ${ssm:...} refs must live under this

    # Server
    host: str = "127.0.0.1"  # override to 0.0.0.0 in containers via HOST env
    port: int = 8000

    # Security: comma-separated allowed CORS origins. Empty = same-origin only
    # (the UI is served by this app, so no cross-origin access is needed).
    cors_allow_origins: str = ""

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]

    @property
    def local_store_abspath(self) -> Path:
        p = Path(self.local_store_path)
        return p if p.is_absolute() else ROOT_DIR / p


settings = Settings()
