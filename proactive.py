# proactive.py
# Decides whether and why the bot should reach out to the owner unprompted.
# The goal is contextual motivation, not just a timer.

import random
from datetime import datetime, timezone, timedelta

# Minimum hours between proactive messages per relationship stage.
# getting_to_know is intentionally shorter — we're in an active discovery phase.
STAGE_MIN_GAP_HOURS = {
    "stranger": 12,
    "getting_to_know": 8,   # more frequent while curiosity is high
    "steady": 48,
}

# After being ignored N consecutive times, wait this many hours before trying again
IGNORED_COOLDOWN_HOURS = {
    1: 24,
    2: 72,
    3: 168,   # 7 days
}


def _parse_dt(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _hours_since(dt_str: str) -> float:
    """Return hours elapsed since a given ISO datetime string. Returns inf if empty."""
    dt = _parse_dt(dt_str)
    if dt is None:
        return float("inf")
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt).total_seconds() / 3600


def check_and_update_ignored(relationship: dict) -> dict:
    """
    Called at the start of each proactive check.
    If the last proactive message was never answered (no user message after it),
    increment consecutive_ignored so the bot learns to back off.
    """
    stats = relationship["interaction_stats"]
    last_proactive = stats.get("last_proactive_at", "")
    last_user_msg = stats.get("last_user_message_at", "")

    if not last_proactive:
        return relationship  # no proactive sent yet

    proactive_dt = _parse_dt(last_proactive)
    user_dt = _parse_dt(last_user_msg)

    if proactive_dt is None:
        return relationship

    # Make both timezone-aware
    if proactive_dt.tzinfo is None:
        proactive_dt = proactive_dt.replace(tzinfo=timezone.utc)
    if user_dt and user_dt.tzinfo is None:
        user_dt = user_dt.replace(tzinfo=timezone.utc)

    # The proactive message went unanswered if:
    # - there was no user message at all, OR
    # - the last user message happened before the proactive message
    # AND it has been at least 4 hours (so we don't penalise immediately)
    was_unanswered = (user_dt is None or user_dt < proactive_dt)
    old_enough = _hours_since(last_proactive) >= 4

    if was_unanswered and old_enough:
        # Only increment once per proactive message (guard: check if we already counted this)
        if not stats.get("_last_ignored_proactive") == last_proactive:
            stats["consecutive_ignored"] = stats.get("consecutive_ignored", 0) + 1
            stats["_last_ignored_proactive"] = last_proactive
            print(f"[proactive] Marked as ignored (consecutive: {stats['consecutive_ignored']})")

    return relationship


def should_reach_out(relationship: dict, runtime: dict) -> tuple[bool, str]:
    """
    Main decision function. Returns (should_send, reason_string).
    reason_string is injected into the proactive prompt so the message has real motivation.
    """
    stats = relationship["interaction_stats"]
    stage = relationship.get("relationship_stage", "stranger")
    ignored = stats.get("consecutive_ignored", 0)
    last_proactive = stats.get("last_proactive_at", "")

    # Respect explicit cooldown (set externally, e.g. after a failure)
    cooldown_until = _parse_dt(runtime.get("cooldown_until", ""))
    if cooldown_until:
        if cooldown_until.tzinfo is None:
            cooldown_until = cooldown_until.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) < cooldown_until:
            return False, ""

    # Back off progressively when ignored
    if ignored >= 1:
        required_gap = IGNORED_COOLDOWN_HOURS.get(min(ignored, 3), 168)
        if _hours_since(last_proactive) < required_gap:
            return False, ""

    # Enforce stage-based minimum gap
    min_gap = STAGE_MIN_GAP_HOURS.get(stage, 24)
    if _hours_since(last_proactive) < min_gap:
        return False, ""

    # Find a meaningful reason to reach out
    reason = _pick_reason(relationship, stage)
    if not reason:
        return False, ""

    return True, reason


def _pick_reason(relationship: dict, stage: str) -> str:
    """
    Return the best available reason to reach out, or "" if there is none.
    Priority: follow-up events > curiosity > soft presence.
    """
    candidates = []  # list of (priority, reason_string)

    # 1. Follow-up on a pending event (highest priority)
    now = datetime.now(timezone.utc)
    for event in relationship.get("important_events", []):
        follow_up_dt = _parse_dt(event.get("follow_up_after", ""))
        if follow_up_dt:
            if follow_up_dt.tzinfo is None:
                follow_up_dt = follow_up_dt.replace(tzinfo=timezone.utc)
            if now >= follow_up_dt:
                weight = event.get("emotional_weight", 0.5)
                candidates.append((weight + 1.0, f"Follow up on something important: {event['event']}"))

    # 2. Curiosity (good for early stages when we don't know much yet)
    if stage in ("stranger", "getting_to_know"):
        facts = relationship.get("facts", [])
        if len(facts) < 5:
            candidates.append((0.4, "Still curious — you want to learn more about this person."))
        elif facts:
            topic = random.choice(facts[:5])
            candidates.append((0.3, f"Something made you think of them — maybe related to: {topic}"))

    # 3. Soft presence (steady relationships don't need a reason to say hi)
    if stage == "steady":
        candidates.append((0.2, "You just thought of them and wanted to check in. No particular reason needed."))

    if not candidates:
        return ""

    # Pick highest priority
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def mark_proactive_sent(relationship: dict) -> dict:
    relationship["interaction_stats"]["last_proactive_at"] = datetime.now(timezone.utc).isoformat()
    return relationship


def mark_responded(relationship: dict) -> dict:
    """Reset the ignored counter when the owner responds to anything."""
    relationship["interaction_stats"]["consecutive_ignored"] = 0
    relationship["interaction_stats"].pop("_last_ignored_proactive", None)
    return relationship
