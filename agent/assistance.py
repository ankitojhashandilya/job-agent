"""Pause a live application for explicit human input; remember verified answers."""

import hashlib
import json
import os
from urllib.parse import urlsplit

from agent.ats import ATSCapability, assess_ats
from config import PROJECT_DIR
from help_store import HelpStore

SENSITIVE = (
    "salary",
    "compensation",
    "gender",
    "race",
    "ethnic",
    "disability",
    "veteran",
    "criminal",
    "conviction",
    "consent",
    "agree",
    "privacy",
    "terms",
    "password",
    "citizenship",
    "authorization",
    "authorised",
    "authorized",
    "sponsor",
    "visa",
)


def question_key(field):
    return hashlib.sha256(
        json.dumps(
            [
                " ".join(field.label.casefold().split()),
                field.field_type,
            [(o.get("label") or o.get("text", ""), o.get("value", "")) for o in field.options],
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def answerable(field):
    return bool(
        field
        and field.label
        and field.field_type
        in {
            "text",
            "email",
            "tel",
            "number",
            "textarea",
            "url",
            "select",
            "combobox",
            "radio_group",
        }
        and not any(
            x in field.label.casefold() for x in ("password", "one-time", "verification code")
        )
    )


class Assistance:
    def __init__(self, job):
        self.job = job
        self.enabled = os.getenv("JOB_AGENT_HELP_ENABLED", "").lower() == "true"
        self.session = os.getenv("JOB_AGENT_HELP_SESSION") or os.urandom(16).hex()
        self.store = HelpStore(PROJECT_DIR / "application_help.sqlite3")
        self.scope = hashlib.sha256(
            str(job.get("company", "")).strip().casefold().encode()
        ).hexdigest()
        self.used = set()
        self.proposed = {}
        self.screenshots = []

    def ask(self, page, snapshot, reason, target=None, kind="blocked"):
        field = next((f for f in snapshot.fields if f.id == target), None) if snapshot else None
        can_answer = bool(
            snapshot
            and snapshot.page_type == "application_form"
            and assess_ats(snapshot).capability == ATSCapability.SUPPORTED
            and kind != "profile_share"
            and answerable(field)
        )
        choices = (
            [
                o.get("label") or o.get("text") or o.get("value")
                for o in field.options
                if o.get("value")
            ]
            if can_answer
            else []
        )
        data = {
            "company": self.job.get("company", ""),
            "title": self.job.get("title", ""),
            "reason": reason,
            "question": field.label if field else "Resolve this step in the browser, then resume.",
            "can_answer": can_answer,
            "choices": choices,
            "kind": kind,
            "can_remember": bool(
                can_answer
                and self.job.get("company")
                and not any(x in field.label.casefold() for x in SENSITIVE)
            ),
        }
        try:
            original_pages = list(page.context.pages)
        except Exception:
            original_pages = []
        request_id = self.store.create(self.session, data)
        folder = PROJECT_DIR / "help_screenshots"
        folder.mkdir(exist_ok=True)
        try:
            path = folder / f"{request_id}.png"
            if snapshot and snapshot.page_type in {"application_form", "job_details"}:
                page.screenshot(path=str(path), timeout=3000)
                self.screenshots.append(path)
        except Exception:
            pass
        print(
            "Check the application panel in AI Assistant. The application page stays open.",
            flush=True,
        )
        while True:
            response = self.store.consume(request_id)
            if response is not None:
                self.resumed_page = page
                if response["action"] == "resume":
                    from agent.ats import is_supported_ats_url

                    try:
                        new_pages = [
                            p
                            for p in page.context.pages
                            if p not in original_pages
                            and not p.is_closed()
                            and is_supported_ats_url(p.url)
                        ]
                        if new_pages:
                            self.resumed_page = new_pages[-1]
                    except Exception:
                        pass
                return response
            # Pump browser events while waiting so manual edits remain responsive.
            page.wait_for_timeout(250)

    def resolve(self, result, task):
        snapshot = result.snapshot
        target = (
            next((f for f in snapshot.fields if f.id == result.last_action.split(" ", 1)[-1]), None)
            if snapshot
            else None
        )
        if target is None and snapshot:
            target = next(
                (
                    f
                    for f in snapshot.fields
                    if f.interactable and (f.invalid or (f.required and not f.value))
                ),
                None,
            )
        key = (
            question_key(target)
            if snapshot and snapshot.page_type == "application_form" and answerable(target)
            else None
        )
        if key and key not in self.used:
            saved = self.store.lookup(key, self.scope)
            if saved is not None:
                self.used.add(key)
                task.approved_answers[key] = saved
                return True
        page = result.active_page
        response = self.ask(
            page,
            snapshot,
            result.reason or "The agent could not move forward.",
            target.id if target else None,
        )
        result.active_page = getattr(self, "resumed_page", page)
        if response["action"] == "skip":
            return False
        if response["action"] == "answer" and key:
            from agent.observe import observe_page

            current = observe_page(page)
            field = next((f for f in current.fields if question_key(f) == key), None)
            if field is None or urlsplit(current.url)._replace(fragment="") != urlsplit(
                snapshot.url
            )._replace(fragment=""):
                return True  # State changed: re-plan; never replay the stale answer.
            task.approved_answers[key] = response["answer"]
            self.used.add(key)
            self.proposed.pop(key, None)
            if response["remember"] != "once":
                self.proposed[key] = (
                    response["answer"],
                    self.scope if response["remember"] == "employer" else "*",
                )
        return True

    def verified(self, before, after, command):
        field = next((f for f in before.fields if f.id == command.target), None)
        if not field:
            return
        key = question_key(field)
        proposed = self.proposed.pop(key, None)
        if proposed and proposed[0] == command.value:
            self.store.save_answer(key, proposed[1], proposed[0])

    def close(self):
        if self.enabled:
            try:
                self.store.cancel(self.session)
            except Exception:
                pass
        for path in self.screenshots:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
