"""Environment configuration for the coding agent."""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    llm_key: str = ""
    llm_provider: str = "compatible"
    llm_url: str = "https://api.openai.com/v1/chat/completions"
    llm_model: str = "gpt-4o-mini"
    context_window: int = 32768
    output_tokens: int = 3500
    context_margin: int = 1024
    context_tokenizer_path: str = ""
    timeout: float = 25.0
    ollama_url: str = "http://127.0.0.1:11434"

    @property
    def model_configured(self):
        return self.llm_provider == "ollama" or (
            self.llm_provider == "compatible" and bool(self.llm_key)
        )

    @classmethod
    def from_env(cls):
        key = os.getenv("MERCURY_LLM_API_KEY", "")
        provider = os.getenv("MERCURY_LLM_PROVIDER", "compatible" if key else "ollama")
        if provider not in ("ollama", "compatible"):
            raise ValueError("MERCURY_LLM_PROVIDER must be ollama or compatible.")
        local = provider == "ollama"
        return cls(
            llm_key=key,
            llm_provider=provider,
            llm_url=os.getenv("MERCURY_LLM_URL", cls.llm_url),
            llm_model=os.getenv("MERCURY_LLM_MODEL", "qwen3:8b" if local else cls.llm_model),
            context_window=int(
                os.getenv("MERCURY_CONTEXT_WINDOW", 16384 if local else cls.context_window)
            ),
            output_tokens=int(os.getenv("MERCURY_OUTPUT_TOKENS", cls.output_tokens)),
            context_margin=int(os.getenv("MERCURY_CONTEXT_MARGIN", cls.context_margin)),
            timeout=float(os.getenv("MERCURY_LLM_TIMEOUT", 120 if local else cls.timeout)),
            context_tokenizer_path=os.getenv("MERCURY_CONTEXT_TOKENIZER_PATH", ""),
            ollama_url=os.getenv("MERCURY_OLLAMA_URL", cls.ollama_url),
        )
