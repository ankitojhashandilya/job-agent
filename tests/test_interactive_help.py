import time
from unittest.mock import MagicMock

import pytest

import agent.assistance
import apply_top_jobs
from agent.agent import AgentResult
from agent.assistance import Assistance, question_key
from agent.execute import BrowserAction
from agent.planner import RuleBasedPlanner
from agent.types import FormField, PageSnapshot, TaskInfo
from help_store import HelpStore
from scripts.update_ai_assistant_help import patch_agent, patch_server


def snapshot(label="Notice period", value="", options=None):
    return PageSnapshot(
        "https://boards.greenhouse.io/acme/jobs/123",
        "Application",
        "boards.greenhouse.io",
        "application_form",
        fields=[
            FormField(
                "field:question",
                "select" if options else "text",
                label,
                value,
                required=True,
                options=options or [],
            )
        ],
    )


def question(**changes):
    return {"kind": "blocked", "can_answer": True, "can_remember": True, "choices": [], **changes}


def test_replies_are_consumed_once_and_removed_from_pending(tmp_path):
    store = HelpStore(tmp_path / "help.sqlite3")
    request = store.create("session", question())
    assert store.consume(request) is None
    store.reply(request, {"action": "answer", "answer": "30 days", "remember": "employer"})
    assert store.pending() == []
    assert store.consume(request) == {
        "action": "answer",
        "answer": "30 days",
        "remember": "employer",
    }
    assert store.consume(request) == {"action": "skip"}
    with store.connect() as connection:
        assert connection.execute("SELECT response FROM requests").fetchone()[0] is None
    with pytest.raises(ValueError):
        store.reply(request, {"action": "answer", "answer": "different"})


@pytest.mark.parametrize(
    "payload, data",
    [
        ({"action": "submit"}, question()),
        ({"action": "approve"}, question()),
        ({"action": "answer", "answer": ""}, question()),
        ({"action": "answer", "answer": "Other"}, question(choices=["Yes", "No"])),
        ({"action": "answer", "answer": "Yes", "remember": "all"}, question(can_remember=False)),
        ({"action": "answer", "answer": "secret"}, question(can_answer=False)),
    ],
)
def test_unavailable_actions_and_unapproved_memory_are_rejected(tmp_path, payload, data):
    store = HelpStore(tmp_path / "help.sqlite3")
    request = store.create("session", data)
    with pytest.raises(ValueError):
        store.reply(request, payload)
    assert store.consume(request) is None


def test_expiry_cancellation_and_session_isolation(tmp_path):
    store = HelpStore(tmp_path / "help.sqlite3")
    expired = store.create("one", question(), timeout=-1)
    active = store.create("two", question())
    assert store.pending("one") == []
    assert store.consume(expired) == {"action": "skip"}
    store.cancel("one")
    assert store.consume(active) is None
    store.cancel("two")
    assert store.consume(active) == {"action": "skip"}


def test_answer_memory_is_scoped_and_expires(tmp_path):
    store = HelpStore(tmp_path / "help.sqlite3")
    store.save_answer("q", "*", "global")
    store.save_answer("q", "employer", "specific")
    assert store.lookup("q", "employer") == "specific"
    assert store.lookup("q", "other") == "global"
    assert store.lookup("different", "employer") is None
    with store.connect() as connection:
        connection.execute("UPDATE answers SET updated=?", (time.time() - 31 * 86400,))
    assert store.lookup("q", "employer") is None


@pytest.fixture
def assistance(tmp_path, monkeypatch):
    monkeypatch.setattr(agent.assistance, "PROJECT_DIR", tmp_path)
    monkeypatch.setenv("JOB_AGENT_HELP_ENABLED", "true")
    return Assistance({"company": "Fictional company", "title": "Engineer"})


def test_explicit_answer_is_used_but_saved_only_after_verified_field(assistance, monkeypatch):
    before = snapshot()
    page = MagicMock()
    result = AgentResult("MANUAL_REQUIRED", snapshot=before, active_page=page)
    monkeypatch.setattr(
        assistance,
        "ask",
        lambda *a: {"action": "answer", "answer": "30 days", "remember": "employer"},
    )
    monkeypatch.setattr("agent.observe.observe_page", lambda p: before)
    task = TaskInfo("", {})
    assert assistance.resolve(result, task)
    key = question_key(before.fields[0])
    assert assistance.store.lookup(key, assistance.scope) is None
    command = RuleBasedPlanner(task).plan(before)
    assert command.action == BrowserAction.FILL_FIELD and command.value == "30 days"
    assistance.verified(before, snapshot(value="30 days"), command)
    assert assistance.store.lookup(key, assistance.scope) == "30 days"
    next_task = TaskInfo("", {})
    next_assistance = Assistance(assistance.job)
    monkeypatch.setattr(
        next_assistance,
        "ask",
        MagicMock(side_effect=AssertionError("Should reuse approved answer")),
    )
    assert next_assistance.resolve(result, next_task)
    assert next_task.approved_answers[key] == "30 days"


def test_stale_reply_cannot_fill_a_different_job(assistance, monkeypatch):
    before = snapshot()
    after = snapshot()
    after.url = "https://boards.greenhouse.io/acme/jobs/different"
    monkeypatch.setattr(
        assistance, "ask", lambda *a: {"action": "answer", "answer": "30 days", "remember": "all"}
    )
    monkeypatch.setattr("agent.observe.observe_page", lambda p: after)
    task = TaskInfo("", {})
    assert assistance.resolve(
        AgentResult("MANUAL_REQUIRED", snapshot=before, active_page=MagicMock()), task
    )
    assert task.approved_answers == {} and assistance.proposed == {}


@pytest.mark.parametrize(
    "kind,label",
    [
        ("application_form", "Salary expectation"),
        ("login_required", "Email"),
        ("captcha_detected", "Code"),
    ],
)
def test_sensitive_and_authentication_questions_do_not_create_reusable_answers(
    assistance, kind, label
):
    view = snapshot(label)
    view.page_type = kind

    def respond(_):
        pending = assistance.store.pending()[0]
        assert not pending["can_remember"]
        if kind != "application_form":
            assert not pending["can_answer"]
        assistance.store.reply(pending["id"], {"action": "skip"})

    page = MagicMock()
    page.context.pages = [page]
    page.wait_for_timeout.side_effect = respond
    assert assistance.ask(page, view, "Help needed", "field:question") == {"action": "skip"}


def test_wrapper_keeps_same_page_until_help_resumes_then_closes(tmp_path, monkeypatch):
    page = MagicMock()
    page.url = snapshot().url
    context = MagicMock()
    context.new_page.return_value = page
    monkeypatch.setattr(apply_top_jobs, "SCREENSHOT_DIR", tmp_path)
    first = AgentResult("MANUAL_REQUIRED", snapshot=snapshot(), active_page=page)
    second = AgentResult("MANUAL_REQUIRED", snapshot=snapshot(value="30 days"), active_page=page)
    run = MagicMock(side_effect=[first, second])
    monkeypatch.setattr("agent.agent.run_agent", run)
    helper = MagicMock(enabled=True)

    def resolve(result, task):
        page.close.assert_not_called()
        assert result.active_page is page
        return run.call_count == 1

    helper.resolve.side_effect = resolve
    monkeypatch.setattr(agent.assistance, "Assistance", lambda job: helper)
    record = apply_top_jobs._process_job_browser_agent(
        context, {"url": page.url}, {"candidate": {}}, []
    )
    assert run.call_count == 2 and record["status"] == "manual_required"
    page.close.assert_called_once()


def test_installer_matches_current_supported_files_and_is_idempotent():
    from pathlib import Path

    root = Path("C:/AI/Projects/ai-assistant/src")
    if not root.exists():
        pytest.skip("Local integration is not installed on this machine")
    for file, patch in [
        (root / "agents/job_agent.py", patch_agent),
        (root / "api/server.py", patch_server),
    ]:
        updated = patch(file.read_text(encoding="utf-8"))
        assert patch(updated) == updated
    with pytest.raises(RuntimeError):
        patch_agent("unsupported")
