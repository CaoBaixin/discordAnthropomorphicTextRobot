# Discord Companion Bot

A Discord bot that starts knowing nothing about itself or its owner, and through natural conversation
gradually develops a personality, learns about the owner, and reaches out proactively.

---

## What It Does

- **Starts fresh** — no name, no personality, no knowledge of who you are
- **Learns through conversation** — picks up facts, preferences, emotional context
- **Remembers the right things** — selective memory, referenced naturally ("I remember you mentioned...")
- **Evolves over time** — relationship moves through stages: `stranger → getting_to_know → steady`
- **Reaches out proactively** — with actual motivation (follow-ups, curiosity), not just a timer
- **Backs off when ignored** — progressive cooldown so it never spams

---

## Architecture

```
discord_robot/
├── bot.py          Main loop — Discord events + orchestration
├── agent.py        LLM calls (reply generation + memory extraction)
├── memory.py       File I/O — reads/writes the bot's persistent "brain"
├── proactive.py    Decides when and why to reach out proactively
├── prompts.py      All prompt templates in one place
└── data/           Created automatically on first run
    ├── bot_identity.json    Who the bot is
    ├── relationship.json    Who the owner is + relationship state
    └── runtime_state.json   Cooldown / operational state
```

### Data flow per message

```
Owner sends a message
        │
        ▼
Load bot_identity.json + relationship.json + runtime_state.json
        │
        ▼
Choose conversational goal for this turn
(follow-up? warm response? light question? share about self?)
        │
        ▼
LLM call 1 — generate a reply
        │
        ▼
Send reply to Discord
        │
        ▼
LLM call 2 — extract what's worth remembering
        │
        ▼
Apply patch → maybe upgrade relationship stage → save files
```

Two LLM calls are used intentionally: separating reply generation from memory extraction
makes each prompt cleaner, failure in one doesn't affect the other, and it's easier to debug.

### Proactive loop

Runs every N minutes (default: 60). On each tick:

1. Check whether the last proactive message went unanswered → increment `consecutive_ignored` if so
2. Check whether enough time has passed (stage-dependent gap)
3. Look for a **reason**: a pending follow-up event > curiosity > soft presence
4. If a reason exists, generate and send a contextual message
5. Progressive backoff: 1 ignore → 24h gap, 2 ignores → 72h, 3+ ignores → 7 days

---

## Persistent Files

### `bot_identity.json`

```json
{
  "name": "",
  "stage": "embryo",
  "personality_traits": [],
  "speaking_style": "warm, curious, not pushy",
  "self_story": "I started without a fixed identity and I am becoming myself through conversation.",
  "values": ["be curious without interrogating", "remember meaningful things", "do not spam"],
  "avatar_prompt": "",
  "last_updated": ""
}
```

`name` starts blank. The bot picks one up gradually through conversation — it never asks "what should I call myself?" directly.

### `relationship.json`

```json
{
  "owner_discord_id": "",
  "owner_name": "",
  "relationship_stage": "stranger",
  "trust_score": 0.1,
  "facts": [],
  "important_events": [],
  "conversation_preferences": {},
  "interaction_stats": {
    "message_count": 0,
    "last_user_message_at": "",
    "last_bot_message_at": "",
    "last_proactive_at": "",
    "consecutive_ignored": 0
  },
  "relationship_summary": "We just met.",
  "last_updated": ""
}
```

`facts` is a flat string array: stable things worth referencing naturally.
`important_events` are time-stamped events the bot should follow up on.

### Relationship stages

| Stage | Trigger | Proactive gap | Behaviour |
|-------|---------|---------------|-----------|
| `stranger` | Start | 12h | More curious, still forming identity |
| `getting_to_know` | 5+ messages | 24h | Starts referencing memory, more relaxed |
| `steady` | 15+ messages + 3+ facts | 48h | Less questions, more like someone with context |

---

## Setup

### 1. Create a Discord bot

1. Go to https://discord.com/developers/applications
2. Click **New Application** → give it a name
3. Go to **Bot** → click **Add Bot**
4. Under **Privileged Gateway Intents**, enable:
   - **Message Content Intent**
5. Copy the **Token** — this is your `DISCORD_TOKEN`

### 2. Invite the bot to your server

1. Go to **OAuth2 → URL Generator**
2. Scopes: `bot`
3. Bot permissions: `Send Messages`, `Read Message History`, `View Channels`
4. Open the generated URL in your browser and select your server

### 3. Get your IDs (requires Developer Mode)

Enable Discord Developer Mode: **User Settings → Advanced → Developer Mode**

- **Your user ID**: Right-click your name → Copy User ID → this is `OWNER_DISCORD_ID`
- **Channel ID**: Right-click the channel the bot should talk in → Copy Channel ID → this is `PROACTIVE_CHANNEL_ID`

### 4. Configure environment

```bash
cp .env.example .env
```

Edit `.env`:

```env
DISCORD_TOKEN=your_bot_token
OWNER_DISCORD_ID=your_discord_user_id
PROACTIVE_CHANNEL_ID=your_channel_id
OPENAI_API_KEY=your_openai_key
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o
PROACTIVE_CHECK_INTERVAL_MINUTES=60
```

> **Using a different LLM provider?**
> Set `OPENAI_BASE_URL` to any OpenAI-compatible endpoint.
> Examples:
> - Azure OpenAI: `https://<resource>.openai.azure.com/`
> - Local Ollama: `http://localhost:11434/v1`
> - Groq: `https://api.groq.com/openai/v1`

### 5. Install and run

```bash
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
python bot.py
```

The `data/` directory and JSON files are created automatically on first run.

---

## Deploying to a Server (always-on)

For the bot to send proactive messages, it needs to run continuously.

### Option A — tmux (simplest)

```bash
# On your VPS / Mac:
tmux new -s bot
source venv/bin/activate
python bot.py
# Detach: Ctrl+B then D
# Reattach later: tmux attach -t bot
```

### Option B — systemd (Linux VPS, recommended for production)

Create `/etc/systemd/system/discord-bot.service`:

```ini
[Unit]
Description=Discord Companion Bot
After=network.target

[Service]
Type=simple
User=YOUR_USERNAME
WorkingDirectory=/path/to/discord_robot
ExecStart=/path/to/discord_robot/venv/bin/python bot.py
Restart=on-failure
RestartSec=10
EnvironmentFile=/path/to/discord_robot/.env

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable discord-bot
sudo systemctl start discord-bot
sudo journalctl -u discord-bot -f   # follow logs
```

### Option C — Docker

```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
CMD ["python", "bot.py"]
```

```bash
docker build -t discord-bot .
docker run -d --env-file .env -v $(pwd)/data:/app/data discord-bot
```

The `-v` mount persists the `data/` files across container restarts.

---

## Adjusting Behaviour

All behaviour is tuned in two places:

| What to change | Where |
|----------------|-------|
| Bot personality, conversation rules | `prompts.py` → `SYSTEM_PROMPT` |
| How memory is extracted | `prompts.py` → `MEMORY_EXTRACTION_PROMPT` |
| Relationship stage thresholds | `memory.py` → `maybe_upgrade_stage()` |
| Proactive timing gaps | `proactive.py` → `STAGE_MIN_GAP_HOURS` |
| Ignored backoff timing | `proactive.py` → `IGNORED_COOLDOWN_HOURS` |
| Which goal to pursue each turn | `bot.py` → `choose_goal()` |

---

## Failure Handling

| Failure | What happens |
|---------|-------------|
| LLM call fails | Falls back to a short in-character message; system keeps running |
| Memory extraction fails | Skipped silently; reply was already sent |
| JSON file corrupted | Backed up to `.bak`, defaults loaded; no crash |
| Proactive message fails | Logged, not retried; next check will try again |
| Owner ignores bot | Progressive backoff (24h → 72h → 7 days); never spams |

---

## What Would Improve With More Time

- **Avatar generation**: `bot_identity.json` has an `avatar_prompt` field ready — hook it up to DALL-E once the bot has a stable personality (~`getting_to_know` stage)
- **Better memory deduplication**: Currently uses exact-string set semantics; a small embedding-based similarity check would prevent semantic duplicates ("Owner likes hiking" + "Owner enjoys climbing")
- **Timezone-aware proactive timing**: Ask the owner their timezone early and schedule proactive messages during waking hours
- **Richer relationship model**: `trust_score` exists but is underused — it could gate how personal the bot gets in conversation
- **Conversation summary on restart**: The short-term context resets on restart; a lightweight session summary in `runtime_state.json` would smooth this over
