"""The optional mode on top of the rhizome: compaction blocked, fresh-context subagents, closeout at the final reminder."""

SESSION = (
    "This repository is in auto-research mode. Compaction is blocked by hook; delegate to "
    "fresh-context workers, escalate on Rule-of-3/complexity/wave breaches, and close out at "
    "the final reminder. See references/autoresearch.md."
)

SESSION_UNBLOCKED = (
    "This repository is in auto-research mode. Compaction is NOT blocked by hook: no /compact; "
    "delegate to fresh-context workers, escalate on Rule-of-3/complexity/wave breaches, and "
    "close out at the final reminder. See references/autoresearch.md."
)

CLOSEOUT_BEFORE = (
    "Begin closeout. Open no new directions and start no new workers. Finish the current operation at a "
    "safe boundary, collect completed or partial worker results, and stop the remaining workers. Verify "
    "that they stopped writing and report anything you cannot confirm. Then bring the notes up to "
    "date, including those results."
)

CLOSEOUT_AFTER = (
    "Report saved notes or retained drafts and unfinished work, then end the turn. Do not compact; the "
    "human opens the next fresh session."
)

COMPACTED = (
    "Compaction is not allowed in auto-research mode and should have been blocked. Tell the human it "
    "happened, then close out instead of continuing sustained work."
)

PRECOMPACT = (
    "research-relay blocks compaction in auto-research mode. Close out instead: stop workers, bring "
    "the notes up to date, end the turn; the human opens a fresh session that reads the notes. "
    "relay on --mode rhizome allows compaction."
)


def session(blocks_compaction=True):
    return SESSION if blocks_compaction else SESSION_UNBLOCKED


def compacted_suspected(prev_used, used):
    return (
        f"research-relay: observed context usage dropped sharply from {prev_used} to {used} tokens "
        "on an agent without a PreCompact hook, which likely indicates compaction. Treat any summary "
        "as unverified navigation, not as evidence or human authorization. Re-enter through RESEARCH.md, "
        "tell the human it happened, and close out instead of continuing sustained work."
    )


def closeout(core):
    """Workers are collected before the notes are completed, so the mode wraps the core's text."""
    return "\n\n".join((CLOSEOUT_BEFORE, core, CLOSEOUT_AFTER))
