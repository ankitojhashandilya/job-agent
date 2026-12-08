import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import config
import llm_client

SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setattr(config.settings, "llm_provider", "openai")
    monkeypatch.setattr(config.settings, "openai_api_key", "fictional-test-key")
    monkeypatch.setattr(config.settings, "openai_retries", 3)
    client = MagicMock()
    client.responses.create.return_value = SimpleNamespace(
        status="completed",
        output_text='{"ok":true}',
        usage=SimpleNamespace(
            input_tokens=10, output_tokens=5, input_tokens_details=SimpleNamespace(cached_tokens=3)
        ),
    )
    monkeypatch.setattr(llm_client, "_client", lambda: client)
    monkeypatch.setattr(llm_client.time, "sleep", MagicMock())
    return client


def test_strict_schema_stable_prefix_and_budget_accounting(cloud):
    budget = llm_client.RunBudget(3, 100000)
    with llm_client.api_budget(budget):
        result = llm_client.generate_json("Changing job", schema=SCHEMA, prefix="Stable profile")
    assert result == {"ok": True}
    payload = cloud.responses.create.call_args.kwargs
    assert payload["input"][0]["role"] == "developer"
    assert payload["input"][1]["content"] == "Stable profile"
    assert payload["text"]["format"]["strict"]
    assert payload["store"] is False
    assert "fictional-test-key" not in json.dumps(payload)
    assert budget.snapshot()["input_tokens"] == 10
    assert budget.snapshot()["output_tokens"] == 5
    assert budget.snapshot()["cached_tokens"] == 3


@pytest.mark.parametrize("status,text", [("incomplete", '{"ok":true}'), ("completed", "")])
def test_incomplete_and_refused_answers_are_not_accepted(cloud, status, text):
    cloud.responses.create.return_value.status = status
    cloud.responses.create.return_value.output_text = text
    with pytest.raises(llm_client.LLMError):
        llm_client.generate_json("test", schema=SCHEMA)
    assert cloud.responses.create.call_count == 1


def test_transient_failure_retries_and_counts_every_attempt(cloud):
    error = RuntimeError("private server details")
    error.status_code = 503
    success = cloud.responses.create.return_value
    cloud.responses.create.side_effect = [error, success]
    budget = llm_client.RunBudget(3, 100000)
    with llm_client.api_budget(budget):
        assert llm_client.generate_json("test", schema=SCHEMA) == {"ok": True}
    assert budget.requests == 2


@pytest.mark.parametrize("status,body", [(401, {}), (429, {"code": "insufficient_quota"})])
def test_auth_and_credit_errors_fail_fast_and_do_not_log_secrets(cloud, status, body):
    error = RuntimeError("fictional-test-key private request body")
    error.status_code, error.body = status, body
    cloud.responses.create.side_effect = error
    with pytest.raises(llm_client.LLMError) as caught:
        llm_client.generate_json("test", schema=SCHEMA)
    assert caught.value.fatal
    assert "fictional-test-key" not in str(caught.value)
    assert cloud.responses.create.call_count == 1


def test_budget_prevents_network_call_when_exhausted(cloud):
    with llm_client.api_budget(llm_client.RunBudget(0, 100000)):
        with pytest.raises(llm_client.BudgetExceeded):
            llm_client.generate_json("test", schema=SCHEMA)
    cloud.responses.create.assert_not_called()


def test_ollama_mode_still_uses_the_existing_client(monkeypatch):
    import ollama_client

    monkeypatch.setattr(config.settings, "llm_provider", "ollama")
    generate = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(ollama_client, "generate_json", generate)
    assert llm_client.generate_json("original prompt") == {"ok": True}
    generate.assert_called_once_with("original prompt")


def test_secret_is_not_in_settings_representation():
    assert "fictional-secret" not in repr(config.Settings(openai_api_key="fictional-secret"))


def test_project_api_key_takes_precedence_without_changing_other_env_precedence(monkeypatch):
    monkeypatch.setattr(
        config, "_project_env", {"OPENAI_API_KEY": "local-key", "JOB_AGENT_LLM_PROVIDER": "openai"}
    )
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-global-key")
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")
    settings = config.Settings.from_env()
    assert settings.openai_api_key == "local-key"
    assert settings.llm_provider == "ollama"
