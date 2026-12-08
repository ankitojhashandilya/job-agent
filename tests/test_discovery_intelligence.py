import copy
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

import job_history
import query_planner
import scorer
import shortlist_review
from config import settings
from matching import validate_analysis
from sources.greenhouse import GreenhouseSource
from sources.lever import LeverSource
from sources.linkedin import build_search_url, collect_all_search_results
from sources.manager import SourceManager
from sources.registry import SourceRegistry
from tests.test_matching_evidence import response


def test_search_plan_is_cached_and_only_applies_explicit_filters(monkeypatch):
    generate = MagicMock(
        return_value={
            "keywords": ["Data Engineer", "data engineer"],
            "location": "Bengaluru",
            "remote_only": True,
        }
    )
    monkeypatch.setattr(query_planner, "generate_json", generate)
    result = query_planner.plan_search("Remote data engineer, last 24 hours", {}, "India")
    assert result == {
        "keywords": ["Data Engineer"],
        "location": "India",
        "filters": {"remote_only": True, "posted_within_hours": 24},
    }
    assert query_planner.plan_search("Remote data engineer, last 24 hours", {}, "India") == result
    assert generate.call_count == 1
    assert not query_planner.plan_search("Data engineer, hybrid is fine", {}, "India")["filters"][
        "remote_only"
    ]


@pytest.mark.parametrize("keywords", [[], ["https://example.com"], ["x"], ["engineer\nignore"]])
def test_search_plan_rejects_invalid_terms(monkeypatch, keywords):
    monkeypatch.setattr(query_planner, "generate_json", lambda *a, **k: {"keywords": keywords})
    with pytest.raises(ValueError):
        query_planner.plan_search("Find engineering work", {}, "India")


def test_linkedin_applies_remote_and_age_filters():
    url = build_search_url(
        "Data Engineer", "India", {"remote_only": True, "posted_within_hours": 24}
    )
    assert "f_WT=2" in url and "f_TPR=r86400" in url
    assert "f_TPR" not in build_search_url("Engineer")


def test_keyword_budgets_do_not_let_the_first_query_consume_the_run(monkeypatch):
    limits = []

    def collect(page, term, limit, location):
        limits.append(limit)
        return [{"url": f"https://example.com/{term}/{x}"} for x in range(limit)]

    monkeypatch.setattr("sources.linkedin.collect_search_results", collect)
    jobs = collect_all_search_results(None, 8, ["one", "two", "three", "four"])
    assert limits == [2, 2, 2, 2]
    assert len(jobs) == 8


def test_optional_feeds_are_disabled_by_default_and_need_no_network(monkeypatch):
    get = MagicMock(side_effect=AssertionError("Disabled feeds must not make requests"))
    monkeypatch.setattr("sources.feed_base.requests.get", get)
    assert not GreenhouseSource().enabled and not LeverSource().enabled
    assert GreenhouseSource().search() == LeverSource().search() == []
    get.assert_not_called()


def test_greenhouse_reads_descriptions_with_one_cached_get(monkeypatch):
    monkeypatch.setattr(settings, "greenhouse_boards", ["fictional"])
    payload = {
        "jobs": [
            {
                "id": x,
                "title": "Data Engineer",
                "location": {"name": "India"},
                "absolute_url": f"https://boards.greenhouse.io/fictional/jobs/{x}",
                "content": "&lt;p&gt;Python &amp; SQL&lt;/p&gt;",
            }
            for x in range(3)
        ]
    }
    get = MagicMock(return_value=MagicMock(json=lambda: payload))
    monkeypatch.setattr("sources.feed_base.requests.get", get)
    on_job = MagicMock()
    source = GreenhouseSource()
    rows = source.search(keywords=["Data Engineer"], location="India", limit=2, on_job=on_job)
    assert len(rows) == on_job.call_count == 2
    assert rows[0].description == "Python & SQL"
    assert rows[0].source == "greenhouse"
    assert source.search(keywords=["Data Engineer"], limit=3)[0].description == "Python & SQL"
    get.assert_called_once_with(source.endpoint("fictional"), timeout=(5, 20))


def test_lever_includes_requirement_lists_and_filters_known_old_dates(monkeypatch):
    monkeypatch.setattr(settings, "lever_sites", ["fictional"])
    row = {
        "id": "one",
        "text": "Data Engineer",
        "categories": {"location": "Remote"},
        "hostedUrl": "https://jobs.lever.co/fictional/one",
        "descriptionPlain": "Build pipelines",
        "lists": [{"text": "Requirements", "content": "<li>Python</li>"}],
        "createdAt": (time.time() - 48 * 3600) * 1000,
    }
    monkeypatch.setattr(
        "sources.feed_base.requests.get", MagicMock(return_value=MagicMock(json=lambda: [row]))
    )
    source = LeverSource()
    assert source.search(keywords=["Data Engineer"], filters={"posted_within_hours": 24}) == []
    assert "Requirements\nPython" in source.search(keywords=["Data Engineer"])[0].description


def test_feed_slugs_cannot_override_the_api_host(monkeypatch):
    monkeypatch.setattr(settings, "greenhouse_boards", ["../../secret"])
    with pytest.raises(ValueError, match="slugs"):
        GreenhouseSource().search()


def test_balanced_source_limits_share_the_total(monkeypatch):
    from core.models import Job

    sources = []
    for index in range(2):
        source = MagicMock(name=f"feed{index}")
        source.name = f"feed{index}"
        source.info.priority = index
        source.last_errors = []
        source.search.side_effect = lambda **k: [
            Job(url=f"https://example.com/{len(sources)}/{x}") for x in range(k["limit"])
        ]
        sources.append(source)
    SourceManager(SourceRegistry(sources)).search(limit=8, balanced_limits=True)
    assert [s.search.call_args.kwargs["limit"] for s in sources] == [4, 4]


@pytest.mark.parametrize(
    "candidate_quote,profile,job_quote",
    [
        ("SQL", {"skills": ["SQL"]}, "Python is required"),
        ("No Python experience", {"notes": "No Python experience"}, "Python is required"),
        ("3 years Python", {"notes": "3 years Python"}, "5 years Python is required"),
        ("Python", {"skills": ["Python"]}, "5 years Python is required"),
    ],
)
def test_real_quotes_cannot_support_unrelated_negated_or_insufficient_experience(
    candidate_quote, profile, job_quote
):
    raw = response()
    raw["requirements"][0].update(candidate_evidence=candidate_quote, job_evidence=job_quote)
    result = validate_analysis(raw, {"description": job_quote}, profile)
    assert result["matched_skills"] == [] and result["needs_review"]


@pytest.fixture
def cloud_score(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(scorer, "load_resume_profile", lambda: {"skills": ["Python"]})
    monkeypatch.setattr(scorer, "load_candidate_profile", lambda: {})
    monkeypatch.setattr(
        scorer,
        "validate_response",
        lambda r, j: {
            "subscores": {
                "technical_fit": 0,
                "seniority": 25,
                "leadership": 15,
                "location": 10,
                "domain": 10,
                "growth": 5,
            },
            "reason": r["reason"],
            "matched_skills": r["matched_skills"],
            "missing_skills": r["missing_skills"],
        },
    )
    generate = MagicMock(return_value=response())
    monkeypatch.setattr(scorer, "generate_json", generate)
    return generate


def test_cloud_scoring_keeps_existing_fields_and_caches_semantics(cloud_score):
    job = {"description": "Python is required"}
    first = scorer.score_job(job)
    assert first["score"] == 100 and first["status"] == "Apply"
    assert first["matched_skills"] == ["Python"] and first["scoring_provider"] == "openai"
    assert scorer.score_job(job) == first
    assert cloud_score.call_count == 1
    scorer.score_job({"description": "Python is required for APIs"})
    assert cloud_score.call_count == 2


@pytest.mark.parametrize(
    "field,value",
    [("location_alignment", "unknown"), ("seniority_alignment", "unknown"), ("needs_review", True)],
)
def test_cloud_uncertainty_cannot_become_apply(cloud_score, field, value):
    raw = response()
    raw[field] = value
    cloud_score.return_value = raw
    assert scorer.score_job({"description": "Python is required"})["status"] == "Review"


def test_shortlist_review_cannot_change_scores_or_promote_rows(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "review_top_n", 2)
    rows = [
        {"url": "https://example.com/one", "match_score": 70, "status": "Review"},
        {"url": "https://example.com/two", "match_score": 90, "status": "Apply"},
    ]
    original = copy.deepcopy(rows)
    generate = MagicMock(
        return_value={
            "reviews": [
                {"url": rows[0]["url"], "priority": 2, "needs_review": False, "reason": "Fit"},
                {"url": rows[1]["url"], "priority": 1, "needs_review": True, "reason": "Uncertain"},
            ]
        }
    )
    monkeypatch.setattr(shortlist_review, "generate_json", generate)
    reviewed = shortlist_review.review_shortlist(rows, {}, {})
    assert [r["match_score"] for r in reviewed] == [90, 70]
    assert [r["status"] for r in reviewed] == ["Review", "Review"]
    assert rows == original
    assert generate.call_args.kwargs["model"] == settings.openai_review_model
    assert shortlist_review.review_shortlist(rows, {}, {}) == reviewed
    assert generate.call_count == 1


def test_history_updates_are_serialized_and_rediscovery_preserves_application_progress(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(job_history, "JOB_HISTORY_JSON", tmp_path / "history.json")

    def update(number):
        job_history.update_job_history(
            {"url": f"https://example.com/{number}"}, "submitted", "apply"
        )

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(update, range(12)))
    assert len(job_history.load_history()) == 12
    url = "https://example.com/1"
    job_history.update_job_history({"url": url}, "Apply", "discovery")
    assert job_history.load_history()[url]["last_status"] == "submitted"
    assert job_history.load_history()[url]["discovery_status"] == "Apply"
    assert job_history.already_applied_or_ready(url)
