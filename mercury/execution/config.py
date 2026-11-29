"""Central environment configuration and stable project paths."""

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    database: Path = ROOT / "data" / "mercury.sqlite3"
    llm_key: str = ""
    llm_provider: str = "compatible"
    llm_url: str = "https://api.openai.com/v1/chat/completions"
    llm_model: str = "gpt-4o-mini"
    context_window: int = 32768
    output_tokens: int = 3500
    context_margin: int = 1024
    context_tokenizer_path: str = ""
    job_url: str = ""
    job_key: str = ""
    secure_cookie: bool = False
    max_steps: int = 5
    timeout: float = 25.0
    memory_backend: str = "mem0"
    memory_embed_model: str = "bge-m3:latest"
    memory_embed_dim: int = 1024
    memory_llm_model: str = "qwen3:8b"
    ollama_url: str = "http://127.0.0.1:11434"
    memory_index_batch: int = 12
    web_search_key: str = ""
    web_search_provider: str = "openai"
    openai_web_key: str = ""
    openai_web_model: str = "gpt-5-mini"
    web_search_url: str = "https://api.search.brave.com/res/v1/web/search"
    web_hosts: tuple[str, ...] = (
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
        "jobs.ashbyhq.com",
    )
    browser_enabled: bool = False

    @property
    def model_configured(self):
        return self.llm_provider == "ollama" or (
            self.llm_provider == "compatible" and bool(self.llm_key)
        )

    @property
    def web_search_configured(self):
        return (
            bool(self.openai_web_key)
            if self.web_search_provider == "openai"
            else (self.web_search_provider == "brave" and bool(self.web_search_key))
        )

    @classmethod
    def from_env(cls):
        provider = os.getenv(
            "MERCURY_LLM_PROVIDER", "compatible" if os.getenv("MERCURY_LLM_API_KEY") else "ollama"
        )
        if provider not in ("ollama", "compatible", "template"):
            raise ValueError("Invalid MERCURY_LLM_PROVIDER")
        return cls(
            database=Path(os.getenv("MERCURY_DB", str(cls.database))),
            llm_key=os.getenv("MERCURY_LLM_API_KEY", ""),
            llm_provider=provider,
            llm_url=os.getenv("MERCURY_LLM_URL", cls.llm_url),
            llm_model=os.getenv(
                "MERCURY_LLM_MODEL", "qwen3:8b" if provider == "ollama" else cls.llm_model
            ),
            context_window=int(
                os.getenv(
                    "MERCURY_CONTEXT_WINDOW",
                    "16384" if provider == "ollama" else str(cls.context_window),
                )
            ),
            output_tokens=int(os.getenv("MERCURY_OUTPUT_TOKENS", str(cls.output_tokens))),
            context_margin=int(os.getenv("MERCURY_CONTEXT_MARGIN", str(cls.context_margin))),
            timeout=float(
                os.getenv("MERCURY_LLM_TIMEOUT", "120" if provider == "ollama" else "25")
            ),
            context_tokenizer_path=os.getenv("MERCURY_CONTEXT_TOKENIZER_PATH", ""),
            job_url=os.getenv("MERCURY_JOB_SEARCH_URL", ""),
            job_key=os.getenv("MERCURY_JOB_SEARCH_KEY", ""),
            secure_cookie=os.getenv("COOKIE_SECURE") == "true",
            memory_backend=os.getenv("MERCURY_MEMORY_BACKEND", "mem0"),
            memory_embed_model=os.getenv("MERCURY_MEMORY_EMBED_MODEL", cls.memory_embed_model),
            memory_embed_dim=int(os.getenv("MERCURY_MEMORY_EMBED_DIM", "1024")),
            memory_llm_model=os.getenv("MERCURY_MEMORY_LLM_MODEL", cls.memory_llm_model),
            ollama_url=os.getenv("MERCURY_OLLAMA_URL", cls.ollama_url),
            web_search_key=os.getenv("MERCURY_WEB_SEARCH_KEY", ""),
            web_search_provider=os.getenv("MERCURY_WEB_SEARCH_PROVIDER", "openai"),
            openai_web_key=os.getenv("MERCURY_OPENAI_WEB_KEY", ""),
            openai_web_model=os.getenv("MERCURY_OPENAI_WEB_MODEL", cls.openai_web_model),
            web_search_url=os.getenv("MERCURY_WEB_SEARCH_URL", cls.web_search_url),
            web_hosts=tuple(
                x.strip().lower()
                for x in os.getenv("MERCURY_WEB_HOSTS", ",".join(cls.web_hosts)).split(",")
                if x.strip()
            ),
            browser_enabled=os.getenv("MERCURY_BROWSER_FILL_ENABLED") == "true",
        )
