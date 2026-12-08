"""Validate API access with fictional data before optionally enabling OpenAI."""

import argparse
import re

from config import PROJECT_DIR, settings
from core.persistence import write_text_atomic
from llm_client import RunBudget, api_budget, generate_json


def check_access():
    settings.llm_provider = "openai"
    with api_budget(RunBudget(settings.openai_retries, 32_000)):
        result = generate_json(
            'Connection check using fictional data only. Return {"ok": true}.',
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
            },
            schema_name="connection_check",
        )
    if result != {"ok": True}:
        raise RuntimeError("The connection check did not return a valid result.")


def activation_text(original: str) -> str:
    for name, value in {
        "JOB_AGENT_LLM_PROVIDER": "openai",
        "JOB_AGENT_QUEUED_DISCOVERY": "true",
    }.items():
        pattern = rf"(?m)^[ \t]*(?:export[ \t]+)?{name}[ \t]*=.*$"
        if re.search(pattern, original):
            original = re.sub(pattern, f"{name}={value}", original)
        else:
            original = original.rstrip("\r\n") + f"\n{name}={value}\n"
    return original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--activate",
        action="store_true",
        help="After a successful check, enable OpenAI and the queue in local .env",
    )
    args = parser.parse_args()
    env_path = PROJECT_DIR / ".env"
    original = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    check_access()
    print(f"OpenAI connection verified for {settings.openai_model} using fictional data.")
    if args.activate:
        current = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        if current != original:
            raise RuntimeError(
                "The local configuration changed during validation; rerun to preserve it."
            )
        write_text_atomic(env_path, activation_text(original))
        print("OpenAI and resumable discovery enabled for newly started job-agent commands.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Provider failures are sanitized at the shared boundary.
        print(f"Connection check failed: {error}")
        raise SystemExit(1) from None
