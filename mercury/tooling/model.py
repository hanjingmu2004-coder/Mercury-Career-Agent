"""Shared Ollama and Chat Completions model adapter."""

import json
from urllib.parse import urlsplit

import httpx

from mercury.context.budget import TokenBudget
from mercury.execution.runtime import HarnessError, IncompleteModelResponse


class ModelAdapter:
    def __init__(self, settings):
        self.settings = settings
        self.budget = TokenBudget(settings)

    def complete(self, messages, on_delta=None):
        if not self.settings.model_configured:
            return None
        self.budget.enforce(messages)
        ollama = self.settings.llm_provider == "ollama"
        try:
            url, headers, payload = self.request(messages, ollama, on_delta is not None)
            with httpx.Client(
                timeout=self.settings.timeout, follow_redirects=False, trust_env=False
            ) as client:
                if on_delta is None:
                    response = client.post(url, headers=headers, json=payload)
                    response.raise_for_status()
                    content = self.read_reply(response.json(), ollama)
                else:
                    with client.stream("POST", url, headers=headers, json=payload) as response:
                        response.raise_for_status()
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
        if not isinstance(content, str) or not content.strip():
            raise HarnessError("Empty generated output.", 502)
        return self.check_length(content)

    @staticmethod
    def check_length(text, limited=False):
        content = text.strip()
        if (limited or len(content) > 30000) and content.startswith(("{", "`")):
            raise IncompleteModelResponse("Model tool response exceeded its output limit.")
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
            limited = choice.get("finish_reason") in ("length", "content_filter")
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
                limited |= choices[0].get("finish_reason") in ("length", "content_filter")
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
