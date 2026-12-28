"""
Parishad Configuration — Pydantic Settings for all services.
"""
from __future__ import annotations

import os
from pathlib import Path
from functools import lru_cache
from pydantic import field_validator
from pydantic_settings import BaseSettings


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if os.getenv("VERCEL") or os.getenv("VERCEL_ENV") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
    CANONICAL_DB_FILE = "/tmp/parishad.db"
else:
    CANONICAL_DB_FILE = (PROJECT_ROOT / "parishad.db").as_posix()


class Settings(BaseSettings):
    """Central configuration loaded from environment / .env file."""

    # ── App ─────────────────────────────────────────────────────
    APP_NAME: str = "Parishad"
    APP_VERSION: str = "4.3.0"
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    DEBUG: bool = False
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    CORS_ORIGINS: str = "*"

    def validate_production_settings(self) -> list[str]:
        """Validate that all security requirements are met for production."""
        errors: list[str] = []
        if self.ENVIRONMENT.lower() == "production":
            insecure_keys = {
                "parishad-dev-secret-change-in-production",
                "dev-insecure-secret-key-change-in-production",
                "secret",
                "changeme",
            }
            if self.SECRET_KEY in insecure_keys or len(self.SECRET_KEY) < 32:
                errors.append("Production requires a strong, unique SECRET_KEY (minimum 32 characters).")
            if self.CORS_ORIGINS == "*" or "*" in [o.strip() for o in self.CORS_ORIGINS.split(",")]:
                errors.append("Wildcard CORS ('*') is strictly prohibited in production mode.")
            if self.ADMIN_API_KEY in ("parishad-admin-key", "admin", "admin-key", "default"):
                errors.append("Production requires a non-default ADMIN_API_KEY.")
            if "sqlite" in self.DATABASE_URL.lower():
                errors.append("Production requires an enterprise database (PostgreSQL), not SQLite.")
        return errors

    # ── Database ────────────────────────────────────────────────
    DATABASE_URL: str = f"sqlite+aiosqlite:///{CANONICAL_DB_FILE}"
    DATABASE_ECHO: bool = False

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def enforce_canonical_db(cls, v: str | None) -> str:
        if not v:
            return f"sqlite+aiosqlite:///{CANONICAL_DB_FILE}"
        v_str = str(v).strip()
        if "sqlite" in v_str and ("./parishad.db" in v_str or v_str.endswith("/parishad.db")):
            clean_path = v_str.split("sqlite+aiosqlite:///")[-1].replace("sqlite:///", "")
            if not Path(clean_path).is_absolute() or clean_path.startswith("./"):
                return f"sqlite+aiosqlite:///{CANONICAL_DB_FILE}"
        return v_str

    # ── Gemini AI ───────────────────────────────────────────────
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"

    # ── Ingestion Connectors ────────────────────────────────────
    GITHUB_WEBHOOK_SECRET: str = ""
    GITHUB_TOKEN: str = ""
    GITHUB_APP_ID: str = ""
    GITHUB_APP_PRIVATE_KEY_PATH: str = ""
    GITHUB_APP_PRIVATE_KEY: str = ""
    GITHUB_APP_INSTALLATION_ID: str = ""
    SLACK_BOT_TOKEN: str = ""
    SLACK_SIGNING_SECRET: str = ""
    JIRA_BASE_URL: str = ""
    JIRA_API_TOKEN: str = ""
    JIRA_USER_EMAIL: str = ""
    GDRIVE_CREDENTIALS_JSON: str = ""

    # ── Security ────────────────────────────────────────────────
    SECRET_KEY: str = "parishad-dev-secret-change-in-production"
    ADMIN_API_KEY: str = "parishad-admin-key"
    REVIEWER_API_KEY: str = "reviewer-key"
    ENGINEER_API_KEY: str = "engineer-key"
    VIEWER_API_KEY: str = "viewer-key"

    # ── Vector Store ────────────────────────────────────────────
    VECTOR_DIMENSION: int = 768
    SIMILARITY_THRESHOLD: float = 0.35

    # ── Council of Agents ───────────────────────────────────────
    COUNCIL_ENABLED: bool = True
    COUNCIL_CONFIDENCE_THRESHOLD: float = 0.7

    # ── Parishad Review Specialist ──────────────────────────────
    PARISHAD_LOCAL_SUMMARY_ENABLED: bool = False
    PARISHAD_LOCAL_MODEL_PATH: str = "training/saved_model"
    PARISHAD_LOCAL_INFERENCE_DEVICE: str = "auto"
    PARISHAD_LOCAL_TIMEOUT_SECONDS: float = 15.0
    PARISHAD_LOCAL_MAX_NEW_TOKENS: int = 1536

    # ── Paths ───────────────────────────────────────────────────
    BASE_DIR: str = str(Path(__file__).resolve().parent.parent)

    model_config = {
        "env_file": (str(PROJECT_ROOT / ".env"), ".env"),
        "env_file_encoding": "utf-8",
        "extra": "ignore"
    }


@lru_cache()
def get_settings() -> Settings:
    return Settings()
