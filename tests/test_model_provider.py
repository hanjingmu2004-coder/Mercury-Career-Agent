import json

import httpx
from mercury.execution.config import Settings
from mercury.services.models.adapter import ModelAdapter


def test_deepseek_default_uses_dedicated_key_and_official_endpoint(monkeypatch):
    monkeypatch.delenv("MERCURY_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("MERCURY_LLM_MODEL", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("MERCURY_LLM_API_KEY", "compatible-key")
    assert not Settings.from_env().model_configured
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    monkeypatch.setenv("MERCURY_LLM_URL", "https://example.com")
    settings = Settings.from_env()
    assert settings.model_configured and settings.llm_provider == "deepseek"
    assert settings.llm_model == "deepseek-flash"
    assert settings.llm_url == "https://api.deepseek.com/chat/completions"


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


def test_deepseek_retries_empty_content_once(monkeypatch):
    original = httpx.Client
    payloads = []

    def handler(request):
        payloads.append(json.loads(request.content))
        content = "\n\n" if len(payloads) == 1 else "Recovered"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    settings = Settings(llm_provider="deepseek", llm_key="test")
    assert ModelAdapter(settings).complete([{"role": "user", "content": "Hello"}]) == "Recovered"
    assert "thinking" not in payloads[0]
    assert payloads[1]["thinking"] == {"type": "disabled"}


def test_deepseek_recovers_truncated_tool_output_without_thinking(monkeypatch):
    original = httpx.Client
    payloads = []

    def handler(request):
        payloads.append(json.loads(request.content))
        choice = (
            {"finish_reason": "length", "message": {"content": 'Preparing.\n{"tool":"create_file"'}}
            if len(payloads) == 1 else {"finish_reason": "stop", "message": {"content": "Recovered"}}
        )
        return httpx.Response(200, json={"choices": [choice]})

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    settings = Settings(llm_provider="deepseek", llm_key="test")
    assert ModelAdapter(settings).complete([{"role": "user", "content": "Hello"}]) == "Recovered"
    assert payloads[1]["thinking"] == {"type": "disabled"}


def test_ollama_retries_empty_stream_as_one_non_streaming_request(monkeypatch):
    original = httpx.Client
    streams = []

    def handler(request):
        streams.append(json.loads(request.content)["stream"])
        if streams[-1]:
            return httpx.Response(
                200, headers={"Content-Type": "application/x-ndjson"},
                text='{"message":{"content":"  "},"done":true}\n',
            )
        return httpx.Response(200, json={"message": {"content": "Recovered"}, "done": True})

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    settings = Settings(llm_provider="ollama")
    assert ModelAdapter(settings).complete([{"role": "user", "content": "Hello"}], lambda _: None) == "Recovered"
    assert streams == [True, False]


def test_compatible_mode_without_api_key_does_not_call_provider(monkeypatch):
    def unexpected_client(**kwargs):
        raise AssertionError("Unconfigured provider must not create an HTTP client")

    monkeypatch.setattr(httpx, "Client", unexpected_client)
    assert ModelAdapter(Settings(llm_provider="compatible")).complete([]) is None
