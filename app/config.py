import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    ollama_host: str = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
    db_path: str = os.getenv("DB_PATH", "data/demo.db")
    access_config: str = os.getenv("ACCESS_CONFIG", "config/access.yaml")
    max_rows: int = int(os.getenv("MAX_ROWS", "200"))
    query_timeout: float = float(os.getenv("QUERY_TIMEOUT_SECONDS", "5"))
    audit_log: str = os.getenv("AUDIT_LOG", "logs/audit.jsonl")


settings = Settings()
