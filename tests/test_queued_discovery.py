import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import config
import scorer
from core.models import Job
from discovery_state import DiscoveryState, job_key
from llm_client import CURRENT_BUDGET
from queued_discovery import run_queued_discovery


def posting(number=1, **changes):
    return Job(
        title=f"Engineer {number}",
        company="Acme",
        location="Remote",
        url=f"https://example.com/jobs/{number}",
        description="Python pipelines",
        **changes,
    )


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "llm_provider", "openai")
    monkeypatch.setattr(config.settings, "openai_api_key", "fictional-key")
    monkeypatch.setattr(config.settings, "analysis_workers", 3)
    monkeypatch.setattr(scorer, "load_resume_profile", lambda: {"skills": ["Python"]})
    monkeypatch.setattr(scorer, "load_candidate_profile", lambda: {})
    score = MagicMock(return_value={"score": 80, "status": "Apply", "reason": "Fit."})
    monkeypatch.setattr(scorer, "score_job", score)
    history = MagicMock()
    path = tmp_path / "job_results.json"
    engine = MagicMock()
    engine.discover.return_value = []

    def run(limit=5):
        def persist(rows):
            path.write_text(json.dumps(rows), encoding="utf-8")

        return run_queued_discovery(
            keywords=["Engineer"],
            limit=limit,
            engine=engine,
            manager=SimpleNamespace(last_errors={}),
            json_path=path,
            csv_path=tmp_path / "job_results.csv",
            persist=persist,
            history_writer=history,
        )

    return SimpleNamespace(run=run, score=score, history=history, path=path, engine=engine)


def test_browser_producer_continues_while_analysis_is_running(pipeline):
    started, second_read = threading.Event(), threading.Event()
    producer_thread = threading.get_ident()

    def score(job):
        assert threading.get_ident() != producer_thread
        assert CURRENT_BUDGET.get() is not None
        if job["title"] == "Engineer 1":
            started.set()
            assert second_read.wait(5), "Browser reading was blocked by analysis"
        return {"score": 80, "status": "Apply", "reason": "Fit"}

    def discover(**kwargs):
        kwargs["on_job"](posting(1))
        assert started.wait(5)
        second_read.set()
        kwargs["on_job"](posting(2))
        return [posting(1), posting(2)]

    pipeline.score.side_effect = score
    pipeline.engine.discover.side_effect = discover
    assert len(pipeline.run()) == 2
    assert pipeline.score.call_count == 2
    assert DiscoveryState().report()["state"] == "completed"


def test_only_checkpoint_writer_updates_history(pipeline):
    threads = set()
    pipeline.history.side_effect = lambda *args: threads.add(threading.current_thread().name)
    pipeline.engine.discover.return_value = [posting(n) for n in range(5)]
    assert len(pipeline.run()) == 5
    assert threads == {"job-checkpoint-writer"}


def test_limit_and_tracking_deduplication_are_preserved(pipeline):
    one = posting(1)
    duplicate = posting(1)
    duplicate.url += "?utm_source=feed#tracking"
    pipeline.engine.discover.return_value = [one, duplicate, posting(2), posting(3), posting(4)]
    results = pipeline.run(limit=3)
    assert len(results) == 3
    assert pipeline.score.call_count == 3
    assert [x["url"] for x in results] == [posting(n).url for n in (1, 2, 3)]


def test_vacancy_ids_in_query_parameters_are_not_collapsed():
    assert job_key("https://example.com/apply?jobId=1") != job_key(
        "https://example.com/apply?jobId=2"
    )


def test_interrupted_run_recovers_ranked_work_without_rediscovery(pipeline):
    pipeline.path.write_text('[{"url":"https://example.com/previous"}]')

    def interrupt(**kwargs):
        kwargs["on_job"](posting(1))
        raise KeyboardInterrupt()

    pipeline.engine.discover.side_effect = interrupt
    with pytest.raises(KeyboardInterrupt):
        pipeline.run(limit=1)
    assert DiscoveryState().report()["state"] == "interrupted"
    assert len(json.loads(pipeline.path.read_text())) == 2
    pipeline.engine.discover.reset_mock()
    pipeline.engine.discover.side_effect = AssertionError("Completed checkpoint was rediscovered")
    results = pipeline.run(limit=1)
    assert len(results) == 1
    assert pipeline.score.call_count == 1


def test_failed_analysis_does_not_discard_other_results(pipeline):
    def score(job):
        if job["title"] == "Engineer 1":
            raise RuntimeError("Temporary model problem")
        return {"score": 80, "status": "Apply", "reason": "Fit"}

    pipeline.score.side_effect = score
    pipeline.engine.discover.return_value = [posting(1), posting(2)]
    assert len(pipeline.run()) == 1
    assert DiscoveryState().report()["counts"] == {"failed": 1, "ranked": 1}


def test_exhausted_budget_retains_pending_work_and_previous_export(pipeline, monkeypatch):
    monkeypatch.setattr(config.settings, "openai_max_requests", 0)
    pipeline.path.write_text('[{"url":"https://example.com/previous"}]')
    pipeline.engine.discover.return_value = [posting(1)]

    def score(_):
        CURRENT_BUDGET.get().reserve(1)
        return {"score": 80, "status": "Apply", "reason": "Fit"}

    pipeline.score.side_effect = score
    with pytest.raises(RuntimeError, match="pending work"):
        pipeline.run(limit=1)
    assert DiscoveryState().report()["state"] == "budget_exhausted"
    assert DiscoveryState().report()["counts"] == {"queued": 1}
    assert json.loads(pipeline.path.read_text()) == [{"url": "https://example.com/previous"}]
    monkeypatch.setattr(config.settings, "openai_max_requests", 5)
    pipeline.engine.discover.side_effect = AssertionError("Pending description should be recovered")
    assert len(pipeline.run(limit=1)) == 1


def test_worker_state_failure_cannot_deadlock_the_producer(pipeline, monkeypatch):
    original = DiscoveryState.transition

    def transition(self, run_id, key, state, **kwargs):
        if state == "scoring":
            raise RuntimeError("State transition failed")
        return original(self, run_id, key, state, **kwargs)

    monkeypatch.setattr(DiscoveryState, "transition", transition)
    pipeline.engine.discover.return_value = [posting(1)]
    with pytest.raises(RuntimeError, match="No jobs could be analyzed"):
        pipeline.run()


def test_explicit_feedback_can_filter_or_prioritize_without_promoting_a_score(pipeline):
    state = DiscoveryState()
    state.add_feedback(posting(1).url, "reject", "Not interested")
    state.add_feedback(posting(2).url, "shortlist", "Prefer this company")
    pipeline.engine.discover.return_value = [posting(1), posting(2), posting(3)]
    results = pipeline.run()
    assert [row["url"] for row in results] == [posting(2).url, posting(3).url]
    assert pipeline.score.call_count == 2
    assert DiscoveryState().report()["counts"]["filtered"] == 1
