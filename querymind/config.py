import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    ollama_host: str = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
    llm_timeout: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
    prompt_version: str = os.getenv("PROMPT_VERSION", "v2")
    max_repairs: int = int(os.getenv("MAX_REPAIRS", "2"))
    retry_on_empty: bool = _bool("RETRY_ON_EMPTY", "true")
    db_path: str = os.getenv("DB_URL") or os.getenv("DB_PATH", "data/demo.db")
    access_config: str = os.getenv("ACCESS_CONFIG", "config/access.yaml")
    schema_notes: str = os.getenv("SCHEMA_NOTES", "config/schema_notes.yaml")
    max_rows: int = int(os.getenv("MAX_ROWS", "200"))
    max_value_bytes: int = int(os.getenv("MAX_VALUE_BYTES", "100000"))
    max_result_bytes: int = int(os.getenv("MAX_RESULT_BYTES", "2000000"))
    query_timeout: float = float(os.getenv("QUERY_TIMEOUT_SECONDS", "5"))
    consistency_samples: int = int(os.getenv("CONSISTENCY_SAMPLES", "1"))
    min_agreement: float = float(os.getenv("MIN_AGREEMENT", "0.6"))
    sample_temperature: float = float(os.getenv("SAMPLE_TEMPERATURE", "0.7"))
    rate_limit_per_minute: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "30"))
    auth_fail_limit: int = int(os.getenv("AUTH_FAIL_LIMIT_PER_MINUTE", "10"))
    session_turns: int = int(os.getenv("SESSION_TURNS", "3"))
    audit_log: str = os.getenv("AUDIT_LOG", "logs/audit.jsonl")
    # "production" refuses to start with the public demo keys. Anything else is development.
    env: str = os.getenv("QUERYMIND_ENV", "development").strip().lower()
    # Durable sessions and rate limits (shared by worker processes). Empty = in memory.
    state_db: str = os.getenv("STATE_DB", "data/state.db")
    # Schema retrieval: used only when the role's whole schema would exceed the budget.
    schema_prompt_budget: int = int(os.getenv("SCHEMA_PROMPT_BUDGET_CHARS", "24000"))
    retrieval_top_tables: int = int(os.getenv("RETRIEVAL_TOP_TABLES", "8"))
    # Addresses of reverse proxies whose X-Forwarded-For is believed (comma-separated CIDRs).
    trusted_proxies: str = os.getenv("TRUSTED_PROXIES", "")
    # PostgreSQL: deepest chain of string-growing operations a query may stack (2**depth growth).
    max_amplify_depth: int = int(os.getenv("MAX_AMPLIFY_DEPTH", "6"))
    sample_value_max_chars: int = int(os.getenv("SAMPLE_VALUE_MAX_CHARS", "40"))


settings = Settings()
