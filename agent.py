# agent.py
# All LLM calls go through here.
#   1. generate_reply           — conversational response
#   2. extract_memory           — what's worth remembering
#   3. generate_proactive_message — proactive reach-out
#   4. decide_search            — should we search? what query?

import os
import json
import re
import httpx
from openai import AsyncOpenAI
from dotenv import load_dotenv
from prompts import (
    SYSTEM_PROMPT,
    REPLY_PROMPT, SEARCH_RESULT_BLOCK, SEARCH_ASK_HINT,
    MEMORY_EXTRACTION_PROMPT,
    SEARCH_DECISION_PROMPT,
    PROACTIVE_PROMPT,
    WELCOME_PROMPT, WELCOME_FALLBACK,
)

load_dotenv()

MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")

_client: AsyncOpenAI | None = None


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY") or os.getenv("ALL_PROXY")
        _client = AsyncOpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
            base_url=os.getenv("OPENAI_BASE_URL") or None,
            http_client=httpx.AsyncClient(proxy=proxy) if proxy else None,
        )
    return _client


# ── Context builders ──────────────────────────────────────────────────────────

def _identity_block(identity: dict) -> str:
    name   = identity.get("name") or "(still unnamed — still becoming)"
    stage  = identity.get("stage", "embryo")
    traits = ", ".join(identity.get("personality_traits", [])) or "(still forming)"
    style  = identity.get("speaking_style", "")
    story  = identity.get("self_story", "")
    return f"Name: {name}\nStage: {stage}\nTraits: {traits}\nStyle: {style}\nStory: {story}"


def _relationship_block(relationship: dict) -> str:
    owner   = relationship.get("owner_name") or "(unknown)"
    stage   = relationship.get("relationship_stage", "stranger")
    summary = relationship.get("relationship_summary", "We just met.")
    facts   = relationship.get("facts", [])
    trust   = relationship.get("trust_score", 0.1)

    facts_text = "\n".join(f"  - {f}" for f in facts[:10]) if facts else "  (nothing yet)"

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    pending = []
    for event in relationship.get("important_events", []):
        try:
            dt = datetime.fromisoformat(event["follow_up_after"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if now >= dt:
                pending.append(event["event"])
        except (KeyError, ValueError):
            pass

    followup_text = ""
    if pending:
        followup_text = "\nReady to follow up on:\n" + "\n".join(f"  - {e}" for e in pending[:3])

    return (
        f"Owner: {owner}\n"
        f"Stage: {stage}\n"
        f"Trust: {trust:.2f}\n"
        f"Summary: {summary}\n"
        f"What I know:\n{facts_text}"
        f"{followup_text}"
    )


# ── LLM calls ─────────────────────────────────────────────────────────────────

async def decide_search(user_message: str) -> dict:
    """
    Quick LLM call to decide whether a web search would help answer this message.
    Returns {"needed": bool, "query": str}.
    Cheap call: max_tokens=50, temperature=0.
    """
    prompt = SEARCH_DECISION_PROMPT.format(user_message=user_message)
    try:
        resp = await _get_client().chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=60,
            temperature=0,
        )
        raw = resp.choices[0].message.content.strip()
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            return json.loads(match.group())
    except Exception as e:
        print(f"[agent] decide_search failed: {e}")
    return {"needed": False, "query": ""}


async def generate_reply(
    user_message: str,
    identity: dict,
    relationship: dict,
    goal: str,
    recent_context: list,
    search_result: str = "",
    ask_search: bool = False,
) -> str:
    """
    Generate a conversational reply.

    search_result  — inject search content when search_mode == "auto"
    ask_search     — hint to the LLM to ask permission to search (first time)
    """
    context_text = "\n".join(
        f"{'Owner' if m['role'] == 'user' else 'You'}: {m['content']}"
        for m in recent_context[-8:]
    ) or "(this is the very first message)"

    # Build search block
    if search_result:
        search_block = SEARCH_RESULT_BLOCK.format(result=search_result[:800])
    else:
        search_block = ""

    # Append search-ask hint to goal if needed
    effective_goal = goal
    if ask_search and not search_result:
        effective_goal = goal + SEARCH_ASK_HINT

    user_prompt = REPLY_PROMPT.format(
        identity_block=_identity_block(identity),
        relationship_block=_relationship_block(relationship),
        goal=effective_goal,
        search_block=search_block,
        recent_context=context_text,
        user_message=user_message,
    )

    try:
        response = await _get_client().chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=200,
            temperature=0.85,
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        print(f"[agent] generate_reply failed: {e}")
        return "something got stuck on my end, but I'm still here."


async def extract_memory(
    user_message: str,
    bot_reply: str,
    identity: dict,
    relationship: dict,
) -> dict:
    """
    Extract what's worth remembering from this exchange.
    Also detects changes to search_mode based on the owner's response.
    """
    current_facts = relationship.get("facts", [])
    stage         = relationship.get("relationship_stage", "stranger")
    search_mode   = relationship.get("search_mode", "ask")

    prompt = MEMORY_EXTRACTION_PROMPT.format(
        user_message=user_message,
        bot_reply=bot_reply,
        current_facts=json.dumps(current_facts, ensure_ascii=False),
        relationship_stage=stage,
        search_mode=search_mode,
    )

    try:
        response = await _get_client().chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=600,
            temperature=0.2,
        )
        raw = response.choices[0].message.content.strip()
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            return json.loads(match.group())
    except Exception as e:
        print(f"[agent] extract_memory failed: {e}")

    return {}


async def generate_proactive_message(
    identity: dict,
    relationship: dict,
    reason: str,
) -> str | None:
    """Compose a proactive reach-out message with a real reason."""
    prompt = PROACTIVE_PROMPT.format(
        identity_block=_identity_block(identity),
        relationship_block=_relationship_block(relationship),
        reason=reason,
    )

    try:
        response = await _get_client().chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            max_tokens=120,
            temperature=0.9,
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        print(f"[agent] generate_proactive_message failed: {e}")
        return None
