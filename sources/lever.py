"""Optional Lever public Postings API (global endpoint)."""

from config import settings
from sources.base import SourceInfo
from sources.feed_base import FeedSource, plain_text


class LeverSource(FeedSource):
    info = SourceInfo(name="lever", supports_location=True, priority=3)

    def boards(self):
        return settings.lever_sites

    def endpoint(self, board):
        return f"https://api.lever.co/v0/postings/{board}?mode=json"

    def records(self, payload, board):
        for row in payload:
            description = [row.get("descriptionPlain") or plain_text(row.get("description"))]
            for item in row.get("lists", []):
                description.extend([item.get("text", ""), plain_text(item.get("content"))])
            description.append(row.get("additionalPlain") or plain_text(row.get("additional")))
            yield {
                "id": row["id"],
                "title": row["text"],
                "company": board,
                "location": (row.get("categories") or {}).get("location", ""),
                "url": row["hostedUrl"],
                "description": "\n".join(x for x in description if x),
                "posted_at": row["createdAt"] / 1000 if row.get("createdAt") else None,
            }
