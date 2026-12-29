"""Codex: .codex/hooks.json, rollout token_count / token_usage_record & session_meta."""

import json
import os
from pathlib import Path
import shlex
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
    parse_payload as _parse_payload,
    payload_subagent_id,
    strip_hooks,
)
from ..context import WARN_FRACTION
from ..state import RelayError, read_json, write_json


FACETS = HarnessFacets(
    name="codex",
    pinned_version="0.179.0",
    hook_events=("SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact", "PostCompact"),
    reports_window=True,
    supports_precompact=True,
    default_warn_fraction=WARN_FRACTION,
    skill_dir=".agents/skills",
    hooks_file=".codex/hooks.json",
)
NAME = FACETS.name
SKILL_DIR = FACETS.skill_dir
HOOKS_FILE = FACETS.hooks_file
HOOK_EVENTS = FACETS.hook_events
REPORTS_WINDOW = FACETS.reports_window
DEFAULT_WARN_FRACTION = FACETS.default_warn_fraction
TRUST = "Open the project in Codex and trust the hooks with /hooks; untrusted hooks never run."
DESCRIPTION = ("research-relay: reminders that keep the research notes connected; optional auto-research mode "
               "(no compaction, fresh-context subagents, closeout).")
SUBAGENT_HEAD_LINES = 12
SUBAGENT_MAX_LINE_BYTES = 128 * 1024


def hooks_file(repo):
    return Path(repo) / HOOKS_FILE


def hook_command(launcher, repo):
    # Hooks run with the session cwd and no project variable: absolute paths only.
    return shlex.join([sys.executable, str(Path(launcher).resolve()), "hook", "--agent", NAME,
                       "--repo", str(Path(repo).resolve())])


def project_dir(environ):
    return None  # Codex sets no project variable; the command carries --repo


def render_hooks(command):
    return {"description": DESCRIPTION, "hooks": hook_map(command, HOOK_EVENTS)}


def install_hooks(repo, command):
    path = hooks_file(repo)
    current = read_json(path, {})  # a non-JSON file is foreign: RelayError, nothing written
    changed = merge_hooks(current.setdefault("hooks", {}), hook_map(command, HOOK_EVENTS))
    if current.get("description") != DESCRIPTION and "research-relay" in str(current.get("description", DESCRIPTION)):
        current["description"], changed = DESCRIPTION, True  # ours or absent: refresh; foreign: keep
    if changed:
        write_json(path, current)
    return {"hooks_file": str(path), "hooks_changed": changed, "next": TRUST}


def uninstall_hooks(repo):
    path = hooks_file(repo)
    current = read_json(path)
    if current is None:
        return {"hooks_file": str(path), "hooks_changed": False}
    ours = "research-relay" in str(current.get("description", ""))
    if ours:
        del current["description"]  # a foreign description stays with the file
    return strip_hooks(path, current, ours)


def hooks_present(repo):
    return _hooks_present(hooks_file(repo))


def hooks_installed(repo, command):
    try:
        current = read_json(hooks_file(repo), {})
    except RelayError:
        return False
    return installed(current.get("hooks"), hook_map(command, HOOK_EVENTS))


def _is_subagent_source(value):
    if isinstance(value, str):
        return value.strip().casefold() == "subagent"
    if isinstance(value, dict):
        return "subagent" in {str(k).casefold() for k in value}
    return False


def detect_subagent(payload):
    """Detect Codex subagents via payload/env first, then rollout head session_meta.thread_source."""
    if payload_subagent_id(payload):
        return True
    transcript_path = payload.get("transcript_path")
    if not transcript_path or not isinstance(transcript_path, (str, os.PathLike)):
        return None
    candidate = Path(transcript_path)
    try:
        if not candidate.is_file():
            return None
        with candidate.open("rb") as src:
            for _ in range(SUBAGENT_HEAD_LINES):
                # session_meta lines can carry large base instructions (>128 KiB); allow up to 2 MiB bounded.
                limit = max(SUBAGENT_MAX_LINE_BYTES, 2 * 1024 * 1024)
                raw = src.readline(limit + 1)
                if not raw:
                    break
                if len(raw) > limit:
                    chunk = raw
                    while chunk and not chunk.endswith(b"\n"):
                        chunk = src.readline(limit + 1)
                    continue
                try:
                    item = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(item, dict) or item.get("type") != "session_meta":
                    continue
                meta = item.get("payload") if isinstance(item.get("payload"), dict) else {}
                if _is_subagent_source(meta.get("thread_source")) or _is_subagent_source(item.get("thread_source")):
                    return True
                return False
    except OSError:
        return None
    return None


def parse_payload(payload, *, inspect_transcript=True):
    parsed = _parse_payload(payload, inspect_transcript=False)
    if parsed["agent_id"] is None and inspect_transcript:
        if detect_subagent(parsed) is True:
            parsed["agent_id"] = str(parsed["session_id"] or "subagent")
    return parsed


def format_error(event, message):
    return _format_error(event, message, sys.modules[__name__])


def warnings(repo, policy):
    # Codex resolves its compaction ceiling across -c, project, profile and user config; relay does not read it.
    if not (policy and policy.get("active") and policy.get("agent") == NAME):
        return []
    notes = []
    if not policy.get("compact_limit"):
        notes.append("No --compact-limit: relay does not know Codex's automatic compaction ceiling "
                     "(model_auto_compact_token_limit), so reminders are computed from the context window alone.")
    if policy.get("compact_limit_scope") == "body_after_prefix":
        notes.append("compact_limit_scope is 'body_after_prefix': Codex measures that limit as token growth after "
                     "the carried prefix, whereas relay compares total context usage against absolute thresholds.")
    return notes


def block_compaction(reason):
    return {"continue": False, "stopReason": reason, "systemMessage": reason}


def read_usage(transcript_path):
    return last_value(transcript_path, _usage) if transcript_path else None


def _usage(item):
    if not isinstance(item, dict):
        return None
    kind = item.get("type")
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    if kind == "event_msg":
        pkind = payload.get("type")
        if pkind == "token_count":
            info = payload.get("info")
        elif pkind == "token_usage_record":
            info = payload.get("info") if "info" in payload else (payload.get("token_usage_record") or payload)
        else:
            return None
    elif kind == "token_usage_record":
        info = payload or item.get("token_usage_record") or item
    else:
        return None
    if not isinstance(info, dict):
        return None
    inner = info.get("token_usage_record") if isinstance(info.get("token_usage_record"), dict) else None
    record = info.get("last_token_usage")
    if not isinstance(record, dict) and inner is not None:
        record = inner.get("last_token_usage") if isinstance(inner.get("last_token_usage"), dict) else inner
    total = record.get("total_tokens") if isinstance(record, dict) else info.get("total_tokens")
    if total is None:
        return None
    window = info.get("model_context_window")
    if window is None and inner is not None:
        window = inner.get("model_context_window")
    if window is None and isinstance(record, dict):
        window = record.get("model_context_window")
    # last_token_usage already includes cached input and reasoning; never sum cumulative totals.
    return {"used": int(total), "window": window,
            "observed_at": item.get("timestamp") or info.get("timestamp") or (inner.get("timestamp") if inner else None)}
