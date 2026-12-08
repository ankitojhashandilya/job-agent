"""Install guarded discovery-progress and natural-language search integration."""

import argparse
from pathlib import Path

GOAL_COMMAND = """    if command.startswith("discover jobs:"):
        search_goal = command_text.split(":", 1)[1].strip()
        if not search_goal or len(search_goal) > 4000:
            raise RuntimeError("Provide a search goal of 1–4000 characters after the colon.")
        return ([python, ".\\\\discovery.py", "--goal", search_goal],
                None, "Discover jobs from your search goal")

"""

PROGRESS_HTML = """        <div class="hint">Last discovery:
          ${esc(dashboard.discovery_progress?.state || "No queued run yet")} ·
          ${counts(dashboard.discovery_progress?.counts)}</div>
        <div class="hint">Analysis:
          ${esc(dashboard.discovery_progress?.provider || "Default provider")}
          ${esc(dashboard.discovery_progress?.model || "")} · API requests:
          ${esc(dashboard.discovery_progress?.usage?.requests || 0)}</div>
"""


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError("AI Assistant differs from the supported version; no file was changed.")
    return source.replace(old, new, 1)


def patch_agent(source):
    if '"discovery_progress": _load_json(' not in source:
        source = replace_once(
            source,
            '        "discovery_entry_point": "discovery.py",',
            '        "discovery_progress": _load_json(root / "discovery_status.json", {}),\n'
            '        "discovery_entry_point": "discovery.py",',
        )
    if 'if command.startswith("discover jobs:"):' not in source:
        source = replace_once(
            source, "    direct_commands = {", GOAL_COMMAND + "    direct_commands = {"
        )
    # Architecture helpers are not source plugins.
    old = '{"__init__", "base", "manager", "raw", "registry"}'
    if old in source:
        source = replace_once(
            source,
            old,
            '{"__init__", "base", "manager", "raw", "registry", "discovery", "feed_base"}',
        )
    compile(source, "job_agent.py", "exec")
    return source


def patch_server(source):
    if "dashboard.discovery_progress?.state" not in source:
        marker = "        <div><strong>Enhanced job agent</strong></div>\n"
        source = replace_once(source, marker, marker + PROGRESS_HTML)
    compile(source, "server.py", "exec")
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    args = parser.parse_args()
    root = args.project.resolve() / "src"
    changes = []
    for path, transform in [
        (root / "agents" / "job_agent.py", patch_agent),
        (root / "api" / "server.py", patch_server),
    ]:
        original = path.read_text(encoding="utf-8")
        changes.append((path, original, transform(original)))
    # Validate both transformations before touching either file.
    for path, original, updated in changes:
        if original == updated:
            continue
        backup = path.with_suffix(".py.before-smart-discovery.bak")
        if not backup.exists():
            backup.write_text(original, encoding="utf-8")
        path.write_text(updated, encoding="utf-8")
    print("Discovery integration installed. Restart AI Assistant to load its dashboard changes.")


if __name__ == "__main__":
    main()
