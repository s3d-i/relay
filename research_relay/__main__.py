import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import __version__, backends, hooks, install, links, lint, notes, policy
from .state import RelayError, runtime_dir


def parser():
    p = argparse.ArgumentParser(
        prog="relay", description="Research notes on a <user>/relay-notes branch; hooks that remind the agent "
        "to keep them current as context grows. Optional auto-research mode: no compaction, fresh-context "
        "subagents, closeout before the context wall.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    agent = dict(choices=backends.NAMES, metavar=f"{{{','.join(backends.NAMES)}}}")
    q = sub.add_parser("install", help="symlink the skill, add ignore rules, write the hooks file")
    q.add_argument("--repo", default=".")
    q.add_argument("--agent", required=True, **agent)
    q.add_argument("--uninstall", action="store_true", help="remove the skill symlink and relay's hook entries")
    q.add_argument("--print", action="store_true", help="print the hooks JSON instead of installing")
    q = sub.add_parser("on", help="activate the policy for this repository (per agent or defaults)")
    q.add_argument("--repo", default=".")
    q.add_argument("--mode", choices=policy.MODES, default="rhizome",
                   help="rhizome: reminders only (default); autoresearch: also block compaction and "
                        "inherited-context subagents, and close out at the final reminder")
    q.add_argument("--agent", **agent)
    q.add_argument("--window", type=int, help="context window in tokens (default: what the transcript reports)")
    q.add_argument("--compact-limit", type=int, help="the agent's own compaction ceiling, if below the window")
    q.add_argument("--compact-limit-scope", choices=policy.SCOPES,
                   help="how --compact-limit is measured: total (default) or body_after_prefix")
    q.add_argument("--warn-fraction", type=float, help="final reminder at this fraction of the ceiling (default 0.75)")
    q.add_argument("--reserve", type=int, help="tokens the final reminder leaves free at least (default 100000)")
    q.add_argument("--checkpoint-fraction", type=float,
                   help="a reminder every this fraction of the ceiling in growth (default 0.2; 0 turns them off)")
    q = sub.add_parser("off", help="deactivate the policy globally or for --agent (file kept)")
    q.add_argument("--repo", default=".")
    q.add_argument("--agent", **agent, help="deactivate only this harness without disabling other harnesses")
    q = sub.add_parser("status", help="policy, hooks files, bounded session usage, notes; exit 2 when inactive")
    q.add_argument("--repo", default=".")
    q.add_argument("--agent", **agent, help="inspect effective status and sessions for one agent")
    q.add_argument("--limit", type=int, default=20, help="maximum recent main sessions to show (default 20)")
    q.add_argument("--all-sessions", action="store_true",
                   help="show all sessions including workers and legacy files without --limit")
    q = sub.add_parser("sessions", help="gc aged inactive session files")
    q.add_argument("action", choices=("gc",))
    q.add_argument("--repo", default=".")
    gc_mode = q.add_mutually_exclusive_group()
    gc_mode.add_argument("--dry-run", action="store_true",
                         help="report eligible session files without deleting them (default)")
    gc_mode.add_argument("--apply", action="store_true", help="delete eligible unlocked session files")
    q.add_argument("--days", type=float, default=30,
                   help="age threshold in days for main sessions (default 30)")
    q.add_argument("--worker-days", type=float, default=7,
                   help="age threshold in days for subagent sessions (default 7)")
    q = sub.add_parser("hook", help="hook entry point: payload JSON on stdin, output JSON on stdout")
    q.add_argument("--agent", required=True, **agent)
    q.add_argument("--repo", help="the repository the hook belongs to (default: $CLAUDE_PROJECT_DIR for claude, "
                                  "else the payload cwd)")
    q = sub.add_parser("notes", help="init | status | links | lint | commit on the relay-notes worktree; "
                                     "attach | detach to keep this repository's notes in another repository")
    q.add_argument("action", choices=("init", "status", "links", "lint", "commit", "attach", "detach"))
    q.add_argument("--repo", default=".")
    q.add_argument("--to", metavar="REPO", help="attach: the repository that holds the notes (default: --repo)")
    q.add_argument("--branch", help="attach: the notes branch there, ending in relay-notes "
                                    "(default: that repository's <git user>/relay-notes)")
    q.add_argument("--path", action="append", default=[],
                   help="reviewed file to commit, or one links query file (default RESEARCH.md)")
    q.add_argument("-m", "--message", default="")
    q.add_argument("--from", dest="source", metavar="REF",
                   help="init: continue this existing notes branch (e.g. origin/relay-notes) under your own name")
    q.add_argument("--fresh", action="store_true", help="init: start empty although notes branches exist")
    q.add_argument("--strict", action="store_true", help="lint: exit 1 if any hygiene warnings are found")
    return p


def status(repo, agent=None, limit=20, all_sessions=False):
    runtime = runtime_dir(repo)
    current = policy.load(runtime)
    active = policy.is_active(current, agent)
    current_mode = policy.mode(current, agent) if active else None
    agents_summary = {}
    for name in backends.NAMES:
        eff = policy.effective(current, name)
        agents_summary[name] = {
            key: eff[key]
            for key in ("active", "mode", "context_window", "compact_limit", "compact_limit_scope",
                        "warn_fraction", "reserve", "checkpoint_fraction")
        }
    shown_sessions, session_summary, session_warnings = policy.sessions_view(
        runtime, agent=agent, limit=limit, all_sessions=all_sessions
    )
    try:
        found = notes.inspect(repo)
    except RelayError as exc:  # a notes problem must not hide the policy
        found = {"error": str(exc)}
    return {
        "policy": current,
        "active": active,
        "mode": current_mode,
        "agents": agents_summary,
        "warnings": install.warnings(repo, current, agent=agent) + session_warnings + notes.warnings(repo),
        "hooks": install.hooks_status(repo),
        "session_summary": session_summary,
        "sessions": shown_sessions,
        "notes": found,
    }


def switch_on(args):
    runtime = runtime_dir(args.repo)
    before = policy.load(runtime)
    was = policy.mode(before, args.agent) if policy.is_active(before, args.agent) else None
    stored = policy.enable(
        runtime, args.mode, args.agent, args.window, args.warn_fraction, args.reserve,
        args.compact_limit, args.checkpoint_fraction, args.compact_limit_scope,
    )
    if args.agent is not None:
        eff = policy.effective(stored, args.agent)
        view = {
            "mode": eff["mode"],
            "agent": args.agent,
            "context_window": eff["context_window"],
            "compact_limit": eff["compact_limit"],
            "compact_limit_scope": eff["compact_limit_scope"],
            "warn_fraction": eff["warn_fraction"],
            "reserve": eff["reserve"],
            "checkpoint_fraction": eff["checkpoint_fraction"],
        }
    else:
        defs = stored["defaults"]
        view = {
            "mode": defs["mode"],
            "agent": None,
            "context_window": defs.get("context_window"),
            "compact_limit": defs.get("compact_limit"),
            "compact_limit_scope": defs.get("compact_limit_scope", "total"),
            "warn_fraction": defs["warn_fraction"],
            "reserve": defs["reserve"],
            "checkpoint_fraction": defs["checkpoint_fraction"],
        }
    return {
        **stored,
        **view,
        **({"previous_mode": was} if was and was != view["mode"] else {}),
        "warnings": install.warnings(args.repo, stored, agent=args.agent),
    }


def notes_command(args):
    if (args.to or args.branch) and args.action != "attach":
        raise RelayError("--to and --branch belong to notes attach.")
    if args.strict and args.action != "lint":
        raise RelayError("--strict belongs to notes lint.")
    if args.action == "attach":
        return notes.attach(args.repo, args.to, args.branch)
    if args.action == "detach":
        return notes.detach(args.repo)
    if args.action == "init":
        return notes.init(args.repo, args.source, args.fresh)
    if args.action == "status":
        return notes.inspect(args.repo)
    if args.action == "links":
        path = notes.locate(args.repo)
        if path is None:
            raise RelayError("No notes worktree. Run notes status/init first.")
        if len(args.path) > 1:
            raise RelayError("Query one notes file at a time with --path.")
        return links.neighborhood(path, args.path[0] if args.path else "RESEARCH.md")
    if args.action == "lint":
        path = notes.locate(args.repo)
        if path is None:
            raise RelayError("No notes worktree. Run notes status/init first.")
        return lint.lint_worktree(path)
    return notes.commit(args.repo, args.path, args.message)


def hook(agent, repo):
    backend = backends.get(agent)
    try:
        payload = json.load(sys.stdin)
    except ValueError as exc:
        payload = f"unreadable payload: {exc}"  # handle() reports a non-object as a failure
    return hooks.handle(payload, backend, repo or backend.project_dir(os.environ))


def main(argv=None):
    args = parser().parse_args(argv)
    if args.cmd == "hook":
        print(json.dumps(hook(args.agent, args.repo), ensure_ascii=False))
        return 0  # decisions travel in the JSON; a non-zero exit would mean "hook broken"
    code = 0
    try:
        if args.cmd == "install":
            backend = backends.get(args.agent)
            if args.print:
                try:
                    repo = install.toplevel(args.repo)
                except RelayError:
                    repo = Path(args.repo).resolve()  # printing writes nothing; the command only names it
                value = backend.render_hooks(backend.hook_command(install.LAUNCHER, repo))
            else:
                value = install.install(args.repo, args.agent, args.uninstall)
        elif args.cmd == "on":
            value = switch_on(args)
        elif args.cmd == "off":
            value = policy.disable(runtime_dir(args.repo), args.agent)
        elif args.cmd == "status":
            value = status(args.repo, args.agent, args.limit, args.all_sessions)
            code = 0 if value["active"] else 2
        elif args.cmd == "sessions":
            value = policy.gc_sessions(runtime_dir(args.repo), apply=args.apply,
                                       days=args.days, worker_days=args.worker_days)
        else:
            value = notes_command(args)
            if args.cmd == "notes" and args.action == "lint" and args.strict and not value["ok"]:
                code = 1
        print(json.dumps(value, ensure_ascii=False, indent=2))
    except (RelayError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
