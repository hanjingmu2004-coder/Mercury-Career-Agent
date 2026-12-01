"""Shared Ollama and Chat Completions model adapter."""

import json
from urllib.parse import urlsplit

import httpx

from mercury.context.budget import TokenBudget
from mercury.execution.runtime import HarnessError, IncompleteModelResponse, ModelContextLimit, ModelOutputLimit
from mercury.tools.contracts import DSML_OPEN, TOOL_OBJECT_LINE


class ModelAdapter:
    def __init__(self, settings):
        self.settings = settings
        self.budget = TokenBudget(settings)

    def complete(self, messages, on_delta=None):
        if not self.settings.model_configured:
            return None
        self.budget.enforce(messages)
        deepseek = self.settings.llm_provider == "deepseek"
        compacted = False
        try:
            content = self.request_completion(messages, on_delta)
        except ModelOutputLimit:
            if not deepseek:
                raise
            content = self.request_completion(messages, None, compact=True)
            compacted = True
        if not content and not compacted and (on_delta is not None or deepseek):
            content = self.request_completion(
                messages, None, compact=deepseek
            )
        if not content:
            raise HarnessError("Model returned no usable answer. Retry or narrow the task.", 502)
        return self.check_length(content)

    def repair_tool_request(self, messages):
        """Request a complete action without streaming partial tool text."""
        if self.settings.llm_provider != "deepseek":
            return self.complete(messages)
        self.budget.enforce(messages)
        return self.request_completion(messages, None, compact=True, json_only=True)

    def request_completion(self, messages, on_delta, *, compact=False, json_only=False):
        ollama = self.settings.llm_provider == "ollama"
        try:
            url, headers, payload = self.request(messages, ollama, on_delta is not None)
            if compact:
                payload["thinking"] = {"type": "disabled"}
            if json_only:
                payload["response_format"] = {"type": "json_object"}
            with httpx.Client(
                timeout=self.settings.timeout, follow_redirects=False, trust_env=False
            ) as client:
                if on_delta is None:
                    response = client.post(url, headers=headers, json=payload)
                    self.check_http_status(response)
                    content = self.read_reply(response.json(), ollama)
                else:
                    with client.stream("POST", url, headers=headers, json=payload) as response:
                        self.check_http_status(response)
                        if "application/json" in response.headers.get("content-type", ""):
                            response.read()
                            content = self.read_reply(response.json(), ollama)
                        else:
                            content = self.read_stream(response, ollama, on_delta)
        except httpx.TimeoutException as exc:
            raise HarnessError(
                "Model inference timed out. Check provider availability or increase MERCURY_LLM_TIMEOUT.",
                504,
            ) from exc
        except (httpx.ReadError, httpx.RemoteProtocolError) as exc:
            raise IncompleteModelResponse("Model connection closed before completion.") from exc
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            AttributeError,
        ) as exc:
            raise HarnessError(
                "Model service request failed. Check the configured endpoint and model.", 502
            ) from exc
        return content.strip() if isinstance(content, str) else ""

    @staticmethod
    def check_http_status(response):
        if response.status_code == 413:
            raise ModelContextLimit("The model rejected the input context size.")
        if response.status_code in {400, 422}:
            body = (response.content[:4096] if response.is_stream_consumed else
                    next(response.iter_bytes(chunk_size=4096), b"")).lower()
            if any(term in body for term in (
                b"context_length_exceeded", b"maximum context length",
                b"context window", b"prompt is too long", b"input is too long",
            )):
                raise ModelContextLimit("The model rejected the input context size.")
        response.raise_for_status()

    @staticmethod
    def check_length(text, limited=False):
        content = text.strip()
        if (limited or len(content) > 30000) and (
            content.startswith(("{", "`")) or DSML_OPEN in content or TOOL_OBJECT_LINE.search(content)
        ):
            raise ModelOutputLimit("Model tool response exceeded its output limit.")
        return content[:30000]

    @classmethod
    def read_reply(cls, data, ollama):
        if ollama:
            if data.get("done") is False:
                raise IncompleteModelResponse("Model reply ended before completion.")
            content = data["message"]["content"]
            limited = data.get("done_reason") == "length"
        else:
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if choice.get("finish_reason") == "content_filter":
                raise IncompleteModelResponse("Model output was stopped by the provider filter.")
            limited = choice.get("finish_reason") == "length"
        return cls.check_length(content, limited) if isinstance(content, str) else content

    def request(self, messages, ollama, stream):
        payload = {"model": self.settings.llm_model, "messages": messages, "stream": stream}
        if not ollama:
            payload["max_tokens"] = self.budget.output
            return (
                self.settings.llm_url,
                {"Authorization": f"Bearer {self.settings.llm_key}"},
                payload,
            )

        endpoint = urlsplit(self.settings.ollama_url)
        if (
            endpoint.scheme != "http"
            or endpoint.hostname not in ("127.0.0.1", "localhost", "::1")
            or endpoint.username
            or endpoint.password
        ):
            raise HarnessError("Local Ollama must use a loopback HTTP endpoint.", 503)
        payload["think"] = False
        payload["options"] = {"num_ctx": self.budget.window, "num_predict": self.budget.output}
        return self.settings.ollama_url.rstrip("/") + "/api/chat", {}, payload

    @classmethod
    def read_stream(cls, response, ollama, on_delta):
        text = ""
        finished = False
        limited = False
        for line in response.iter_lines():
            if not line or (not ollama and not line.startswith("data:")):
                continue
            payload = line if ollama else line[5:].strip()
            if payload == "[DONE]":
                finished = True
                break
            data = json.loads(payload)
            if data.get("error"):
                raise IncompleteModelResponse("The model reported a streaming error.")
            if ollama:
                delta = data.get("message", {}).get("content")
                finished = data.get("done") is True
                limited |= data.get("done_reason") == "length"
            else:
                choices = data.get("choices", [])
                if not choices:
                    continue
                delta = choices[0].get("delta", {}).get("content")
                finished = choices[0].get("finish_reason") is not None
                if choices[0].get("finish_reason") == "content_filter":
                    raise IncompleteModelResponse("Model output was stopped by the provider filter.")
                limited |= choices[0].get("finish_reason") == "length"
            if delta:
                remaining = delta[: 30000 - len(text)]
                limited |= len(delta) > len(remaining)
                if remaining:
                    text += remaining
                    on_delta(remaining)
            if finished:
                break
        if not finished:
            raise IncompleteModelResponse("Model stream ended before completion.")
        return cls.check_length(text, limited)
