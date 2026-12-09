"""运行配置。所有外部依赖都走环境变量，缺省值仅用于本地一条命令起全套。"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

DEFAULT_DATABASE_URL = "postgresql://mmem:mmem@localhost:5433/mmem"


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
    embed_dim: int = int(os.getenv("MMEM_EMBED_DIM", "1024"))
    llm_base_url: str | None = os.getenv("MMEM_LLM_BASE_URL")
    llm_api_key: str | None = os.getenv("MMEM_LLM_API_KEY")
    llm_model: str = os.getenv("MMEM_LLM_MODEL", "gpt-4o-mini")


settings = Settings()
