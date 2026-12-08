import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

from agent.agent import run_agent
from agent.execute import BrowserAction, BrowserCommand, ExecutionResult
from agent.experience import Experience, action_key, outcome
from agent.types import Button, FormField, PageSnapshot, TaskInfo
from application_runs import append_run, load_runs
from discovery_cache import DiscoveryCache


def snapshot(value="", url="https://boards.greenhouse.io/acme/jobs/123"):
    return PageSnapshot(
        url,
        "Apply",
        "boards.greenhouse.io",
        "application_form",
        fields=[FormField("field:email", "email", "Email", value, required=True)],
        buttons=[Button("button:submit", "Submit application")],
    )


def test_archive_preserves_versions_and_reuses_exact_analysis_after_expiry():
    cache = DiscoveryCache()
    cache.put("analysis-v1", "same-input", {"reason": "First version"})
    cache.put("analysis-v1", "same-input", {"reason": "Second version"})
    with cache._connect() as connection:
        connection.execute("UPDATE entries SET updated=?", (time.time() - 90 * 86400,))
    assert cache.get("analysis-v1", "same-input", 7 * 86400) is None
    assert cache.get("analysis-v1", "same-input", None) == {"reason": "Second version"}
    assert cache.get("analysis-v1", "changed-input", None) is None
    assert cache.stats()["analysis-v1"] == {"versions": 2, "reuses": 1}
    with cache._connect() as connection:
        connection.execute("DELETE FROM entries")
    assert cache.get("analysis-v1", "same-input", None) == {"reason": "Second version"}


def test_description_archiving_does_not_extend_freshness():
    cache = DiscoveryCache()
    cache.put("linkedin-details-v1", "url", {"description": "Original"})
    with cache._connect() as connection:
        connection.execute("UPDATE entries SET updated=?", (time.time() - 8 * 3600,))
    assert cache.get("linkedin-details-v1", "url", 6 * 3600) is None
    assert cache.stats()["linkedin-details-v1"]["versions"] == 1


def test_legacy_cache_is_imported_on_reuse():
    cache = DiscoveryCache()
    with cache._connect() as connection:
        connection.execute(
            "INSERT INTO entries VALUES(?,?,?,?)",
            ("analysis-v1", "old", time.time(), '{"reason":"old"}'),
        )
    assert cache.get("analysis-v1", "old", None) == {"reason": "old"}
    assert cache.stats()["analysis-v1"]["versions"] == 1


def test_experience_changes_strategy_order_using_verified_results():
    store = Experience()
    assert store.choose("pattern", set()) == "direct"
    store.record("pattern", "direct", "failure")
    assert store.choose("pattern", set()) == "wait"
    store.record("pattern", "wait", "success")
    assert Experience().choose("pattern", set()) == "wait"
    assert store.choose("pattern", {"direct", "wait"}) == "scroll"
    assert store.choose("pattern", {"direct", "wait", "scroll"}) is None


def test_pattern_identity_excludes_answers_and_scopes_layout_and_site():
    command = BrowserCommand(BrowserAction.FILL_FIELD, "field:email", "private@example.test")
    key = action_key(snapshot(), command)
    assert key == action_key(
        snapshot("other@example.test", "https://boards.greenhouse.io/acme/jobs/456"), command
    )
    assert key != action_key(snapshot(url="https://boards.greenhouse.io/other/jobs/456"), command)
    assert key != action_key(snapshot(url="https://acme.myworkdayjobs.com/jobs/456"), command)
    assert (
        action_key(snapshot(), BrowserCommand(BrowserAction.CLICK_BUTTON, "button:submit")) is None
    )


def test_outcomes_require_observed_valid_value_not_just_successful_execution():
    cmd = BrowserCommand(BrowserAction.FILL_FIELD, "field:email", "known@example.test")
    assert outcome(snapshot(), snapshot(), cmd, True, True) == "failure"
    assert outcome(snapshot(), snapshot(cmd.value), cmd, True, False) == "unknown"
    assert outcome(snapshot(), snapshot(cmd.value), cmd, True, True) == "success"
    invalid = snapshot(cmd.value)
    invalid.fields[0].invalid = True
    assert outcome(snapshot(), invalid, cmd, True, True) == "failure"


def test_production_agent_learns_a_recovery_and_reuses_it_next_application(monkeypatch):
    current = {"value": "", "fail_direct": True}
    calls = []

    class Executor:
        def __init__(self, page):
            pass

        def execute(self, command):
            calls.append(command.action)
            successful = True
            if command.action == BrowserAction.FILL_FIELD:
                if current["fail_direct"]:
                    current["fail_direct"] = False
                    successful = False
                else:
                    current["value"] = command.value
            return ExecutionResult(successful, command.action.value, command.target, "", 0)

    monkeypatch.setattr("agent.agent.Executor", Executor)
    monkeypatch.setattr("agent.agent.observe_page", lambda page: snapshot(current["value"]))
    monkeypatch.setattr("agent.agent.time.sleep", lambda seconds: None)
    task = TaskInfo("", {"email": "private@example.test"})
    assert run_agent(MagicMock(), task).status == "REVIEW_READY_CANDIDATE"
    assert calls == [BrowserAction.FILL_FIELD, BrowserAction.WAIT, BrowserAction.FILL_FIELD]
    current["value"] = ""
    calls.clear()
    assert run_agent(MagicMock(), task).status == "REVIEW_READY_CANDIDATE"
    assert calls == [BrowserAction.WAIT, BrowserAction.FILL_FIELD]
    assert Experience().stats()["outcomes"] == {"failure": 1, "success": 2}
    import agent.experience

    with sqlite3.connect(agent.experience.EXPERIENCE_PATH) as connection:
        saved = json.dumps(connection.execute("SELECT * FROM events").fetchall())
    assert "private@example.test" not in saved and "Email" not in saved


def test_recovery_reobserves_and_stops_if_login_appears(monkeypatch):
    command = BrowserCommand(BrowserAction.FILL_FIELD, "field:email", "known@example.test")
    Experience().record(action_key(snapshot(), command), "wait", "success")
    state = {"login": False}
    executor = MagicMock()

    def execute(cmd):
        assert cmd.action == BrowserAction.WAIT
        state["login"] = True
        return ExecutionResult(True, "wait", None, "", 0)

    executor.execute.side_effect = execute
    monkeypatch.setattr("agent.agent.Executor", lambda page: executor)

    def observe(page):
        if state["login"]:
            return PageSnapshot(
                "https://boards.greenhouse.io/acme/jobs/123",
                "Login",
                "boards.greenhouse.io",
                "login_required",
            )
        return snapshot()

    monkeypatch.setattr("agent.agent.observe_page", observe)
    assert (
        run_agent(MagicMock(), TaskInfo("", {"email": "known@example.test"})).status
        == "LOGIN_REQUIRED"
    )
    assert executor.execute.call_count == 1


def test_application_attempts_are_atomic_under_concurrent_appends(tmp_path):
    path = tmp_path / "runs.json"
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda n: append_run({"attempt": n}, path), range(12)))
    assert len(load_runs(path)) == 12
