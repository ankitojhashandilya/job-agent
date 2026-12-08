import copy
import json
from unittest.mock import MagicMock

import pytest

import ollama_client
import scorer
from config import settings
from resume_retrieval import retrieve_profile


def large_profile():
    return {
        "skills": ["Python", "SQL", "Kafka"],
        "years_of_experience": 10,
        "experience": [
            {"details": f"Historical project {i}: " + "operational reporting " * 45}
            for i in range(30)
        ]
        + [{"details": "Built Kafka streaming pipelines in Python."}],
    }


def test_short_profiles_are_unchanged():
    profile = {"skills": ["Python"]}
    assert retrieve_profile(profile, {"description": "Python required"}) is profile


def test_retrieval_reduces_input_preserving_skills_and_relevant_exact_evidence():
    profile = large_profile()
    original = copy.deepcopy(profile)
    result = retrieve_profile(profile, {"description": "Kafka streaming pipelines"})
    assert result["core"]["skills"] == profile["skills"]
    assert result["core"]["years_of_experience"] == 10
    assert "Kafka streaming pipelines" in result["relevant_evidence"][0]["text"]
    assert len(json.dumps(result)) < len(json.dumps(profile)) / 3
    assert profile == original
    assert result == retrieve_profile(profile, {"description": "Kafka streaming pipelines"})


def test_unretrieved_changes_still_invalidate_analysis_cache():
    profile = large_profile()
    first = retrieve_profile(profile, {"description": "Kafka streaming"})
    profile["experience"][0]["details"] += " Changed."
    second = retrieve_profile(profile, {"description": "Kafka streaming"})
    assert first["full_profile_digest"] != second["full_profile_digest"]


def test_partial_context_requires_review_and_can_be_disabled(monkeypatch):
    profile = large_profile()
    monkeypatch.setattr(scorer, "load_resume_profile", lambda: profile)
    monkeypatch.setattr(scorer, "load_candidate_profile", lambda: {})
    generate = MagicMock(
        return_value={"matched_skills": ["Kafka"], "missing_skills": [], "reason": "Fit"}
    )
    monkeypatch.setattr(scorer, "generate_json", generate)
    monkeypatch.setattr(scorer, "validate_response", lambda *a: {"score": 90, "status": "Apply"})
    job = {"description": "Kafka streaming pipelines"}
    assert "partial" in scorer.build_prompt(job)
    assert scorer.score_job(job)["status"] == "Review"
    monkeypatch.setattr(settings, "ollama_retrieval", False)
    assert "partial_profile" not in scorer.build_prompt(job)
    assert scorer.score_job(job)["status"] == "Apply"


def test_local_schema_and_timing_metadata_never_log_candidate_data(monkeypatch, tmp_path):
    monkeypatch.setattr(ollama_client, "PROJECT_DIR", tmp_path)
    (tmp_path / "logs").mkdir()
    data = {
        "response": '{"ok":true}',
        "total_duration": 2_000_000_000,
        "load_duration": 1_000_000_000,
        "prompt_eval_count": 30,
        "eval_count": 3,
    }
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(data).encode()
    send = MagicMock(return_value=response)
    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", send)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    assert ollama_client.generate_json("Private fictional profile", schema=schema) == {"ok": True}
    assert json.loads(send.call_args.args[0].data)["format"] == schema
    log = (tmp_path / "logs" / "ollama_metrics.jsonl").read_text()
    assert "Private" not in log and "response" not in log
    assert json.loads(log)["load_seconds"] == 1


def test_token_limited_local_response_is_not_accepted(monkeypatch):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{"response":"{}","done_reason":"length"}'
    monkeypatch.setattr(ollama_client.urllib.request, "urlopen", lambda *a, **k: response)
    with pytest.raises(RuntimeError, match="token limit"):
        ollama_client.generate_json("Fictional", retries=1)
