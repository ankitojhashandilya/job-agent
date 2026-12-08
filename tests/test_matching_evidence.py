import pytest

from matching import filter_summary, validate_analysis, weighted_technical_score


def response():
    return {
        "reason": "Python experience aligns.",
        "needs_review": False,
        "seniority_alignment": "strong",
        "location_alignment": "matches",
        "requirements": [
            {
                "skill": "Python",
                "importance": "required",
                "assessment": "matched",
                "job_evidence": "Python is required",
                "candidate_evidence": "Python",
            }
        ],
    }


def test_a_positive_match_requires_evidence_from_both_sources():
    result = validate_analysis(
        response(), {"description": "Python is required"}, {"skills": ["Python"]}
    )
    assert result["matched_skills"] == ["Python"]
    assert weighted_technical_score(result["requirements"], 35) == 35
    assert not result["needs_review"]


def test_fabricated_candidate_evidence_becomes_unknown():
    result = validate_analysis(
        response(), {"description": "Python is required"}, {"skills": ["SQL"]}
    )
    assert result["matched_skills"] == []
    assert result["unknown_skills"] == ["Python"]
    assert result["needs_review"]
    assert weighted_technical_score(result["requirements"], 35) == 0


def test_job_requirement_not_in_the_posting_cannot_change_score():
    result = validate_analysis(
        response(), {"description": "SQL is required"}, {"skills": ["Python"]}
    )
    assert result["requirements"] == []
    assert result["needs_review"]


def test_absence_from_a_resume_is_unknown_not_a_confirmed_gap():
    value = response()
    value["requirements"][0]["assessment"] = "missing"
    value["requirements"][0]["candidate_evidence"] = ""
    result = validate_analysis(value, {"description": "Python is required"}, {"skills": ["SQL"]})
    assert result["missing_skills"] == []
    assert result["unknown_skills"] == ["Python"]


def test_required_requirements_have_more_weight_than_preferences():
    assert (
        weighted_technical_score(
            [
                {"importance": "required", "assessment": "matched"},
                {"importance": "preferred", "assessment": "unknown"},
            ],
            30,
        )
        == 20
    )


def test_only_explicit_exclusions_filter_jobs():
    preferences = {"preferred_locations": ["Remote"]}
    job = {"title": "Junior Data Engineer", "company": "Acme", "location": "Hybrid"}
    assert filter_summary(job, preferences) is None
    preferences["discovery_filters"] = {"excluded_title_terms": ["junior"]}
    assert filter_summary(job, preferences)
    assert filter_summary({**job, "title": "Senior Data Engineer"}, preferences) is None


@pytest.mark.parametrize("location", ["", "Unknown", "Remote, India"])
def test_unknown_locations_are_not_invented_or_rejected(location):
    assert (
        filter_summary({"location": location}, {"discovery_filters": {"remote_only": True}}) is None
    )
