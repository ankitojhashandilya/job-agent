from unittest.mock import MagicMock

import pytest

import openai_check
from config import settings
from discovery_state import DiscoveryState
from llm_client import RunBudget
from scripts.update_ai_assistant_discovery import GOAL_COMMAND, patch_agent, patch_server


def test_activation_only_replaces_provider_switches_and_preserves_key():
    original = (
        "# keep comment\nOPENAI_API_KEY=fictional-value\n"
        "JOB_AGENT_LLM_PROVIDER=ollama\nOTHER=value\n"
    )
    result = openai_check.activation_text(original)
    assert "OPENAI_API_KEY=fictional-value" in result and "OTHER=value" in result
    assert "JOB_AGENT_LLM_PROVIDER=openai" in result and "JOB_AGENT_QUEUED_DISCOVERY=true" in result
    assert openai_check.activation_text(result) == result


def test_connection_check_uses_only_fictional_data_and_validates_result(monkeypatch):
    generate = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(openai_check, "generate_json", generate)
    openai_check.check_access()
    assert settings.llm_provider == "openai"
    assert "fictional" in generate.call_args.args[0]
    generate.return_value = {"ok": False}
    with pytest.raises(RuntimeError):
        openai_check.check_access()


def test_failed_connection_check_cannot_write_activation(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("JOB_AGENT_LLM_PROVIDER=ollama")
    monkeypatch.setattr(openai_check, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr("sys.argv", ["openai_check.py", "--activate"])
    monkeypatch.setattr(
        openai_check, "check_access", MagicMock(side_effect=RuntimeError("Unavailable"))
    )
    with pytest.raises(RuntimeError):
        openai_check.main()
    assert path.read_text() == "JOB_AGENT_LLM_PROVIDER=ollama"


def test_durable_usage_reservations_cannot_regress():
    store = DiscoveryState()
    run_id, _ = store.begin("fictional")
    budget = RunBudget(5, 500)
    budget.on_reserve = lambda usage: store.finish(run_id, "running", usage)
    budget.reserve(100)
    budget.reserve(150)
    # Simulate a writer finishing with an earlier snapshot.
    store.finish(run_id, "interrupted", {"requests": 1, "reserved_tokens": 100})
    usage = store.report(run_id)["usage"]
    assert usage["requests"] == 2 and usage["reserved_tokens"] == 250


def test_assistant_integration_is_guarded_and_idempotent():
    original = (
        "def dashboard(root):\n    return {\n"
        '        "discovery_entry_point": "discovery.py",\n    }\n'
        "def command(command, command_text, python):\n    direct_commands = {}\n"
    )
    agent = patch_agent(original)
    assert patch_agent(agent) == agent
    server = patch_server(
        'HTML = """\n        <div><strong>Enhanced job agent</strong></div>\n"""\n'
    )
    assert patch_server(server) == server
    with pytest.raises(RuntimeError, match="no file was changed"):
        patch_agent("unsupported")
    with pytest.raises(RuntimeError, match="no file was changed"):
        patch_server("unsupported")


def test_assistant_goal_is_passed_as_one_argument_without_execution():
    namespace = {}
    exec(
        "def resolve(command, command_text, python):\n" + GOAL_COMMAND + "    return None\n",
        namespace,
    )
    goal = 'Data engineer & echo "fictional"'
    result = namespace["resolve"](
        "discover jobs: " + goal.lower(), "discover jobs: " + goal, "python"
    )
    assert result[0] == ["python", ".\\discovery.py", "--goal", goal]
    assert result[1] is None
