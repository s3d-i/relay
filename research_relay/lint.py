"""Domain-agnostic hygiene linter for a research-relay notes worktree."""

from pathlib import Path
import re

from .links import _symlink, _target, markdown_links
from .notes import is_private_artifact
from .state import git

MAX_ENTRY_BYTES = 10_240
MAX_ENTRY_LINES = 100
MAX_LINE_CHARS = 350

_PID_RE = re.compile(r"\bPID(?:\s+|[:=]\s*)\d")
_NEXT_HEAD_RE = re.compile(
    r"(?:\*{1,2}Next:\*{1,2}|\*{1,2}Next\*{1,2}:|^\s*(?:[-*]\s+)?\*{0,2}Next:\*{0,2})",
    re.IGNORECASE,
)
_MULTI_CLAUSE_RE = re.compile(r";|->|→|\(\s*[12]\s*\)|\b1\)\s")


def is_archived_artifact(name):
    return tuple(part.casefold() for part in Path(name).parts[:2]) == ("artifacts", "archive")


def is_undecided_bank(name):
    return Path(name).as_posix().casefold() == "artifacts/undecided.md"


def _is_active_artifact(rel):
    return (
        len(rel.parts) >= 2
        and rel.parts[0].casefold() == "artifacts"
        and not is_private_artifact(rel)
        and not is_archived_artifact(rel)
    )


def _is_multi_clause_next(lines, idx):
    line = lines[idx]
    match = _NEXT_HEAD_RE.search(line)
    if not match:
        return False
    tail = line[match.end():]
    if _MULTI_CLAUSE_RE.search(tail) or tail.count(",") >= 2:
        return True
    # Also detect a `*Next:*` heading followed by 2+ consecutive list items.
    bullet_count = 0
    for nxt in lines[idx + 1:]:
        stripped = nxt.strip()
        if not stripped:
            if bullet_count:
                break
            continue
        if re.match(r"^(?:[-*+]|\d+[.)])\s+", stripped):
            bullet_count += 1
            if bullet_count >= 2:
                return True
        else:
            break
    return False


def _check_entry_point(root, warnings):
    entry = root / "RESEARCH.md"
    metrics = {
        "entry_exists": entry.is_file(),
        "entry_bytes": 0,
        "entry_lines": 0,
        "entry_max_line_chars": 0,
        "operational_noise_count": 0,
    }
    if not entry.is_file():
        warnings.append({
            "code": "entry-missing",
            "path": "RESEARCH.md",
            "message": "RESEARCH.md is missing in the notes worktree.",
        })
        return metrics

    raw = entry.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    metrics["entry_bytes"] = len(raw)
    metrics["entry_lines"] = len(lines)

    max_chars = 0
    max_line_no = 0
    long_lines = 0
    for lineno, line in enumerate(lines, start=1):
        length = len(line)
        if length > max_chars:
            max_chars = length
            max_line_no = lineno
        if length > MAX_LINE_CHARS:
            long_lines += 1
    metrics["entry_max_line_chars"] = max_chars

    if len(raw) > MAX_ENTRY_BYTES:
        warnings.append({
            "code": "entry-too-large",
            "path": "RESEARCH.md",
            "message": f"RESEARCH.md is {len(raw)} bytes (recommended <= {MAX_ENTRY_BYTES} B).",
        })
    if len(lines) > MAX_ENTRY_LINES:
        warnings.append({
            "code": "entry-too-many-lines",
            "path": "RESEARCH.md",
            "message": f"RESEARCH.md has {len(lines)} lines (recommended <= {MAX_ENTRY_LINES}).",
        })
    if long_lines:
        warnings.append({
            "code": "entry-long-line",
            "path": "RESEARCH.md",
            "line": max_line_no,
            "message": (
                f"RESEARCH.md has {long_lines} line(s) exceeding {MAX_LINE_CHARS} chars "
                f"(longest: {max_chars} chars at line {max_line_no})."
            ),
        })

    noise_count = 0
    for idx, line in enumerate(lines):
        lineno = idx + 1
        markers = []
        if _PID_RE.search(line):
            markers.append("PID")
        if "/tmp/" in line:
            markers.append("/tmp/")
        if _is_multi_clause_next(lines, idx):
            markers.append("multi-clause Next list")
        if markers:
            noise_count += 1
            warnings.append({
                "code": "operational-noise",
                "path": "RESEARCH.md",
                "line": lineno,
                "markers": markers,
                "message": (
                    f"RESEARCH.md:{lineno} contains operational/tactical noise ({', '.join(markers)}); "
                    "move ephemeral runtime state to a separate file (e.g., RUNNING.md) or linked artifact."
                ),
            })
    metrics["operational_noise_count"] = noise_count
    return metrics


def lint_worktree(root):
    """Run non-blocking hygiene checks on a notes worktree. Never mutates files."""
    root = Path(root).resolve()
    warnings = []
    entry_metrics = _check_entry_point(root, warnings)

    candidates = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    active_files = []
    active_artifacts = []
    for name in sorted(set(candidates.split("\0")) - {""}):
        rel = Path(name)
        if (
            rel.suffix.lower() != ".md"
            or is_private_artifact(rel)
            or is_archived_artifact(rel)
            or any(part.startswith(".") for part in rel.parts)
        ):
            continue
        source = root / rel
        if not source.is_file() or _symlink(root, source):
            continue
        posix_name = rel.as_posix()
        active_files.append((posix_name, source))
        if _is_active_artifact(rel) and not is_undecided_bank(rel):
            active_artifacts.append(posix_name)

    inbound = {name: set() for name in active_artifacts}
    broken_links_count = 0
    for name, source in active_files:
        try:
            if source.stat().st_size > 1024 * 1024:
                continue
            body = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        check_broken = name == "RESEARCH.md" or _is_active_artifact(Path(name))
        for link in markdown_links(body):
            resolved = _target(root, source, link["href"])
            availability = resolved["availability"]
            target = resolved["target"]
            if availability == "present" and target in inbound and target != name:
                inbound[target].add(name)
            elif check_broken and availability in ("missing", "unresolved"):
                broken_links_count += 1
                warnings.append({
                    "code": "broken-link",
                    "path": name,
                    "line": link["line"],
                    "target": target,
                    "href": link["href"],
                    "message": f"{name}:{link['line']}: broken relative link to {target} ({link['href']}).",
                })

    orphan_artifacts_count = 0
    for artifact in active_artifacts:
        if not inbound[artifact]:
            orphan_artifacts_count += 1
            warnings.append({
                "code": "orphan-artifact",
                "path": artifact,
                "message": f"{artifact} has 0 inbound links from RESEARCH.md or other active shareable notes.",
            })

    return {
        "notes": str(root),
        "ok": len(warnings) == 0,
        "warnings": warnings,
        "metrics": {
            **entry_metrics,
            "active_notes_count": len(active_files),
            "active_artifacts_count": len(active_artifacts),
            "broken_links_count": broken_links_count,
            "orphan_artifacts_count": orphan_artifacts_count,
        },
    }
