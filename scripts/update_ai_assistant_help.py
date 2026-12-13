"""Install the tested local application-help bridge, preserving existing commands."""

import argparse
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError("AI Assistant differs from the supported version; no file was changed.")
    return source.replace(old, new, 1)


def patch_agent(source):
    if "help_session = uuid.uuid4().hex" in source:
        return source
    source = replace_once(
        source,
        "import json\n",
        "import json\nimport uuid\nfrom tools.job_help_store import HelpStore\n",
    )
    source = replace_once(
        source,
        "    command_timeout = _job_agent_timeout_seconds(env_overrides)",
        "    help_session = uuid.uuid4().hex\n"
        "    help_store = HelpStore(root / 'application_help.sqlite3')\n"
        "    run_env = _job_agent_env(env_overrides)\n"
        "    run_env.update(JOB_AGENT_HELP_ENABLED='true', JOB_AGENT_HELP_SESSION=help_session)\n"
        "    last_help_tick = time.time()\n"
        "    command_timeout = _job_agent_timeout_seconds(env_overrides)",
    )
    source = replace_once(
        source, "        env=_job_agent_env(env_overrides),", "        env=run_env,"
    )
    source = replace_once(
        source,
        "    while not reader_done:\n",
        "    while not reader_done:\n"
        "        now = time.time()\n"
        "        if help_store.pending(help_session):\n"
        "            deadline += now - last_help_tick\n"
        "        last_help_tick = now\n",
    )
    source = replace_once(
        source,
        '            raise TimeoutError(f"Job-agent command timed out after ',
        "            help_store.cancel(help_session)\n"
        '            raise TimeoutError(f"Job-agent command timed out after ',
    )
    source = replace_once(
        source,
        "    exit_code = process.wait()",
        "    help_store.cancel(help_session)\n    exit_code = process.wait()",
    )
    compile(source, "job_agent.py", "exec")
    return source


def patch_server(source):
    if "from tools.job_help_ui import" in source:
        return source
    source = replace_once(
        source,
        "import json\n",
        "import json\nfrom tools.job_help_ui import HELP_WIDGET, job_help_get, job_help_post\n",
    )
    source = replace_once(
        source,
        '        data = HTML.encode("utf-8")',
        '        data = HTML.replace("</body>", HELP_WIDGET + "</body>").encode("utf-8")',
    )
    source = replace_once(
        source,
        '            if path == "/":',
        '            if job_help_get(self, path):\n                return\n'
        '            if path == "/":',
    )
    source = replace_once(
        source,
        "            body = self._read_json()\n",
        "            body = self._read_json()\n"
        "            if job_help_post(self, path, body):\n                return\n",
    )
    compile(source, "server.py", "exec")
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    args = parser.parse_args()
    root = args.project.resolve() / "src"
    changes = []
    for path, patch in [
        (root / "agents/job_agent.py", patch_agent),
        (root / "api/server.py", patch_server),
    ]:
        original = path.read_text(encoding="utf-8")
        changes.append((path, original, patch(original)))
    for path, original, updated in changes:
        if original != updated:
            backup = path.with_suffix(".py.before-interactive-help.bak")
            if not backup.exists():
                backup.write_text(original, encoding="utf-8")
    for source, destination in [
        (PROJECT_DIR / "help_store.py", root / "tools/job_help_store.py"),
        (PROJECT_DIR / "integration/job_help_ui.py", root / "tools/job_help_ui.py"),
    ]:
        content = source.read_text(encoding="utf-8")
        compile(content, str(destination), "exec")
        destination.write_text(content, encoding="utf-8")
    for path, original, updated in changes:
        if original != updated:
            path.write_text(updated, encoding="utf-8")
    print("Interactive application help installed. Restart AI Assistant when idle to activate it.")


if __name__ == "__main__":
    main()
