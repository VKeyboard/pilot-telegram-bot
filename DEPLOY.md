# Deploying Pilot

## Text bot only (no browser) - fits any 512 MB free host

    BRAIN=groq  GROQ_MODEL=openai/gpt-oss-120b
    BOT_TOKEN=...  GROQ_API_KEY=...

Docker: `docker build -t pilot . && docker run -p 7860:7860 -e BRAIN=groq -e BOT_TOKEN=... -e GROQ_API_KEY=... pilot`
Render: `render.yaml` is ready; set BOT_TOKEN and GROQ_API_KEY in the dashboard.

## Arena mode (needs >=2 GB RAM, a browser and a host that keeps a disk)

    BRAIN=arena  ARENA_MODEL=gemini-3.8-flash-high

The container starts Xvfb + x11vnc + noVNC + Chromium. Open `/vnc/` on the public
port, sign in to arena.ai once, and the profile in `/data/chrome-profile` keeps it.

Measured: Chromium + arena.ai ~1.4 GB. Free 512 MB hosts cannot run it.
Cloudflare on arena.ai did not clear from a datacenter IP in a headless browser
(30 s+ on "Just a moment..."), so a hosted browser may need a residential route.
