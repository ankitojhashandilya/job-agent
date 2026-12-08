"""LinkedIn job-source plugin.

Relocated from ``linkedin_score_jobs.py``. Search supports both classic
cards and the current component-based layout. It contains only browser automation — no scoring,
no history writing, no persistence. Scoring, history, and persistence live
in ``discovery.py``/the caller.

``linkedin_score_jobs.py`` re-exports these functions so the legacy public
API and pipeline continue working unchanged.
"""

from __future__ import annotations

import math
import re
import time
from typing import Any
from urllib.parse import quote_plus, urlsplit, urlunsplit

from playwright.sync_api import Error, TimeoutError, sync_playwright

from browser.linkedin_details import READ_DESCRIPTION, wait_for_description
from browser.linkedin_search import read_search_results
from browser_session import launch_linkedin_context
from config import (
    JOB_LIMIT,
    SEARCH_KEYWORDS,
    SEARCH_LOCATION,
)
from core.models import Job
from discovery_cache import DiscoveryCache
from sources.base import JobSource, SourceInfo
from sources.raw import RawJob


def clean_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def build_search_url(keyword: str, location: str | None = None, filters: dict | None = None) -> str:
    """Build a LinkedIn search URL using an explicit location when supplied."""
    search_location = location or SEARCH_LOCATION
    url = (
        "https://www.linkedin.com/jobs/search/"
        f"?keywords={quote_plus(keyword)}"
        f"&location={quote_plus(search_location)}"
    )
    if filters:
        if filters.get("remote_only"):
            url += "&f_WT=2"
        hours = filters.get("posted_within_hours")
        if isinstance(hours, int) and 0 < hours <= 720:
            url += f"&f_TPR=r{hours * 3600}"
    return url


def first_text(page, selectors: list[str]) -> str:
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if locator.count() > 0:
                text = locator.inner_text(timeout=3000).strip()
                if text:
                    return text
        except (Error, TimeoutError):
            continue
    return ""


def description_from_visible_text(page) -> str:
    try:
        body_text = page.locator("body").inner_text(timeout=5000)
    except Exception:
        return ""

    markers = [
        "About the job",
        "About the Job",
        "Job description",
        "Job Description",
    ]

    start = -1
    for marker in markers:
        start = body_text.find(marker)
        if start != -1:
            start += len(marker)
            break

    if start == -1:
        return ""

    description = body_text[start:]

    end_markers = [
        "\nShow less",
        "\nShow more",
        "\nSkills",
        "\nMeet the hiring team",
        "\nPeople you can reach out to",
        "\nSet alert",
        "\nSimilar jobs",
    ]

    end_positions = [
        description.find(marker) for marker in end_markers if description.find(marker) > 0
    ]

    if end_positions:
        description = description[: min(end_positions)]

    lines = [line.strip() for line in description.splitlines() if line.strip()]

    return "\n".join(lines).strip()


def collect_search_results(
    page,
    keyword: str,
    limit: int,
    location: str | None = None,
    filters: dict | None = None,
) -> list[dict]:
    page.goto(
        build_search_url(keyword, location, filters),
        wait_until="domcontentloaded",
        timeout=60000,
    )

    jobs = read_search_results(page, limit)

    for job in jobs:
        job["url"] = clean_url(job["url"])
        job["search_keyword"] = keyword

    return jobs


def collect_all_search_results(
    page,
    limit: int,
    keywords: list[str] | None = None,
    location: str | None = None,
    filters: dict | None = None,
) -> list[dict]:
    seen_urls = set()
    all_jobs = []

    terms = list(dict.fromkeys(keywords if keywords is not None else SEARCH_KEYWORDS))
    if not terms or limit <= 0:
        return []
    for index, keyword in enumerate(terms):
        remaining = limit - len(all_jobs)
        if remaining <= 0:
            break

        extra = {"filters": filters} if filters else {}
        keyword_jobs = collect_search_results(
            page,
            keyword,
            math.ceil(remaining / (len(terms) - index)),
            location,
            **extra,
        )

        print(f"Found {len(keyword_jobs)} raw jobs for keyword: {keyword}")

        for job in keyword_jobs:
            if job["url"] in seen_urls:
                continue

            seen_urls.add(job["url"])
            DiscoveryCache().put("discovered-summary-v1", job["url"], job)
            all_jobs.append(job)

            if len(all_jobs) >= limit:
                break

    return all_jobs


def load_job_details(page, summary: dict, *, cache: DiscoveryCache | None = None) -> dict:
    if cache is not None:
        saved = cache.get("linkedin-details-v1", clean_url(summary["url"]), 6 * 3600)
        if saved:
            print("  Reusing saved job description")
            return {**saved, **{key: value for key, value in summary.items() if value}}
    page.goto(
        summary["url"],
        wait_until="domcontentloaded",
        timeout=60000,
    )

    description = wait_for_description(page)

    # Expand job description if collapsed
    try:
        show_more = page.get_by_role(
            "button", name=re.compile(r"^(show more|see more)$", re.I)
        ).first

        if show_more.count() > 0 and show_more.is_visible():
            show_more.click(timeout=2000)
            try:
                page.wait_for_function(
                    f"length => ({READ_DESCRIPTION})().length > length",
                    arg=len(description),
                    timeout=1500,
                )
            except TimeoutError:
                pass
            description = page.evaluate(READ_DESCRIPTION)

    except Exception:
        pass

    title = first_text(
        page,
        [
            "h1",
            ".job-details-jobs-unified-top-card__job-title",
            ".jobs-unified-top-card__job-title",
        ],
    )

    company = first_text(
        page,
        [
            ".job-details-jobs-unified-top-card__company-name",
            ".jobs-unified-top-card__company-name",
        ],
    )

    location = first_text(
        page,
        [
            ".job-details-jobs-unified-top-card__primary-description-container",
            ".jobs-unified-top-card__bullet",
        ],
    )

    if len(description) < 100:
        raise RuntimeError(
            "The job description did not load; no empty description has been cached."
        )
    detail = {
        "company": company or summary["company"],
        "title": title or summary["title"],
        "location": location or summary["location"],
        "url": summary["url"],
        "search_keyword": summary.get("search_keyword", ""),
        "description": description[:15000],
    }
    if cache is not None:
        cache.put("linkedin-details-v1", clean_url(summary["url"]), detail)
    return detail


class LinkedInSource(JobSource):
    """LinkedIn job source plugin.

    Attributes:
        limit: Number of jobs to collect (defaults to ``config.JOB_LIMIT``).
    """

    info = SourceInfo(
        name="linkedin",
        supports_location=True,
        requires_login=True,
        priority=10,
    )

    def __init__(self, limit: int | None = None, **kwargs: Any) -> None:
        """Initialize the LinkedIn source.

        Args:
            limit: Optional per-run job cap; defaults to ``config.JOB_LIMIT``.
            **kwargs: Accepted for future constructor config.
        """
        super().__init__()
        self.limit = limit if limit is not None else JOB_LIMIT

    def normalize(self, raw_job: RawJob) -> Job:
        """Convert a raw LinkedIn record to a canonical :class:`Job`.

        Args:
            raw_job: The raw LinkedIn record.

        Returns:
            A canonical :class:`core.models.Job`.
        """
        return self._canonicalize(raw_job)

    def search(self, **kwargs: Any) -> list[Job]:
        """Discover jobs by running the identical LinkedIn scraping routine.

        Opens a persistent Chrome context, collects search results for each
        configured keyword, loads each job's detail page, and returns
        canonical :class:`Job` objects. Does **not** score or persist —
        that is the caller's responsibility.

        Args:
            **kwargs: Optional ``limit`` override.

        Returns:
            A list of canonical :class:`Job` instances.
        """
        requested_limit = kwargs.get("limit")
        limit = self.limit if requested_limit is None else int(requested_limit)
        if limit <= 0:
            return []

        requested_keywords = kwargs.get("keywords")
        if requested_keywords is None:
            keywords = list(SEARCH_KEYWORDS)
        elif isinstance(requested_keywords, str):
            keywords = [requested_keywords]
        else:
            keywords = [str(keyword) for keyword in requested_keywords if str(keyword).strip()]

        location = kwargs.get("location") or SEARCH_LOCATION
        jobs: list[Job] = []
        cache = DiscoveryCache()
        on_job = kwargs.get("on_job")
        summary_filter = kwargs.get("summary_filter")
        should_stop = kwargs.get("should_stop")

        with sync_playwright() as playwright:
            context = launch_linkedin_context(playwright)

            search_page = context.pages[0] if context.pages else context.new_page()
            detail_page = context.new_page()

            try:
                summaries = collect_all_search_results(
                    search_page,
                    limit,
                    keywords=keywords,
                    location=location,
                    **({"filters": kwargs["filters"]} if kwargs.get("filters") else {}),
                )

                print(f"Found {len(summaries)} jobs.")

                eligible_summaries = 0
                for index, summary in enumerate(summaries, start=1):
                    if should_stop and should_stop():
                        break
                    if summary_filter:
                        reason = summary_filter(summary)
                        if reason:
                            print(f"  Skipped {summary['title']}: {reason}")
                            continue
                    eligible_summaries += 1
                    print(f"[{index}/{len(summaries)}] Reading {summary['title']}...")

                    try:
                        started = time.monotonic()
                        detail = load_job_details(detail_page, summary, cache=cache)
                        raw = RawJob.from_raw(detail, source_name=self.name)
                        job = self.normalize(raw)
                        jobs.append(job)
                        print(f"  Description ready in {time.monotonic() - started:.1f}s")
                    except Exception as error:
                        print(f"  Skipped because: {error}")
                        continue
                    if on_job:
                        on_job(job)
            finally:
                try:
                    context.close()
                except Error:
                    pass

        if eligible_summaries and not jobs:
            raise RuntimeError("Search found jobs but every detail page failed to load.")
        return jobs


__all__ = [
    "clean_url",
    "build_search_url",
    "first_text",
    "description_from_visible_text",
    "collect_search_results",
    "collect_all_search_results",
    "load_job_details",
    "LinkedInSource",
]
