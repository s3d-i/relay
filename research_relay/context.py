"""Context thresholds and one session's reminder state. Pure functions: no files, no hook shapes."""

from datetime import datetime, timezone
import re

WARN_FRACTION = 0.75
RESERVE = 100_000
CHECKPOINT_FRACTION = 0.2
STATE_KEYS = ("baseline", "final_sent", "last_usage", "last_observed_at", "last_final", "fresh_after")
_ISO_FRAC_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|z|[+-]\d{2}:\d{2})?$")


def _parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    m = _ISO_FRAC_RE.match(value.strip())
    if m:
        base, frac, tz = m.groups()
        if frac is not None:
            frac = (frac[:6]).ljust(6, "0")
            base = f"{base}.{frac}"
        if tz in ("Z", "z"):
            tz = "+00:00"
        text = f"{base}{tz or ''}"
    else:
        text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _compare_ts(a, b):
    da, db = _parse_ts(a), _parse_ts(b)
    if da is not None and db is not None:
        return -1 if da < db else (1 if da > db else 0)
    return None


def is_stale(state, used, observed_at):
    """True when `observed_at` is behind `fresh_after`, older than `last_observed_at`, or a duplicate read."""
    fresh_after = state.get("fresh_after")
    obs_dt = _parse_ts(observed_at)
    if fresh_after is not None:
        if obs_dt is None:
            return True  # suppress undated or malformed observations behind a compaction boundary
        cmp_fresh = _compare_ts(observed_at, fresh_after)
        if cmp_fresh is None or cmp_fresh <= 0:
            return True
    if obs_dt is None:
        return False
    last_obs = state.get("last_observed_at")
    if last_obs is None:
        return False
    cmp = _compare_ts(observed_at, last_obs)
    if cmp is None:
        return False
    if cmp < 0:
        return True
    if cmp == 0:
        last_used = (state.get("last_usage") or {}).get("used")
        return last_used is None or used == last_used
    return False


def thresholds(policy, window=None):
    """{"ceiling", "final", "step"}; None without a window or without room above the reserve.

    An explicit policy window wins over the transcript's. The ceiling is what a session can
    reach: the window, or the host's own compaction limit when that is lower. Both the
    fraction and the reserve are measured against it.
    """
    window = policy.get("context_window") or window
    if not window:
        return None
    limit = policy.get("compact_limit")
    ceiling = min(window, limit) if limit else window
    final = int(min(policy.get("warn_fraction", WARN_FRACTION) * ceiling,
                    ceiling - policy.get("reserve", RESERVE)))
    if final <= 0:
        return None
    step = int(policy.get("checkpoint_fraction", CHECKPOINT_FRACTION) * ceiling)
    return {"ceiling": ceiling, "final": final, "step": step}


def replaced(state, now=None):
    """The context was compacted or cleared: earlier usage says nothing about the new one."""
    prev_obs = state.get("last_observed_at")
    prev_fresh = state.get("fresh_after")
    for key in STATE_KEYS:
        state.pop(key, None)
    if now is not None and _parse_ts(now) is not None:
        bound = now
        for earlier in (prev_obs, prev_fresh):
            if earlier is not None and (_compare_ts(earlier, bound) or 0) > 0:
                bound = earlier
        state["fresh_after"] = bound


def observe(state, used, limits, observed_at=None):
    """Judge one usage observation and update `state`.

    Returns None, ("checkpoint", growth since the last reminder) or ("final", used). A final
    reminder replaces a checkpoint due at the same time; after it, a reminder comes every step.
    """
    if is_stale(state, used, observed_at):
        return None
    baseline = state.get("baseline")
    if baseline is None or used < baseline:
        baseline = used  # first observation, or usage went down
    sent = state.get("final_sent", False)
    last_final = state.get("last_final")
    if last_final is not None and last_final != limits["final"]:
        if used < limits["final"] or limits["final"] < last_final:
            sent = False
    if sent and used < limits["final"] - limits["ceiling"] // 10:
        sent = False  # a large drop with no compaction event (a rewind, a missed event) re-arms
    result = None
    if used >= limits["final"] and not sent:
        sent, result = True, ("final", used)
    elif limits["step"] and used - baseline >= limits["step"]:
        result = ("checkpoint", used - baseline)
    if result:
        baseline = used
    state["baseline"] = baseline
    state["final_sent"] = sent
    state["last_final"] = limits["final"]
    if observed_at is not None and _parse_ts(observed_at) is not None:
        state["last_observed_at"] = observed_at
    return result
