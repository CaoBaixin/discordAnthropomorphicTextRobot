# bot.py
# Entry point. Handles Discord events, orchestrates the conversation pipeline,
# and runs the background proactive-messaging loop.

import os
import asyncio
from datetime import datetime, timezone, timedelta
from collections import deque

import discord
from dotenv import load_dotenv

from memory import (
    load_identity, save_identity,
    load_relationship, save_relationship,
    load_runtime, save_runtime,
    apply_memory_patch, maybe_upgrade_stage,
)
from agent import generate_reply, extract_memory, generate_proactive_message, decide_search
from search import search as do_search
from prompts import REPLY_SPLIT
from proactive import (
    should_reach_out, check_and_update_ignored,
    mark_proactive_sent, mark_responded,
    _parse_dt,
)

load_dotenv()

DISCORD_TOKEN         = os.getenv("DISCORD_TOKEN")
OWNER_DISCORD_ID      = os.getenv("OWNER_DISCORD_ID")
PROACTIVE_CHANNEL_ID  = os.getenv("PROACTIVE_CHANNEL_ID")
PROACTIVE_CHECK_INTERVAL = int(os.getenv("PROACTIVE_CHECK_INTERVAL_MINUTES", "60")) * 60

# aiohttp does NOT auto-read HTTP_PROXY / HTTPS_PROXY — pass it explicitly.
PROXY = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY") or os.getenv("ALL_PROXY")

# Short-term context (in-memory, resets on restart; long-term memory lives in files)
recent_messages: deque = deque(maxlen=10)

intents = discord.Intents.default()
intents.message_content = True
bot = discord.Client(intents=intents, proxy=PROXY)


# ── Search heuristic ──────────────────────────────────────────────────────────

# Quick local check before calling the LLM to decide search.
# Keeps most messages from triggering an extra API call.
_SEARCH_TRIGGERS = [
    "什么是", "是什么", "谁是", "怎么", "为什么", "哪里", "哪个", "几时",
    "什么时候", "怎样", "如何", "有没有", "知道吗", "听说", "据说", "讲讲",
    "what is", "who is", "how does", "how do", "why", "where is",
    "when did", "tell me about", "do you know", "what about", "heard of",
]

def _might_need_search(text: str) -> bool:
    low = text.lower()
    return any(t in low for t in _SEARCH_TRIGGERS) or "?" in text or "？" in text


# ── Goal selection ────────────────────────────────────────────────────────────

def choose_goal(user_message: str, relationship: dict) -> str:
    stage   = relationship.get("relationship_stage", "stranger")
    facts   = relationship.get("facts", [])
    count   = relationship["interaction_stats"].get("message_count", 0)
    ignored = relationship["interaction_stats"].get("consecutive_ignored", 0)

    # Owner came back after silence — just be natural, don't make it awkward
    if ignored > 0:
        return "respond_warmly — they came back after some silence, just be present"

    # Pending follow-up?
    now = datetime.now(timezone.utc)
    for event in relationship.get("important_events", []):
        try:
            dt = _parse_dt(event.get("follow_up_after", ""))
            if dt:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if now >= dt:
                    return f"follow_up — naturally ask how it went: {event['event']}"
        except Exception:
            pass

    # Emotional content — be present first
    emotional_words = [
        "stressed", "tired", "excited", "worried", "scared", "nervous",
        "happy", "sad", "frustrated", "overwhelmed", "anxious",
        "疲惫", "累", "开心", "难过", "担心", "紧张", "兴奋", "压力", "焦虑", "烦",
    ]
    if any(w in user_message.lower() for w in emotional_words):
        return "respond_warmly — they're sharing feelings; be present before asking anything"

    # ── stranger stage: curious but gentle ──────────────────────────────────
    if stage == "stranger":
        if count == 1:
            return "respond_warmly — first ever message, just be present and warm, maybe wonder out loud who they are"
        if count % 3 == 1 and len(facts) < 6:
            return "ask_one_light_question — still getting to know each other, keep it casual"
        if count % 5 == 3:
            return "share_a_little_about_self — wonder out loud about your own identity, invite them to share too"
        return "respond_warmly"

    # ── getting_to_know stage: more active, ask about name/preferences ───────
    if stage == "getting_to_know":
        owner_name = relationship.get("owner_name", "")
        has_nickname = any("叫" in f or "名字" in f or "call" in f.lower() for f in facts)

        # First few messages in this stage: ask what they want to call you
        if count <= 7 and not identity_has_name(relationship):
            return "ask_one_light_question — you're curious what they'd like to call you, ask naturally"
        # Ask about a nickname for the owner if we don't have one yet
        if not has_nickname and count % 4 == 2:
            return "ask_one_light_question — ask what you should call them, feel free to be a bit playful"
        # Other questions about their life
        if count % 3 == 1:
            return "ask_one_light_question — deepen the connection, ask about something specific they mentioned"
        if count % 5 == 3:
            return "share_a_little_about_self — you're forming opinions and feelings now, share a small one"
        return "respond_warmly"

    # ── steady stage: less questions, more presence ──────────────────────────
    if count % 6 == 3:
        return "share_a_little_about_self — you have a self now, share a reaction or observation"
    return "respond_warmly — just be there, contextually"


def identity_has_name(relationship: dict) -> bool:
    """Check if a name for the bot has emerged yet via facts or relationship."""
    facts = relationship.get("facts", [])
    return any("叫" in f or "name" in f.lower() or "名字" in f for f in facts)


# ── Discord events ────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    print(f"[bot] Ready — logged in as {bot.user} (id: {bot.user.id})")
    bot.loop.create_task(proactive_loop())


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # Access control: if OWNER_DISCORD_ID is set, only respond to that user.
    # Otherwise the first person to message becomes the owner.
    if OWNER_DISCORD_ID and str(message.author.id) != OWNER_DISCORD_ID:
        return

    # ── Load state ────────────────────────────────────────────────────────────
    identity     = load_identity()
    relationship = load_relationship()
    runtime      = load_runtime()

    if not relationship.get("owner_discord_id"):
        relationship["owner_discord_id"] = str(message.author.id)
        relationship["owner_name"]        = message.author.display_name
        print(f"[bot] Owner set: {message.author.display_name} ({message.author.id})")

    relationship["interaction_stats"]["message_count"]        += 1
    relationship["interaction_stats"]["last_user_message_at"]  = datetime.now(timezone.utc).isoformat()
    relationship = mark_responded(relationship)

    goal         = choose_goal(message.content, relationship)
    search_mode  = relationship.get("search_mode", "ask")
    search_pref_asked = relationship.get("search_pref_asked", False)

    # ── Search decision ───────────────────────────────────────────────────────
    search_result = ""
    ask_search    = False

    if _might_need_search(message.content):
        decision = await decide_search(message.content)

        if decision.get("needed"):
            if search_mode == "auto":
                # Search silently and inject result into reply
                query = decision.get("query", message.content)
                search_result = await do_search(query)
                print(f"[bot] Auto-searched: {query!r}")

            elif search_mode == "ask" and not search_pref_asked:
                # First time: let the reply ask the user for permission
                ask_search = True
                relationship["search_pref_asked"] = True
                print("[bot] Asking user about search preference")

    # ── Generate reply ────────────────────────────────────────────────────────
    reply = await generate_reply(
        user_message   = message.content,
        identity       = identity,
        relationship   = relationship,
        goal           = goal,
        recent_context = list(recent_messages),
        search_result  = search_result,
        ask_search     = ask_search,
    )

    # ── Send reply (1 or 2 messages) ─────────────────────────────────────────
    parts = [p.strip() for p in reply.split(REPLY_SPLIT) if p.strip()][:2]

    for i, part in enumerate(parts):
        if i > 0:
            await asyncio.sleep(1)   # natural pause between the two messages
        async with message.channel.typing():
            await asyncio.sleep(0.6)
        await message.channel.send(part)

    relationship["interaction_stats"]["last_bot_message_at"] = datetime.now(timezone.utc).isoformat()

    recent_messages.append({"role": "user", "content": message.content})
    # Add each sent part separately so context reflects what the owner actually saw
    for part in parts:
        recent_messages.append({"role": "assistant", "content": part})

    # ── Extract memory ────────────────────────────────────────────────────────
    # Pass the full raw reply so memory extraction sees both parts in context
    full_reply = " ".join(parts)
    patch = await extract_memory(
        user_message = message.content,
        bot_reply    = full_reply,
        identity     = identity,
        relationship = relationship,
    )
    if patch:
        identity, relationship = apply_memory_patch(identity, relationship, patch)

    relationship = maybe_upgrade_stage(relationship)

    # ── Persist ───────────────────────────────────────────────────────────────
    save_identity(identity)
    save_relationship(relationship)
    save_runtime(runtime)


# ── Proactive loop ────────────────────────────────────────────────────────────

async def proactive_loop():
    await bot.wait_until_ready()

    if not PROACTIVE_CHANNEL_ID:
        print("[proactive] PROACTIVE_CHANNEL_ID not set — disabled")
        return

    channel_id = int(PROACTIVE_CHANNEL_ID)
    print(f"[proactive] Loop started, checking every {PROACTIVE_CHECK_INTERVAL // 60} minutes")

    while not bot.is_closed():
        await asyncio.sleep(PROACTIVE_CHECK_INTERVAL)
        try:
            relationship = load_relationship()
            runtime      = load_runtime()

            relationship = check_and_update_ignored(relationship)
            should_send, reason = should_reach_out(relationship, runtime)
            if not should_send:
                continue

            channel = bot.get_channel(channel_id)
            if channel is None:
                print(f"[proactive] Channel {channel_id} not found")
                continue

            identity = load_identity()
            msg = await generate_proactive_message(identity, relationship, reason)
            if not msg:
                continue

            await channel.send(msg)
            relationship = mark_proactive_sent(relationship)
            save_relationship(relationship)
            print(f"[proactive] Sent. Reason: {reason}")

        except Exception as e:
            print(f"[proactive] Error: {e}")
            # Set a 1-hour cooldown so the loop doesn't retry immediately on every tick
            try:
                runtime = load_runtime()
                runtime["cooldown_until"] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
                save_runtime(runtime)
            except Exception:
                pass


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise ValueError("DISCORD_TOKEN is not set in .env")
    bot.run(DISCORD_TOKEN)
