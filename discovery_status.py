"""Inspect durable progress or record explicit per-posting preferences locally."""

import argparse
import json
from urllib.parse import urlsplit

from discovery_state import DiscoveryState


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    feedback = commands.add_parser("feedback", help="Prefer or exclude a posting on future runs")
    feedback.add_argument("--url", required=True)
    feedback.add_argument("--decision", required=True, choices=["shortlist", "reject", "reset"])
    feedback.add_argument("--reason", default="")
    args = parser.parse_args()
    store = DiscoveryState()
    if args.command == "feedback":
        parts = urlsplit(args.url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            parser.error("Provide the posting's complete HTTP(S) URL.")
        store.add_feedback(args.url, args.decision, args.reason)
        print("Preference saved locally for future discovery runs.")
    else:
        print(json.dumps(store.report(), indent=2))


if __name__ == "__main__":
    main()
