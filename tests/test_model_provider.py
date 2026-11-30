import httpx
from mercury.execution.config import Settings
from mercury.tooling.model import ModelAdapter


def test_ollama_native_without_api_key(monkeypatch):
    original = httpx.Client
    seen = []

    def handler(req):
        import json

        seen.append(json.loads(req.content))
        assert str(req.url) == "http://127.0.0.1:11434/api/chat"
        assert "authorization" not in req.headers
        return httpx.Response(200, json={"message": {"content": "Hello"}})

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    cfg = Settings(llm_provider="ollama", llm_model="qwen3:8b")
    assert ModelAdapter(cfg).complete([{"role": "user", "content": "Hello"}]) == "Hello"
    assert seen[0]["think"] is False and seen[0]["options"]["num_ctx"] == cfg.context_window


def test_compatible_mode_without_api_key_does_not_call_provider(monkeypatch):
    def unexpected_client(**kwargs):
        raise AssertionError("Unconfigured provider must not create an HTTP client")

    monkeypatch.setattr(httpx, "Client", unexpected_client)
    assert ModelAdapter(Settings(llm_provider="compatible")).complete([]) is None
