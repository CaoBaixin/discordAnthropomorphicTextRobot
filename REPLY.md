# Submission Notes — Discord Companion Bot

---

## What I Built

A Discord bot that starts knowing nothing — no name, no personality, no knowledge of its owner — and builds a real relationship through conversation.

The core bet: **the files are the brain**. Every meaningful thing learned gets written to disk. Every response reads from disk. The bot's behavior is entirely a function of what it has accumulated, not a static prompt.

---

## Architecture Overview

```
bot.py          — Discord event loop + orchestration
agent.py        — All LLM calls (reply, memory, search decision, proactive)
memory.py       — File I/O, state merging, stage upgrades
proactive.py    — Proactive outreach decision logic
prompts.py      — All prompt templates in one place
search.py       — Baidu Qianfan AI Search (async)
```

**Two persistent brain files:**

- `bot_identity.json` — who the bot is: name (starts blank), personality traits, speaking style, self-story, stage
- `relationship.json` — who the owner is: known facts, upcoming events to follow up on, conversation preferences, interaction stats, relationship stage, search mode preference

Plus `runtime_state.json` for operational signals (cooldown, proactive timing).

**Per-message pipeline:**

```
1. Load both brain files
2. Heuristic check → LLM search decision (if needed)
3. If search_mode == auto: run search, inject result
4. Generate reply (LLM call 1)
5. Send reply — split into ≤2 Discord messages if needed
6. Extract memory (LLM call 2)
7. Apply patch → maybe upgrade relationship stage
8. Write both files back
```

The reason for two LLM calls: mixing reply generation with memory extraction in a single call makes both worse. The reply gets cluttered with structured output concerns; the extraction gets influenced by conversational tone. Separation keeps each prompt focused and failures isolated.

---

## Addressing the Evaluation Criteria

### Product Taste — Does it feel like a personality or a questionnaire?

The main lever here is **goal selection before each reply**. Rather than letting the LLM decide freely what to do, `choose_goal()` pre-selects one intent per turn:

- `respond_warmly` — just be present
- `ask_one_light_question` — one question, earned by context
- `follow_up` — reference a specific prior event
- `share_a_little_about_self` — reciprocity, not just extraction

This prevents the most common failure mode: a single message that both answers the user, asks two questions, and explains its own uncertainty. Each message does one thing.

For the `embryo` and `stranger` stages specifically, the system prompt describes the bot as something that "just opened its eyes" — not as a helpful assistant. The framing matters enormously. A bot that says "I'm still figuring out my name honestly" feels alive. A bot that says "I don't have a name yet, what would you like to call me?" feels like a form.

The `[NEXT]` split mechanic also contributes to naturalness. When the bot genuinely needs to do two things — acknowledge an emotion, then ask a question — it sends them as two separate Discord messages with a typing pause between. This mirrors how people actually text.

---

### Conversational Judgment — When to ask, when to respond, when to leave space

Three mechanisms control this:

**1. Emotional detection gates questions.** If the user's message contains emotional language ("tired", "stressed", "frustrated", "焦虑", etc.), the goal defaults to `respond_warmly` regardless of stage. Questions come after being present, not instead of it.

**2. Question frequency is bounded by stage and count modulo.** In the `stranger` stage, questions fire at `count % 3 == 1` (roughly one-third of turns). In `getting_to_know`, slightly more often. In `steady`, rarely. The bot can't interrogate even if it wanted to.

**3. Reciprocity is scheduled.** Every 5 messages, a `share_a_little_about_self` goal fires — because good conversations aren't one-sided. The bot wonders out loud, shares a half-formed opinion, or names something it noticed. This makes the owner feel heard rather than studied.

---

### Proactive Logic — Real reasoning, not a timer

`should_reach_out()` checks four conditions before sending anything:

1. **Not in explicit cooldown** (set after failures)
2. **Minimum gap since last proactive** — stage-dependent: 12h for `stranger`, 8h for `getting_to_know`, 48h for `steady`
3. **Progressive backoff when ignored** — 1 ignore: 24h gap, 2 ignores: 72h, 3+ ignores: 7 days
4. **A reason exists** — priority order: pending follow-up event → curiosity → soft presence

The reason is injected directly into the proactive prompt. So the bot doesn't send "hey" — it sends something like "I was thinking about what you said about your interview… how did it go?" The motivation shapes the message.

**Ignored detection** runs at each proactive check: if `last_proactive_at > last_user_message_at` and it's been over 4 hours, the bot marks that as unanswered and increments the backoff counter. When the owner comes back, the counter resets.

---

### Memory Design — Natural, not mechanical

Two principles:

**Only extract what's worth referencing later.** The memory extraction prompt explicitly rejects: greetings, temporary moods without future relevance, things already in the facts list, speculation. What it keeps: stable facts about the person, upcoming events worth following up on, conversational preferences, things that would feel warm to remember.

**Reference in natural language, not records.** The system prompt says: you may say "I remember you mentioned..." — you may not say "According to my records..." or list facts robotically. The facts are injected into the relationship block as plain bullet points, which the LLM absorbs as context rather than reads aloud.

`important_events` with `follow_up_after` timestamps enable the most natural memory pattern: asking about something specific at the right time. "How did that interview go?" lands differently a day after it was mentioned than a week later.

---

### Failure Handling — Degrade gracefully, don't crash

| Failure | Behavior |
|---------|----------|
| LLM reply fails | Returns a short in-character fallback: "（沉默了一会儿）我好像卡住了，但我还在听。" System keeps running. |
| Memory extraction fails | Silently skipped. Reply was already sent. No data loss. |
| JSON file corrupted on load | Backed up to `.bak`, defaults loaded. No crash, no data loss from other file. |
| Search API fails | Returns `""`. Reply generated without search context. Logged but not surfaced to user. |
| Proactive message fails | Logged, not retried. Next scheduled check will try again normally. |
| Owner ignores proactive messages | Progressive backoff. After 3 consecutive ignores, 7-day silence. Counter resets on any owner message. |

The files are written atomically (write to `.tmp`, then rename) to avoid partial writes on crash.

---

### Search Integration — A new capability the bot acquires

When the bot first encounters something it doesn't know, it asks the owner: "Can you teach me, or should I go look it up?" This isn't just feature design — it's a personality moment. The bot is aware of its own uncertainty and curious about how the owner wants to handle it.

Based on the response, `search_mode` updates:
- Owner says "go search" → `auto`: bot silently searches before answering going forward
- Owner says "let me teach you" → `skip`: bot relies on what the owner shares
- Owner says "you're so dumb" → also `auto`: the frustration itself is the signal

This preference is persisted in `relationship.json`. The relationship between the bot and the owner literally shapes how the bot operates.

---

## What I Would Improve With More Time

### 1. Skill system — the bot learns new capabilities through conversation

Currently the bot's capabilities are fixed at startup. A more interesting design: the bot can acquire **skills** during the relationship.

Examples:
- Owner mentions they like music → bot develops a music taste, learns to recommend songs
- Owner says they're learning to code → bot unlocks a "rubber duck" mode where it talks through problems
- Owner shares a recurring struggle → bot sets a gentle recurring check-in

Skills would be stored in `bot_identity.json` as a `skills` array. Each skill has a trigger condition (e.g., topic detected in conversation), a behavior module (e.g., specialized prompt template), and an acquisition story (how the bot describes having learned it).

This makes the relationship feel truly generative — the bot becomes more capable *because of* the specific owner, not despite them.

### 2. Timezone-aware proactive timing

The bot currently sends proactive messages on an elapsed-time basis, which means it might interrupt someone at 3am. Detecting timezone from message timestamps and biasing outreach toward waking hours would make the proactive behavior feel less robotic and more considerate.

### 3. Better memory deduplication

Current approach: exact string matching via Python `set`. Problem: "Owner enjoys hiking" and "Owner likes hiking" both persist. A lightweight similarity check (cosine distance on embeddings, or a small LLM dedup call on memory update) would keep the facts list clean and semantically coherent.

### 4. Session summary on restart

Short-term context (the recent 8-10 messages) lives in memory and resets on bot restart. For now this is acceptable — the long-term files preserve identity and facts. But a lightweight session summary written to `runtime_state.json` on shutdown would smooth the experience across restarts.

### 5. Avatar generation tied to personality crystallization

`bot_identity.json` already has an `avatar_prompt` field that the LLM populates as the bot's personality emerges. Once the bot has a stable name and 2-3 traits (typically mid `getting_to_know` stage), this prompt could trigger a DALL-E call and automatically update the bot's Discord avatar. The avatar would literally reflect who the bot has become through the relationship.

### 6. Multi-owner support

The current design assumes a single owner. A more general model: each owner gets their own `relationship_{discord_id}.json`, and `bot_identity.json` evolves across all relationships. The bot would have a consistent self across different owners while maintaining separate relationship states — the same way a person is themselves with everyone but knows different things about different friends.

---

## A Note on Simplicity

The entire implementation is ~850 lines across 6 files, with three external dependencies: `discord.py`, `openai`, `python-dotenv`.

I made this choice deliberately. The value in this kind of project is in the behavior and the judgment — how the bot paces itself, what it remembers, why it reaches out. That's entirely in the prompts and the logic that shapes them. A complex framework would obscure those decisions without improving them.

The structure is easy to change. If a prompt isn't working, it's in `prompts.py`. If the proactive logic feels wrong, it's in `proactive.py`. If a new capability needs to be added, there's a clear place for it.

---

## The Key Question

> Would you actually want this bot?

I think the answer depends on whether it passes what I'd call the **3am test**: if you got a message from this bot at 3am that said "I was thinking about what you mentioned about your dad — are you doing okay?", would it feel creepy or would it feel like someone actually cared?

The design aims for the second one. Whether it gets there is something I'd want to test with real conversation.
