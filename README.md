# Pilot bot (@Pilot_agentbot)

Telegram bot. One conversation per user, persona = بايلوت from أحمد الكينج / Egyptian Programmers.

## Run

    BOT_TOKEN=... BRAIN=gemini GEMINI_API_KEY=... python3 bot.py

Env: BOT_TOKEN, BRAIN (gemini|groq|openrouter|mock), GEMINI_API_KEY / GEMINI_MODEL,
GROQ_API_KEY / GROQ_MODEL, OPENROUTER_API_KEY / OPENROUTER_MODEL, DATA_DIR, HISTORY_TURNS, MAX_USERS, PORT.

The bot answers HTTP on PORT (default 7860, `/` returns "Pilot up") so free hosts that
require a port (Render, Hugging Face Spaces, Koyeb) keep it healthy. Long polling, so no
webhook and no inbound domain needed.

## Notes

- Sessions live in DATA_DIR/sessions.json; on hosts with an ephemeral disk they reset on redeploy.
- Free hosts sleep: ping the service URL every 10-15 min to keep it awake.
- BRAIN=mock runs without any model key (for smoke tests).
