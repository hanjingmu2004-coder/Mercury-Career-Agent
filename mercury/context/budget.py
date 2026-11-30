"""Model input budget with a conservative offline fallback counter."""

from mercury.execution.runtime import HarnessError
from pathlib import Path


class TokenBudget:
    def __init__(self, settings, counter=None):
        self.window = settings.context_window
        self.output = settings.output_tokens
        self.margin = settings.context_margin
        self.limit = self.window - self.output - self.margin
        if self.output < 1 or self.margin < 0 or self.limit < 1024:
            raise HarnessError("Invalid model context budget configuration.", 503)
        # No tokenizer download or provider request. UTF-8 byte count is deliberately conservative
        # for common byte-based tokenizers, with explicit framing and safety reserves.
        if counter:
            self.counter = counter
            self.method = "custom-tokenizer"
        elif settings.context_tokenizer_path:
            try:
                from tokenizers import Tokenizer

                path = Path(settings.context_tokenizer_path).resolve(strict=True)
                if not path.is_file():
                    raise ValueError("Tokenizer path is not a file")
                tokenizer = Tokenizer.from_file(str(path))
                self.counter = lambda text: len(
                    tokenizer.encode(text, add_special_tokens=False).ids
                )
                self.method = "local-tokenizer"
            except Exception as exc:
                raise HarnessError("Configured local tokenizer could not be loaded.", 503) from exc
        else:
            self.counter = lambda text: len(text.encode("utf-8"))
            self.method = "utf8-byte-conservative"

    def count(self, messages):
        return 8 + sum(self.message_cost(message) for message in messages)

    def message_cost(self, message):
        return 8 + self.counter(message["role"]) + self.counter(message["content"])

    def enforce(self, messages):
        count = self.count(messages)
        if count > self.limit:
            raise HarnessError(
                "Required model input exceeds the configured context budget. Narrow the task or increase the verified model window.",
                413,
            )
        return count
