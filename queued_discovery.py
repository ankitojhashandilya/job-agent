"""A bounded analysis pool with one checkpoint/export writer.

The producer owns Playwright. Workers never touch browser pages or exports;
the writer serializes history/results updates, including during slow fetches.
"""

import hashlib
import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import scorer
from config import JOB_LIMIT, SEARCH_KEYWORDS, SEARCH_LOCATION, settings
from core.models import Job
from core.persistence import write_text_atomic
from discovery_state import DiscoveryState, job_key
from llm_client import (
    BudgetExceeded,
    RunBudget,
    api_budget,
    provider_identity,
    validate_configuration,
)
from matching import ANALYSIS_INSTRUCTIONS, ANALYSIS_SCHEMA, filter_summary


def run_queued_discovery(
    *,
    keywords=None,
    location=None,
    limit=None,
    engine,
    manager,
    json_path,
    csv_path,
    persist,
    history_writer,
    goal=None,
) -> list[dict]:
    validate_configuration()
    total_limit = JOB_LIMIT if limit is None else max(0, limit)
    store = DiscoveryState()
    preferences = scorer.load_candidate_profile()
    signature = hashlib.sha256(
        json.dumps(
            {
                "keywords": keywords if keywords is not None else SEARCH_KEYWORDS,
                "goal": goal,
                "location": location or SEARCH_LOCATION,
                "limit": total_limit,
                "resume": scorer.load_resume_profile(),
                "preferences": preferences,
                "provider": provider_identity(),
                "review_model": settings.openai_review_model if settings.review_top_n else None,
                "review_top_n": settings.review_top_n,
                "greenhouse_boards": settings.greenhouse_boards,
                "lever_sites": settings.lever_sites,
                "schema": ANALYSIS_SCHEMA,
                "cloud_instructions": ANALYSIS_INSTRUCTIONS,
                "prompt": scorer.SCORING_PROMPT,
                "local_retrieval": settings.ollama_retrieval,
                "feedback": store.feedback(),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    run_id, resumed = store.begin(signature)
    budget = RunBudget(settings.openai_max_requests, settings.openai_max_reserved_tokens)
    prior_usage = store.report(run_id)["usage"]
    for name in ("requests", "reserved_tokens", "input_tokens", "output_tokens", "cached_tokens"):
        setattr(budget, name, int(prior_usage.get(name, 0)))
    budget.on_reserve = lambda usage: store.finish(run_id, "running", usage)
    workers = settings.analysis_workers if settings.llm_provider == "openai" else 1
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="job-analysis")
    # Bounded outstanding work; callbacks release slots after the writer commits.
    slots = threading.BoundedSemaphore(max(2, workers * 2))
    finished = queue.Queue()
    stop = threading.Event()
    attempted, futures, results, failures = set(), [], {}, []
    previous = {}
    if json_path.exists():
        try:
            saved = json.loads(json_path.read_text(encoding="utf-8"))
            previous = {
                job_key(row["url"]): row
                for row in saved
                if isinstance(row, dict) and row.get("url")
            }
        except (ValueError, TypeError):
            pass
    writer_errors = []
    budget_errors = []
    fatal_errors = []
    status_path = json_path.with_name("discovery_status.json")
    feedback = store.feedback()
    search_preferences = dict(preferences)

    def report(state="running", error=""):
        store.finish(run_id, state, budget.snapshot(), error)
        progress = {
            **store.report(run_id),
            "provider": settings.llm_provider,
            "model": settings.openai_model
            if settings.llm_provider == "openai"
            else settings.ollama_model,
            "analysis_workers": workers,
        }
        write_text_atomic(status_path, json.dumps(progress, indent=2))

    def work(job, key):
        if stop.is_set():
            return key, job, None, BudgetExceeded("Work is saved for the next run.")
        try:
            store.transition(run_id, key, "scoring")
            return key, job, scorer.score_job(job.to_dict()), None
        except Exception as error:
            if isinstance(error, BudgetExceeded) or getattr(error, "fatal", False):
                stop.set()
            return key, job, None, error

    def write_results():
        while True:
            item = finished.get()
            if item is None:
                return
            key, job, scoring, error = item
            try:
                if error:
                    if isinstance(error, BudgetExceeded) or getattr(error, "fatal", False):
                        store.transition(run_id, key, "queued", error=str(error))
                        budget_errors.append(str(error))
                        if getattr(error, "fatal", False):
                            fatal_errors.append(str(error))
                    else:
                        store.transition(run_id, key, "failed", error=str(error))
                        failures.append(key)
                    print(f"  Could not analyze {job.title}: {error}", flush=True)
                else:
                    row = {
                        "company": job.company,
                        "title": job.title,
                        "location": job.location,
                        "url": job.url,
                        "search_keyword": job.raw.get("search_keyword", ""),
                        "description": job.description,
                        "match_score": scoring["score"],
                        "status": scoring["status"],
                        "reason": scoring["reason"],
                        "matched_skills": scoring.get("matched_skills", []),
                        "missing_skills": scoring.get("missing_skills", []),
                        "subscores": scoring.get("subscores", {}),
                    }
                    for extra in ("analysis", "scoring_provider", "scoring_model"):
                        if extra in scoring:
                            row[extra] = scoring[extra]
                    if key in feedback:
                        row["user_feedback"] = feedback[key]["decision"]
                    store.transition(run_id, key, "ranked", result=row)
                    history_writer(row, row["status"], "discovery")
                    results[key], previous[key] = row, row
                    persist(list(previous.values()))
                    print(
                        f"  Saved {len(results)} analyzed jobs; discovery continues independently.",
                        flush=True,
                    )
                report()
            except BaseException as error:
                writer_errors.append(error)
                stop.set()
            finally:
                slots.release()

    writer = threading.Thread(target=write_results, name="job-checkpoint-writer", daemon=True)
    writer.start()

    def enqueue(job):
        if not job.url or stop.is_set():
            return
        key = job_key(job.url)
        if key in attempted or len(attempted) >= total_limit:
            return
        attempted.add(key)
        reason = filter_summary(job.to_dict(), search_preferences)
        if key in feedback and feedback[key]["decision"] == "reject":
            reason = "You previously rejected this posting. Reset its feedback to reconsider it."
        if reason:
            store.upsert(run_id, job.to_dict(), "filtered", reason)
            return
        store.upsert(run_id, job.to_dict())
        # Backpressure remains cancellable and detects a failed writer.
        while not slots.acquire(timeout=0.2):
            if stop.is_set():
                return
        if stop.is_set():
            slots.release()
            return
        context = copy_context()
        future = executor.submit(context.run, work, job, key)

        def completed(future, job=job, key=key):
            try:
                outcome = future.result()
            except BaseException as error:
                outcome = (key, job, None, error)
            finished.put(outcome)

        future.add_done_callback(completed)
        futures.append(future)

    producer_error = None
    try:
        with api_budget(budget):
            if goal:
                from query_planner import plan_search

                plan = plan_search(goal, preferences, location or SEARCH_LOCATION)
                keywords = keywords if keywords is not None else plan["keywords"]
                location = location or plan["location"]
                search_preferences["discovery_filters"] = {
                    **preferences.get("discovery_filters", {}),
                    **plan["filters"],
                }
                print(f"Search plan: {', '.join(keywords)}; location: {location}", flush=True)
            if resumed:
                print(f"Resuming discovery run {run_id[:8]} from durable checkpoints.", flush=True)
                saved_items = store.items(run_id)
                # Restore all shared collections before any worker can finish.
                for item in saved_items:
                    if item["state"] == "ranked" and item["result"]:
                        results[item["key"]] = item["result"]
                        previous[item["key"]] = item["result"]
                        attempted.add(item["key"])
                        history_writer(item["result"], item["result"]["status"], "discovery")
                for item in saved_items:
                    if item["state"] not in {"ranked", "filtered"} and item["payload"].get(
                        "description"
                    ):
                        enqueue(Job.from_dict(item["payload"]))
            report()
            jobs = []
            if len(attempted) < total_limit and not stop.is_set():
                jobs = engine.discover(
                    keywords=keywords,
                    location=location,
                    limit=total_limit,
                    on_job=enqueue,
                    summary_filter=lambda summary: filter_summary(summary, search_preferences),
                    filters=search_preferences.get("discovery_filters", {}),
                    should_stop=lambda: stop.is_set() or len(attempted) >= total_limit,
                    balanced_limits=True,
                )
            for job in jobs:
                enqueue(job)
            if not jobs and manager.last_errors and not results and not futures:
                raise RuntimeError(
                    "All discovery sources failed. " + "; ".join(manager.last_errors.values())
                )
    except BaseException as error:
        producer_error = error
        # Do not discard already-running results. The host runner can cancel
        # the complete process tree when immediate cancellation is requested.
    finally:
        executor.shutdown(wait=True)
        finished.put(None)
        writer.join()
    if writer_errors:
        report("failed", "A checkpoint/export write failed; durable results are retained.")
        raise RuntimeError(
            "A checkpoint/export write failed; retry can recover durable results."
        ) from writer_errors[0]
    if producer_error:
        report(
            "budget_exhausted" if isinstance(producer_error, BudgetExceeded) else "interrupted",
            type(producer_error).__name__,
        )
        raise producer_error
    state = (
        "failed"
        if fatal_errors
        else "budget_exhausted"
        if budget_errors
        else "partial"
        if failures or manager.last_errors
        else "completed"
    )
    if not results and (failures or budget_errors):
        report(state, budget_errors[0] if budget_errors else "Some jobs could not be analyzed.")
        raise RuntimeError(
            "No jobs could be analyzed. Previous exports and pending work are retained."
        )
    positions = {item["key"]: item["position"] for item in store.items(run_id)}
    ranked = sorted(
        results.values(),
        key=lambda row: (
            -int(row.get("user_feedback") == "shortlist"),
            -row["match_score"],
            positions.get(job_key(row["url"]), 0),
        ),
    )
    if ranked and settings.llm_provider == "openai" and settings.review_top_n:
        from shortlist_review import review_shortlist

        try:
            with api_budget(budget):
                ranked = review_shortlist(ranked, scorer.load_resume_profile(), feedback)
            for row in ranked:
                key = job_key(row["url"])
                store.transition(run_id, key, "ranked", result=row)
                history_writer(row, row["status"], "discovery")
                previous[key] = row
        except Exception as error:
            # Bulk results remain useful even if the optional review is unavailable.
            state = "budget_exhausted" if isinstance(error, BudgetExceeded) else "partial"
            budget_errors.append(str(error))
            print(f"Shortlist review deferred: {error}. Bulk results are retained.", flush=True)
    report(state, budget_errors[0] if budget_errors else "")
    # A partial run retains the existing export; a completed run gets its exact set.
    if state == "completed":
        persist(ranked)
    elif ranked:
        persist(list(previous.values()))
    print(f"Discovery {state}: {len(ranked)} ranked jobs. Progress: {status_path}", flush=True)
    return ranked
