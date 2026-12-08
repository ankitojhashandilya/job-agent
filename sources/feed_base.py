"""Read-only public job feeds; one cached GET can supply many descriptions."""

import re
import time
from abc import abstractmethod
from html import unescape
from html.parser import HTMLParser

import requests

from config import JOB_LIMIT, SEARCH_KEYWORDS
from discovery_cache import DiscoveryCache
from sources.base import JobSource
from sources.raw import RawJob


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(content):
    parser = _Text()
    parser.feed(unescape(str(content or "")))
    return " ".join(" ".join(parser.parts).split())


class FeedSource(JobSource):
    """Abstract helper: concrete adapters only map documented public fields."""

    @abstractmethod
    def boards(self):
        raise NotImplementedError

    @abstractmethod
    def endpoint(self, board):
        raise NotImplementedError

    @abstractmethod
    def records(self, payload, board):
        raise NotImplementedError

    def __init__(self):
        super().__init__()
        self.enabled = bool(self.boards())

    def normalize(self, raw_job):
        return self._canonicalize(raw_job)

    def search(self, **kwargs):
        limit = kwargs.get("limit")
        limit = JOB_LIMIT if limit is None else max(0, int(limit))
        terms = kwargs.get("keywords")
        terms = SEARCH_KEYWORDS if terms is None else [terms] if isinstance(terms, str) else terms
        filters = kwargs.get("filters") or {}
        summary_filter, should_stop = kwargs.get("summary_filter"), kwargs.get("should_stop")
        jobs, seen, errors = [], set(), []
        cache = DiscoveryCache()
        for board in self.boards():
            if len(jobs) >= limit or (should_stop and should_stop()):
                break
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", board):
                raise ValueError(f"Configure {self.name} company slugs, not URLs.")
            key = self.endpoint(board)
            try:
                cached = cache.get("public-feed-v1", key, 15 * 60)
                if cached is None:
                    response = requests.get(key, timeout=(5, 20))
                    response.raise_for_status()
                    payload = response.json()
                else:
                    payload = cached["payload"]
                records = list(self.records(payload, board))
                cache.put("public-feed-v1", key, {"payload": payload})
            except Exception as error:
                errors.append(board)
                print(
                    f"  {self.name} feed unavailable for {board} ({type(error).__name__}).",
                    flush=True,
                )
                continue
            for row in records:
                if len(jobs) >= limit or (should_stop and should_stop()):
                    break
                title = set(re.findall(r"\w+", row.get("title", "").casefold()))
                if terms and not any(
                    set(re.findall(r"\w+", term.casefold())) <= title for term in terms
                ):
                    continue
                if row.get("url") in seen or not row.get("url", "").startswith("https://"):
                    continue
                if not row.get("description", "").strip():
                    continue
                requested_location = (
                    kwargs.get("location", "").casefold() if kwargs.get("location") else ""
                )
                actual_location = row.get("location", "").casefold()
                if (
                    requested_location
                    and actual_location
                    and requested_location not in actual_location
                    and "remote" not in actual_location
                ):
                    continue
                age = filters.get("posted_within_hours")
                if isinstance(age, int) and age > 0 and row.get("posted_at"):
                    if row["posted_at"] < time.time() - age * 3600:
                        continue
                if summary_filter and summary_filter(row):
                    continue
                job = self.normalize(RawJob.from_raw(row, source_name=self.name))
                seen.add(job.url)
                jobs.append(job)
                if kwargs.get("on_job"):
                    kwargs["on_job"](job)
        if errors:
            # Surface partial outages to the manager without discarding successes.
            self.last_errors = errors
            if not jobs:
                raise RuntimeError(f"{self.name} feeds failed: {', '.join(errors)}")
        else:
            self.last_errors = []
        return jobs
