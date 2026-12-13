"""Regression tests must never read or replace a user's discovery cache."""

import pytest

import agent.experience
import discovery_cache
import discovery_state
from config import settings


@pytest.fixture(autouse=True)
def isolated_discovery_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("JOB_AGENT_HELP_ENABLED", raising=False)
    monkeypatch.delenv("JOB_AGENT_HELP_SESSION", raising=False)
    monkeypatch.setattr(discovery_cache, "CACHE_PATH", tmp_path / "discovery_cache.sqlite3")
    monkeypatch.setattr(discovery_state, "STATE_PATH", tmp_path / "discovery_state.sqlite3")
    monkeypatch.setattr(agent.experience, "EXPERIENCE_PATH", tmp_path / "experience.sqlite3")
    # Local credentials/provider rollout must never change offline regression behavior.
    monkeypatch.setattr(settings, "llm_provider", "ollama")
    monkeypatch.setattr(settings, "queued_discovery", False)
    monkeypatch.setattr(settings, "review_top_n", 0)
    monkeypatch.setattr(settings, "greenhouse_boards", [])
    monkeypatch.setattr(settings, "lever_sites", [])
