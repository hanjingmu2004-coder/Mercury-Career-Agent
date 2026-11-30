import pytest

from mercury.context.budget import TokenBudget
from mercury.execution.config import Settings
from mercury.execution.runtime import HarnessError
from mercury.services.models.adapter import ModelAdapter


def test_model_budget_fails_closed_before_provider(monkeypatch):
    cfg = Settings(llm_key="synthetic", context_window=4096, output_tokens=512, context_margin=256)
    adapter = ModelAdapter(cfg)

    def forbidden(*args, **kwargs):
        raise AssertionError("Provider must not be called for oversized required input")

    monkeypatch.setattr("mercury.services.models.adapter.httpx.Client", forbidden)
    with pytest.raises(HarnessError) as error:
        adapter.complete(
            [
                {"role": "system", "content": "Inspect the workspace before making changes."},
                {"role": "user", "content": "X" * 8000},
            ]
        )
    assert error.value.status == 413


def test_explicit_local_tokenizer(tmp_path):
    tokenizers = pytest.importorskip("tokenizers")
    tokenizer = tokenizers.Tokenizer(
        tokenizers.models.WordLevel({"[UNK]": 0, "Python": 1}, unk_token="[UNK]")
    )
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    budget = TokenBudget(Settings(context_tokenizer_path=str(path)))
    assert budget.method == "local-tokenizer" and budget.counter("Python Python") == 2
