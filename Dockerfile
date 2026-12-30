FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip ffmpeg curl ca-certificates \
      chromium xvfb x11vnc novnc websockify \
      fonts-noto-core fonts-noto-color-emoji fonts-kacst fonts-dejavu-core \
      procps && rm -rf /var/lib/apt/lists/*

RUN pip3 install --no-cache-dir --break-system-packages websockets==13.1 websocket-client==1.8.0

WORKDIR /app
COPY bot.py voice.py arena.py proxy.py entrypoint.sh /app/
RUN chmod +x /app/entrypoint.sh

ENV PORT=7860 DATA_DIR=/data BRAIN=arena VOICE_MODE=live CHROME_START_URL=https://arena.ai/
EXPOSE 7860
CMD ["/app/entrypoint.sh"]
