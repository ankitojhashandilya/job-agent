import json
from datetime import datetime

from config import JOB_HISTORY_JSON
from core.persistence import file_lock, write_text_atomic

APPLICATION_PROGRESS = {
    "ready_for_review",
    "review_ready",
    "submitted",
    "submitted_user_confirmed",
    "submitted_manually",
    "assessment",
    "interview",
    "rejected",
    "offer",
}


def load_history() -> dict:
    if not JOB_HISTORY_JSON.exists():
        return {}

    return json.loads(JOB_HISTORY_JSON.read_text(encoding="utf-8"))


def save_history(history: dict) -> None:
    write_text_atomic(
        JOB_HISTORY_JSON,
        json.dumps(history, indent=2),
        encoding="utf-8",
    )


def update_job_history(job: dict, status: str, source: str) -> None:
    with file_lock(JOB_HISTORY_JSON.with_suffix(".json.lock")):
        _update_job_history(job, status, source)


def _update_job_history(job: dict, status: str, source: str) -> None:
    history = load_history()
    url = job.get("url")

    if not url:
        return

    existing = history.get(url, {})
    # Rediscovery must never erase application progress and cause a repeat apply.
    preserve_progress = (
        source == "discovery" and existing.get("last_status", "").lower() in APPLICATION_PROGRESS
    )

    history[url] = {
        **existing,
        "company": job.get("company", existing.get("company", "")),
        "title": job.get("title", existing.get("title", "")),
        "location": job.get("location", existing.get("location", "")),
        "url": url,
        "last_status": existing["last_status"] if preserve_progress else status,
        "last_source": existing.get("last_source", source) if preserve_progress else source,
        **({"discovery_status": status} if source == "discovery" else {}),
        "last_seen_at": datetime.now().isoformat(timespec="seconds"),
    }

    save_history(history)


def already_applied_or_ready(url: str) -> bool:
    history = load_history()
    status = history.get(url, {}).get("last_status", "")

    return status.lower() in APPLICATION_PROGRESS
