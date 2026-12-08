"""Optional Greenhouse public Job Board API (no credentials or browser)."""

from config import settings
from sources.base import SourceInfo
from sources.feed_base import FeedSource, plain_text


class GreenhouseSource(FeedSource):
    info = SourceInfo(name="greenhouse", supports_location=True, priority=2)

    def boards(self):
        return settings.greenhouse_boards

    def endpoint(self, board):
        return f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"

    def records(self, payload, board):
        for row in payload["jobs"]:
            yield {
                "id": str(row["id"]),
                "title": row["title"],
                "company": board,
                "location": (row.get("location") or {}).get("name", ""),
                "url": row["absolute_url"],
                "description": plain_text(row.get("content")),
                # updated_at is not a publication date. Never label it as one.
                "posted_at": None,
            }
