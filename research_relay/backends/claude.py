"""Claude Code: .claude/settings.local.json, transcript message.usage."""

from pathlib import Path
import sys

from . import (
    HarnessFacets,
    format_context,
    format_error as _format_error,
    hook_map,
    hooks_present as _hooks_present,
    installed,
    last_value,
    merge_hooks,
    parse_payload,
    payload_subagent_id,
    strip_hooks,
)
from ..context import WARN_FRACTION
from ..state import RelayError, read_json, write_json


FACETS = HarnessFacets(
    name="claude",
    pinned_version="2.1.299",
    hook_events=("SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact"),
    reports_window=False,
    supports_precompact=True,
    default_warn_fraction=WARN_FRACTION,
    skill_dir=".claude/skills",
    hooks_file=".claude/settings.local.json",
)
NAME = FACETS.name
SKILL_DIR = FACETS.skill_dir
HOOKS_FILE = FACETS.hooks_file
HOOK_EVENTS = FACETS.hook_events
REPORTS_WINDOW = FACETS.reports_window
DEFAULT_WARN_FRACTION = FACETS.default_warn_fraction
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")


def hooks_file(repo):
    return Path(repo) / HOOKS_FILE


def hook_command(launcher, repo):
    # CLAUDE_PROJECT_DIR is set for hook commands, so the same string works on every machine.
    # The hook reads it as its repository too (see project_dir), so commands need no --repo.
    return f'python3 "$CLAUDE_PROJECT_DIR/{SKILL_DIR}/research-relay/scripts/relay.py" hook --agent {NAME}'


def project_dir(environ):
    """The project whose settings loaded the hook; the payload cwd follows every cd the session makes."""
    return environ.get("CLAUDE_PROJECT_DIR") or None


def render_hooks(command):
    return {"hooks": hook_map(command, HOOK_EVENTS)}


def install_hooks(repo, command):
    path = hooks_file(repo)
    current = read_json(path, {})  # foreign keys in settings.local.json survive untouched
    changed = merge_hooks(current.setdefault("hooks", {}), hook_map(command, HOOK_EVENTS))
    if changed:
        write_json(path, current)
    return {"hooks_file": str(path), "hooks_changed": changed}


def uninstall_hooks(repo):
    path = hooks_file(repo)
    current = read_json(path)
    if current is None:
        return {"hooks_file": str(path), "hooks_changed": False}
    return strip_hooks(path, current)


def hooks_present(repo):
    return _hooks_present(hooks_file(repo))


def hooks_installed(repo, command):
    try:
        current = read_json(hooks_file(repo), {})
    except RelayError:
        return False
    return installed(current.get("hooks"), hook_map(command, HOOK_EVENTS))


def detect_subagent(payload):
    return True if payload_subagent_id(payload) else None


def format_error(event, message):
    return _format_error(event, message, sys.modules[__name__])


def warnings(repo, policy):
    # Older relay versions wrote this key. relay cannot tell its own false from the human's, so it only reports.
    try:
        current = read_json(hooks_file(repo), {})
    except RelayError:
        return []
    if current.get("autoCompactEnabled") is False:
        return [f"{HOOKS_FILE} sets autoCompactEnabled: false; remove it to let Claude Code compact "
                "in rhizome mode."]
    return []


def block_compaction(reason):
    # Claude Code ignores continue/systemMessage on PreCompact; decision:block is the contract.
    return {"decision": "block", "reason": reason}


def read_usage(transcript_path):
    return last_value(transcript_path, _usage) if transcript_path else None


def _usage(item):
    if item["type"] != "assistant" or item.get("isSidechain"):
        return None
    usage = item["message"]["usage"]
    return {"used": sum(int(usage.get(key) or 0) for key in USAGE_KEYS),
            "window": None, "observed_at": item.get("timestamp")}
