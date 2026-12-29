"""Per-repository multi-harness policy (v3, read-compatible with v2/v1) and namespaced per-session state."""

from datetime import datetime, timezone
import fcntl
import hashlib
import os
from pathlib import Path
import re
import time

from . import backends, context
from .state import RelayError, lock, read_json, runtime_dir, write_json


VERSION = 3
MODES = ("rhizome", "autoresearch")
SCOPES = ("total", "body_after_prefix")


def _has_git_marker(path):
    cur = Path(path)
    try:
        st = os.stat(cur)
    except (FileNotFoundError, NotADirectoryError):
        return False
    cur = cur.resolve()
    if not os.path.isdir(cur):
        cur = cur.parent
    for parent in (cur, *cur.parents):
        try:
            os.lstat(parent / ".git")
            return True
        except (FileNotFoundError, NotADirectoryError):
            continue
    return False


def locate(cwd):
    """Runtime dir for a hook's repo/cwd, or None outside any repository.

    Unreadable paths or broken Git metadata raise instead of returning None so PreCompact fails closed.
    """
    if not cwd:
        return None
    target = Path(cwd)
    try:
        os.stat(target)
    except (FileNotFoundError, NotADirectoryError):
        return None
    try:
        return runtime_dir(target)
    except RelayError as exc:
        if "not a git repository" in str(exc).casefold() and not _has_git_marker(target):
            return None
        raise


def load(runtime):
    return read_json(Path(runtime) / "policy.json")


def _check_mode(value):
    if value not in MODES:
        raise RelayError(f"Unknown mode in policy.json: {value!r}")
    return value


def _check_scope(value):
    if value not in SCOPES:
        raise RelayError(f"Unknown compact_limit_scope in policy.json: {value!r}")
    return value


def effective(current, agent):
    """Resolve the effective policy config for `agent` across v3 and legacy v2/pre-mode files."""
    backend = backends.get(agent)
    facets = backend.FACETS
    base = {
        "active": False,
        "agent": agent,
        "mode": "rhizome",
        "context_window": None,
        "compact_limit": None,
        "compact_limit_scope": "total",
        "warn_fraction": facets.default_warn_fraction,
        "reserve": context.RESERVE,
        "checkpoint_fraction": context.CHECKPOINT_FRACTION,
        "since": None,
    }
    if not current:
        return base
    if not isinstance(current, dict):
        raise RelayError("Invalid policy.json: expected a JSON object.")
    if "active" in current and not isinstance(current["active"], bool):
        raise RelayError("Invalid policy.json: 'active' must be a boolean.")
    version = current.get("version")
    if version not in (None, 1, 2, 3):
        raise RelayError(f"Unsupported policy version in policy.json: {version!r}")
    if version == 3:
        defaults = current.get("defaults")
        agents_map = current.get("agents")
        if (defaults is not None and not isinstance(defaults, dict)) or (
            agents_map is not None and not isinstance(agents_map, dict)
        ):
            raise RelayError("Invalid v3 policy.json: 'defaults' and 'agents' must be objects.")
        defaults = defaults or {}
        agents_map = agents_map or {}
        if defaults.get("mode") is not None:
            _check_mode(defaults["mode"])
        if defaults.get("compact_limit_scope") is not None:
            _check_scope(defaults["compact_limit_scope"])
        for cfg in agents_map.values():
            if not isinstance(cfg, dict):
                raise RelayError("Invalid v3 policy.json: agent entries must be objects.")
            if "active" in cfg and not isinstance(cfg["active"], bool):
                raise RelayError("Invalid v3 policy.json: agent 'active' must be a boolean.")
            if cfg.get("mode") is not None:
                _check_mode(cfg["mode"])
            if cfg.get("compact_limit_scope") is not None:
                _check_scope(cfg["compact_limit_scope"])
        if not current.get("active"):
            return base
        agent_cfg = agents_map.get(agent)
        if agent_cfg is not None and agent_cfg.get("active") is False:
            return base
        merged = dict(base)
        for layer in (defaults, agent_cfg or {}):
            for key in ("mode", "context_window", "compact_limit", "compact_limit_scope",
                        "warn_fraction", "reserve", "checkpoint_fraction"):
                if layer.get(key) is not None:
                    merged[key] = layer[key]
        _check_mode(merged["mode"])
        _check_scope(merged["compact_limit_scope"])
        merged["active"] = True
        merged["since"] = (agent_cfg or {}).get("since") or defaults.get("since") or current.get("since")
        return merged

    # Legacy v2 / pre-mode policy: read without rewriting disk, and never leak one agent's config to another.
    legacy_mode = _check_mode(current.get("mode", "autoresearch"))
    if current.get("compact_limit_scope") is not None:
        _check_scope(current["compact_limit_scope"])
    if not current.get("active"):
        return base
    target_agent = current.get("agent")
    merged = dict(base)
    for key in ("reserve", "checkpoint_fraction"):
        if current.get(key) is not None:
            merged[key] = current[key]
    if target_agent is not None and target_agent != agent:
        merged["active"] = True
        merged["mode"] = "rhizome"
        merged["since"] = current.get("since")
        return merged
    merged["active"] = True
    merged["mode"] = legacy_mode
    merged["context_window"] = current.get("context_window")
    merged["compact_limit"] = current.get("compact_limit")
    if current.get("compact_limit_scope") is not None:
        merged["compact_limit_scope"] = current["compact_limit_scope"]
    if current.get("warn_fraction") is not None:
        merged["warn_fraction"] = current["warn_fraction"]
    merged["since"] = current.get("since")
    return merged


def is_active(current, agent=None):
    if not current or not current.get("active"):
        return False
    if agent is not None:
        return effective(current, agent)["active"]
    if current.get("version") == 3:
        return any(effective(current, name)["active"] for name in backends.NAMES)
    return True


def mode(current, agent=None):
    """Summary mode for status output (or exact effective mode when `agent` is named)."""
    if not current:
        return None
    if agent is not None:
        eff = effective(current, agent)
        return eff["mode"] if eff["active"] else None
    if current.get("version") == 3:
        for name in backends.NAMES:
            effective(current, name)  # validates schema
        if not is_active(current):
            return None
        agents_map = current.get("agents") or {}
        configured_modes = {
            cfg.get("mode") or (current.get("defaults") or {}).get("mode", "rhizome")
            for name, cfg in agents_map.items()
            if name in backends.NAMES and cfg.get("active", True)
        }
        if len(configured_modes) == 1:
            return next(iter(configured_modes))
        if len(configured_modes) > 1:
            return "mixed"
        return _check_mode((current.get("defaults") or {}).get("mode", "rhizome"))
    # A file written before modes existed meant what autoresearch means now.
    return _check_mode(current.get("mode", "autoresearch"))


def _default_block():
    return {
        "mode": "rhizome",
        "warn_fraction": context.WARN_FRACTION,
        "reserve": context.RESERVE,
        "checkpoint_fraction": context.CHECKPOINT_FRACTION,
    }


def _to_v3(existing):
    if existing is not None:
        ver = existing.get("version")
        if ver is not None and ver not in (1, 2, 3):
            raise RelayError(f"Unsupported policy version in policy.json: {ver!r}")
    if existing and existing.get("version") == 3:
        if not isinstance(existing.get("defaults", {}), dict) or not isinstance(existing.get("agents", {}), dict):
            raise RelayError("Invalid v3 policy.json structure.")
        defaults = _default_block()
        defaults.update(existing.get("defaults") or {})
        agents_map = {k: dict(v) for k, v in (existing.get("agents") or {}).items() if isinstance(v, dict)}
        return {
            "version": VERSION,
            "active": bool(existing.get("active", False)),
            "defaults": defaults,
            "agents": agents_map,
            **({k: existing[k] for k in ("since", "until") if k in existing}),
        }
    defaults = _default_block()
    agents_map = {}
    if existing:
        old_mode = _check_mode(existing.get("mode", "autoresearch"))
        old_agent = existing.get("agent")
        if old_agent in backends.NAMES:
            entry = {"active": bool(existing.get("active", True)), "mode": old_mode}
            for key in ("context_window", "compact_limit", "compact_limit_scope",
                        "warn_fraction", "reserve", "checkpoint_fraction", "since", "until"):
                if existing.get(key) is not None:
                    entry[key] = existing[key]
            agents_map[old_agent] = entry
        else:
            defaults["mode"] = old_mode
            for key in ("context_window", "compact_limit", "compact_limit_scope",
                        "warn_fraction", "reserve", "checkpoint_fraction", "since"):
                if existing.get(key) is not None:
                    defaults[key] = existing[key]
    return {
        "version": VERSION,
        "active": bool(existing.get("active", False)) if existing else False,
        "defaults": defaults,
        "agents": agents_map,
    }


def _validate_effective_ceilings(value, agent_names):
    for name in agent_names:
        eff = effective(value, name)
        if not eff or not eff.get("active"):
            continue
        win = eff.get("context_window")
        lim = eff.get("compact_limit")
        if win is not None and context.thresholds(eff) is None:
            raise RelayError(f"Nothing is left below the window for {name} after --reserve; lower --reserve.")
        if lim is not None and context.thresholds(eff, window=win or lim) is None:
            raise RelayError(f"Nothing is left below --compact-limit for {name} after --reserve; lower --reserve.")


def _validate_options(mode_name, backend, window, warn_fraction, reserve, compact_limit,
                      checkpoint_fraction, compact_limit_scope):
    if mode_name not in MODES:
        raise RelayError(f"--mode must be one of {', '.join(MODES)}.")
    if compact_limit_scope is not None and compact_limit_scope not in SCOPES:
        raise RelayError(f"--compact-limit-scope must be one of {', '.join(SCOPES)}.")
    default_fraction = backend.FACETS.default_warn_fraction if backend else context.WARN_FRACTION
    fraction = default_fraction if warn_fraction is None else warn_fraction
    if not 0.1 <= fraction <= 0.95:
        raise RelayError("--warn-fraction must be between 0.1 and 0.95.")
    step = context.CHECKPOINT_FRACTION if checkpoint_fraction is None else checkpoint_fraction
    if not 0 <= step < 1:
        raise RelayError("--checkpoint-fraction must be at least 0 and below 1.")
    res = context.RESERVE if reserve is None else reserve
    if res < 0 or any(n is not None and n <= 0 for n in (window, compact_limit)):
        raise RelayError("--window and --compact-limit must be positive, --reserve not negative.")
    if mode_name == "autoresearch" and (backend is None or (not backend.FACETS.reports_window and not window)):
        raise RelayError("--mode autoresearch needs --agent, and --window for agents that do not report "
                         "their context window (claude, antigravity).")
    return fraction, res, step


def enable(runtime, mode="rhizome", agent=None, window=None, warn_fraction=None, reserve=None,
           compact_limit=None, checkpoint_fraction=None, compact_limit_scope=None):
    backend = backends.get(agent) if agent is not None else None
    fraction, res, step = _validate_options(
        mode, backend, window, warn_fraction, reserve, compact_limit, checkpoint_fraction, compact_limit_scope
    )
    runtime = Path(runtime)
    with lock(runtime / "policy.lock"):
        ts = now()
        value = _to_v3(load(runtime))
        value["active"] = True
        value.pop("until", None)
        value["since"] = ts
        if agent is None:
            defaults = {
                "mode": mode,
                "warn_fraction": fraction,
                "reserve": res,
                "checkpoint_fraction": step,
                "since": ts,
            }
            if window is not None:
                defaults["context_window"] = window
            if compact_limit is not None:
                defaults["compact_limit"] = compact_limit
            if compact_limit_scope is not None or compact_limit is not None:
                defaults["compact_limit_scope"] = compact_limit_scope or "total"
            value["defaults"] = defaults
            _validate_effective_ceilings(value, backends.NAMES)
        else:
            entry = {"active": True, "mode": mode, "since": ts}
            if window is not None:
                entry["context_window"] = window
            if compact_limit is not None:
                entry["compact_limit"] = compact_limit
            if compact_limit_scope is not None or compact_limit is not None:
                entry["compact_limit_scope"] = compact_limit_scope or "total"
            if warn_fraction is not None or backend.FACETS.default_warn_fraction != context.WARN_FRACTION:
                entry["warn_fraction"] = fraction
            if reserve is not None:
                entry["reserve"] = res
            if checkpoint_fraction is not None:
                entry["checkpoint_fraction"] = step
            value["agents"][agent] = entry
            _validate_effective_ceilings(value, (agent,))
        write_json(runtime / "policy.json", value)
        return value


def disable(runtime, agent=None):
    if agent is not None:
        backends.get(agent)
    runtime = Path(runtime)
    with lock(runtime / "policy.lock"):
        ts = now()
        existing = load(runtime)
        if agent is None:
            value = {**(existing or {"version": VERSION, "defaults": _default_block(), "agents": {}}),
                     "active": False, "until": ts}
        else:
            value = _to_v3(existing)
            entry = dict(value["agents"].get(agent) or {})
            entry["active"] = False
            entry["until"] = ts
            value["agents"][agent] = entry
        write_json(runtime / "policy.json", value)
        return value


def _session_digest(session_id):
    text = str(session_id).strip() if session_id is not None else ""
    if not text:
        raise RelayError("session_id is required for session state.")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _legacy_session_path(runtime, session_id):
    name = re.sub(r"[^\w.-]", "_", str(session_id or "unknown"))[:128]
    return Path(runtime) / "sessions" / f"{name}.json"


def session_path(runtime, session_id, agent=None):
    if agent is not None:
        backends.get(agent)
        return Path(runtime) / "sessions" / agent / f"{_session_digest(session_id)}.json"
    digest = _session_digest(session_id)
    for name in backends.NAMES:
        candidate = Path(runtime) / "sessions" / name / f"{digest}.json"
        if candidate.is_file():
            return candidate
    return _legacy_session_path(runtime, session_id)


def session(runtime, session_id, agent=None):
    if agent is not None:
        return read_json(session_path(runtime, session_id, agent), {})
    digest = _session_digest(session_id)
    for name in backends.NAMES:
        candidate = Path(runtime) / "sessions" / name / f"{digest}.json"
        if candidate.is_file():
            return read_json(candidate, {})
    return read_json(_legacy_session_path(runtime, session_id), {})


def save_session(runtime, session_id, state, agent):
    path = session_path(runtime, session_id, agent)
    payload = {**state, "agent": agent, "session_id": str(session_id), "updated_at": now()}
    state.update(agent=agent, session_id=str(session_id), updated_at=payload["updated_at"])
    write_json(path, payload)


_DIGEST_FILENAME_RE = re.compile(r"^[0-9a-f]{24}\.json$")


def _iter_session_files(runtime):
    """Yield (agent_or_None, Path) for real, non-symlinked namespaced and legacy session JSON files."""
    folder = Path(runtime) / "sessions"
    if folder.is_symlink() or not folder.is_dir():
        return
    for name in sorted(backends.NAMES):
        sub = folder / name
        if sub.is_symlink() or not sub.is_dir():
            continue
        for path in sorted(sub.iterdir()):
            if path.is_symlink() or not path.is_file():
                continue
            if _DIGEST_FILENAME_RE.match(path.name):
                yield name, path
    for path in sorted(folder.iterdir()):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix == ".json":
            yield None, path


def sessions_view(runtime, agent=None, limit=20, all_sessions=False):
    """Return (sessions_dict, summary_dict, warnings_list) with bounded read-only legacy support."""
    if agent is not None:
        backends.get(agent)
    if limit is not None and limit < 0:
        raise RelayError("--limit must not be negative.")
    records = []
    warnings = []
    total = workers = legacy = 0
    for ns_agent, path in _iter_session_files(runtime):
        is_legacy = ns_agent is None
        if agent is not None and not all_sessions and ns_agent != agent:
            continue
        try:
            st = path.stat()
            data = read_json(path, {})
        except (RelayError, OSError):
            warnings.append(f"Skipped corrupt session file (preserved): {path}")
            continue
        rec_agent = ns_agent or data.get("agent")
        if agent is not None and all_sessions and not is_legacy and rec_agent != agent:
            continue
        total += 1
        if is_legacy:
            legacy += 1
        is_worker = data.get("is_subagent") is True
        if is_worker:
            workers += 1
        if not all_sessions and is_worker:
            continue
        sid = str(data.get("session_id") or path.stem)
        records.append((st.st_mtime, rec_agent, sid, data))

    records.sort(key=lambda item: (item[0], item[2]), reverse=True)
    if not all_sessions and limit is not None:
        records = records[:limit]

    counts = {}
    for _, _, sid, _ in records:
        counts[sid] = counts.get(sid, 0) + 1
    shown = {}
    for _, rec_agent, sid, data in records:
        key = f"{rec_agent or 'legacy'}:{sid}" if counts[sid] > 1 else sid
        if key in shown:
            key = f"{rec_agent or 'legacy'}:{sid}:{len(shown)}"
        shown[key] = data
    summary = {"total": total, "workers": workers, "legacy": legacy, "shown": len(shown)}
    return shown, summary, warnings


def sessions(runtime):
    shown, _, _ = sessions_view(runtime, all_sessions=True)
    return shown


def gc_sessions(runtime, *, apply=False, days=30, worker_days=7):
    """Scan namespaced and legacy session JSON files; remove aged unlocked files only when apply=True."""
    if days < 0 or worker_days < 0:
        raise RelayError("--days and --worker-days must not be negative.")
    now_ts = time.time()
    scanned = 0
    eligible = []
    skipped_locked = []
    preserved_corrupt = []
    for _, path in _iter_session_files(runtime):
        scanned += 1
        lock_path = path.with_suffix(".lock")
        fd = None
        try:
            if apply or lock_path.exists():
                lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600) if apply else os.open(lock_path, os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    skipped_locked.append(str(path))
                    continue
            try:
                if path.is_symlink():
                    continue
                st = path.lstat()
            except FileNotFoundError:
                continue
            try:
                data = read_json(path)
                if data is None:
                    continue
            except RelayError:
                preserved_corrupt.append(str(path))
                continue
            threshold = (worker_days if data.get("is_subagent") is True else days) * 86400
            if now_ts - st.st_mtime >= threshold:
                eligible.append(str(path))
                if apply:
                    path.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
        finally:
            if fd is not None:
                os.close(fd)  # never unlink .lock files
    return {
        "dry_run": not apply,
        "scanned": scanned,
        "eligible": len(eligible),
        "removed": len(eligible) if apply else 0,
        "files": eligible,
        "skipped_locked": skipped_locked,
        "preserved_corrupt": preserved_corrupt,
    }


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def now_precise():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
