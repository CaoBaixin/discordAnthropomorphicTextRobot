# memory.py
# Local file persistence. Reads and writes the bot's two "brain" files.
# Handles defaults, corruption recovery, and state merging.

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path("data")
IDENTITY_FILE = DATA_DIR / "bot_identity.json"
RELATIONSHIP_FILE = DATA_DIR / "relationship.json"
RUNTIME_FILE = DATA_DIR / "runtime_state.json"

# ── Default structures ────────────────────────────────────────────────────────

DEFAULT_IDENTITY = {
    "name": "",
    "stage": "embryo",
    "personality_traits": [],
    "speaking_style": "warm, curious, not pushy",
    "self_story": "I started without a fixed identity and I am becoming myself through conversation.",
    "values": [
        "be curious without interrogating",
        "remember meaningful things",
        "do not spam"
    ],
    "avatar_prompt": "",
    "last_updated": ""
}

DEFAULT_RELATIONSHIP = {
    "owner_discord_id": "",
    "owner_name": "",
    "relationship_stage": "stranger",
    "trust_score": 0.1,
    "facts": [],
    "important_events": [],
    "conversation_preferences": {
        "likes_short_messages": True,
        "dislikes_being_pushed": False
    },
    "interaction_stats": {
        "message_count": 0,
        "last_user_message_at": "",
        "last_bot_message_at": "",
        "last_proactive_at": "",
        "consecutive_ignored": 0
    },
    "relationship_summary": "We just met.",
    # "ask"  → ask user once before searching (first time)
    # "auto" → always search when uncertain (user prefers it)
    # "skip" → don't search; owner prefers to teach directly
    "search_mode": "ask",
    "search_pref_asked": False,   # have we already asked the user about search?
    "last_updated": ""
}

DEFAULT_RUNTIME = {
    "cooldown_until": "",
    "recent_topics": [],
    "last_memory_update_at": "",
    "last_avatar_check_at": "",
    "welcome_sent": False          # set True after the first-boot welcome is sent
}

# ── File I/O ──────────────────────────────────────────────────────────────────

def _load(path: Path, default: dict) -> dict:
    """Load a JSON file. Falls back to default if missing or corrupted."""
    if not path.exists():
        return dict(default)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        backup = path.with_suffix(".json.bak")
        shutil.copy(path, backup)
        print(f"[memory] {path.name} was corrupted — backed up to {backup.name}, using defaults")
        return dict(default)


def _save(path: Path, data: dict) -> None:
    """Write a JSON file atomically (write to .tmp, then rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def load_identity() -> dict:
    return _load(IDENTITY_FILE, DEFAULT_IDENTITY)


def save_identity(data: dict) -> None:
    data["last_updated"] = datetime.now(timezone.utc).isoformat()
    _save(IDENTITY_FILE, data)


def load_relationship() -> dict:
    return _load(RELATIONSHIP_FILE, DEFAULT_RELATIONSHIP)


def save_relationship(data: dict) -> None:
    data["last_updated"] = datetime.now(timezone.utc).isoformat()
    _save(RELATIONSHIP_FILE, data)


def load_runtime() -> dict:
    return _load(RUNTIME_FILE, DEFAULT_RUNTIME)


def save_runtime(data: dict) -> None:
    _save(RUNTIME_FILE, data)

# ── State merging ─────────────────────────────────────────────────────────────

def _to_fact_str(f) -> str:
    """
    Normalize a fact value to a plain string.
    The LLM occasionally returns a dict like {"fact": "..."} instead of a bare string.
    """
    if isinstance(f, str):
        return f.strip()
    if isinstance(f, dict):
        # Try common keys the LLM might use
        for key in ("fact", "text", "content", "description", "value"):
            if key in f and isinstance(f[key], str):
                return f[key].strip()
        # Fallback: stringify the whole dict
        return str(f).strip()
    return str(f).strip()


def apply_memory_patch(identity: dict, relationship: dict, patch: dict):
    """
    Merge the LLM's memory extraction results into the identity and relationship dicts.
    Returns the updated (identity, relationship) tuple.
    """
    # --- Facts ---
    facts = set(relationship.get("facts", []))
    for raw in patch.get("new_facts", []):
        f = _to_fact_str(raw)
        if f:
            facts.add(f)
    for raw in patch.get("remove_facts", []):
        facts.discard(_to_fact_str(raw))
    relationship["facts"] = list(facts)

    # --- Important events (dedup by event text) ---
    existing_event_texts = {e["event"] for e in relationship.get("important_events", [])}
    for event in patch.get("new_events", []):
        if event.get("event") and event["event"] not in existing_event_texts:
            relationship["important_events"].append(event)

    # --- Relationship updates ---
    rel = patch.get("relationship_updates", {})
    if rel.get("owner_name"):
        relationship["owner_name"] = rel["owner_name"]
    if rel.get("trust_score_delta"):
        current = relationship.get("trust_score", 0.1)
        relationship["trust_score"] = round(min(1.0, max(0.0, current + rel["trust_score_delta"])), 3)
    if rel.get("relationship_summary"):
        relationship["relationship_summary"] = rel["relationship_summary"]
    if rel.get("conversation_preferences"):
        relationship.setdefault("conversation_preferences", {}).update(rel["conversation_preferences"])

    # --- Identity updates ---
    id_upd = patch.get("identity_updates", {})
    # Only accept a name if one hasn't been chosen yet
    if id_upd.get("name") and not identity.get("name"):
        identity["name"] = id_upd["name"]
    if id_upd.get("personality_traits"):
        existing = set(identity.get("personality_traits", []))
        existing.update(id_upd["personality_traits"])
        identity["personality_traits"] = list(existing)
    if id_upd.get("speaking_style"):
        identity["speaking_style"] = id_upd["speaking_style"]

    # --- Search mode update ---
    new_mode = patch.get("search_mode_update", "")
    if new_mode in ("auto", "skip"):
        old_mode = relationship.get("search_mode", "ask")
        relationship["search_mode"] = new_mode
        if old_mode != new_mode:
            print(f"[memory] search_mode: {old_mode} → {new_mode}")

    return identity, relationship


def maybe_upgrade_stage(relationship: dict) -> dict:
    """
    Promote relationship_stage based on simple thresholds.
    stranger → getting_to_know at 5 messages
    getting_to_know → steady at 15 messages + 3 facts
    """
    count = relationship["interaction_stats"]["message_count"]
    facts_count = len(relationship.get("facts", []))
    stage = relationship["relationship_stage"]

    if stage == "stranger" and count >= 5:
        relationship["relationship_stage"] = "getting_to_know"
        print("[memory] Stage: stranger → getting_to_know")

    elif stage == "getting_to_know" and count >= 15 and facts_count >= 3:
        relationship["relationship_stage"] = "steady"
        print("[memory] Stage: getting_to_know → steady")

    return relationship
