"""Small, deterministic local evidence retriever; no embeddings or model calls."""

import hashlib
import json
import math
import re
from collections import Counter

VERSION = 1
CORE_KEYS = frozenset(
    {
        "skills",
        "technical_skills",
        "known_skills",
        "domains",
        "known_domains",
        "years_of_experience",
        "total_experience_years",
        "target_roles",
        "leadership",
        "leadership_experience",
    }
)


def tokens(text):
    return re.findall(r"[\w+#./-]+", text.casefold())


def retrieve_profile(profile: dict, job: dict, *, threshold=6000, evidence_budget=4500) -> dict:
    """Keep short profiles intact; retrieve relevant chunks from longer profiles.

    All skill/domain and seniority metadata stays available. The complete profile
    hash participates in analysis caching even if a changed chunk is not selected.
    """
    serialized = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(serialized) <= threshold:
        return profile
    chunks = []

    def walk(value, path):
        if isinstance(value, dict):
            for key, nested in value.items():
                walk(nested, f"{path}.{key}")
        elif isinstance(value, list):
            for index, nested in enumerate(value):
                walk(nested, f"{path}[{index}]")
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            # Split long narrative fields while retaining exact source text.
            text = str(value)
            for start in range(0, len(text), 700):
                chunks.append((path, text[start : start + 700]))

    core = {
        key: value
        for key, value in profile.items()
        if key in CORE_KEYS or not isinstance(value, (dict, list)) and len(str(value)) < 200
    }
    for key, value in profile.items():
        if key not in core:
            walk(value, key)
    documents = [Counter(tokens(path + " " + text)) for path, text in chunks]
    query = set(tokens(" ".join(str(job.get(k) or "") for k in ("title", "description"))))
    frequency = Counter(term for document in documents for term in document)
    average = sum(sum(doc.values()) for doc in documents) / max(1, len(documents))

    def relevance(index):
        document = documents[index]
        length = sum(document.values())
        return sum(
            math.log(1 + (len(documents) - frequency[t] + 0.5) / (frequency[t] + 0.5))
            * document[t]
            * 2.2
            / (document[t] + 1.2 * (0.25 + 0.75 * length / max(1, average)))
            for t in query & document.keys()
        )

    selected, used = [], 0
    for index in sorted(range(len(chunks)), key=lambda i: (-relevance(i), i)):
        path, text = chunks[index]
        if used + len(path) + len(text) > evidence_budget:
            continue
        selected.append({"source": path, "text": text})
        used += len(path) + len(text)
        if len(selected) >= 8:
            break
    return {
        "retrieval_version": VERSION,
        "full_profile_digest": hashlib.sha256(serialized.encode()).hexdigest(),
        "partial_profile": True,
        "core": core,
        "relevant_evidence": selected,
        "instruction": "These are excerpts. Unmentioned experience is unknown; do not infer a gap.",
    }
