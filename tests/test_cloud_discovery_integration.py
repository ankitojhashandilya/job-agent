"""Exercise the selected provider through real scoring, history and exports."""

import csv
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import agent.scoring
import discovery
import job_history
import llm_client
import scorer
from config import settings
from sources.greenhouse import GreenhouseSource
from sources.registry import SourceRegistry
from tests.test_matching_evidence import response


def test_public_feed_to_cloud_analysis_to_compatible_exports_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "fictional-key")
    monkeypatch.setattr(settings, "queued_discovery", True)
    monkeypatch.setattr(settings, "greenhouse_boards", ["fictional"])
    profile = {"skills": ["Python"], "target_roles": ["Senior Data Engineer"]}
    preferences = {"target_roles": ["Senior Data Engineer"], "preferred_locations": ["India"]}
    monkeypatch.setattr(scorer, "load_resume_profile", lambda: profile)
    monkeypatch.setattr(scorer, "load_candidate_profile", lambda: preferences)
    monkeypatch.setattr(agent.scoring, "_load_resume_profile", lambda: profile)
    monkeypatch.setattr(agent.scoring, "_load_candidate_profile", lambda: preferences)
    monkeypatch.setattr(discovery, "JOB_RESULTS_JSON", tmp_path / "job_results.json")
    monkeypatch.setattr(discovery, "JOB_RESULTS_CSV", tmp_path / "job_results.csv")
    monkeypatch.setattr(job_history, "JOB_HISTORY_JSON", tmp_path / "history.json")
    payload = {
        "jobs": [
            {
                "id": number,
                "title": "Senior Data Engineer",
                "location": {"name": "India"},
                "absolute_url": f"https://example.com/jobs/{number}",
                "content": "<p>Python is required. Lead, architect and mentor the team.</p>",
            }
            for number in range(2)
        ]
    }
    get = MagicMock(return_value=MagicMock(json=lambda: payload))
    monkeypatch.setattr("sources.feed_base.requests.get", get)
    registry = SourceRegistry([GreenhouseSource()])
    registry.discover = lambda **kwargs: registry
    monkeypatch.setattr(discovery, "SourceRegistry", lambda: registry)
    client = MagicMock()
    client.responses.create.return_value = SimpleNamespace(
        status="completed",
        output_text=json.dumps(response()),
        usage=SimpleNamespace(
            input_tokens=100,
            output_tokens=50,
            input_tokens_details=SimpleNamespace(cached_tokens=0),
        ),
    )
    monkeypatch.setattr(llm_client, "_client", lambda: client)
    results = discovery.run_discovery(keywords=["Data Engineer"], location="India", limit=2)
    assert len(results) == 2
    assert len(job_history.load_history()) == 2
    assert all(row["analysis"]["matched_skills"] == ["Python"] for row in results)
    exported = json.loads(discovery.JOB_RESULTS_JSON.read_text())
    assert exported == results
    with discovery.JOB_RESULTS_CSV.open(encoding="utf-8-sig", newline="") as file:
        csv_rows = list(csv.DictReader(file))
    assert len(csv_rows) == 2 and csv_rows[0]["matched_skills"] == "Python"
    progress = json.loads((tmp_path / "discovery_status.json").read_text())
    assert progress["counts"] == {"ranked": 2}
    assert progress["provider"] == "openai"
    # Identical content shares its analysis, even at different posting URLs.
    assert client.responses.create.call_count in {1, 2}
    calls = client.responses.create.call_count
    assert progress["usage"]["requests"] == calls
    assert progress["usage"]["input_tokens"] == calls * 100
    assert discovery.run_discovery(keywords=["Data Engineer"], location="India", limit=2) == results
    assert client.responses.create.call_count == calls
    get.assert_called_once()
