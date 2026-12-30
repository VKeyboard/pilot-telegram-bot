#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Persistent Gemini Live voice session for text -> speech.

One Live WebSocket is opened once and reused for every reply, so a reply is
spoken immediately instead of paying the session setup on each message. Jobs
are serialized through a queue; the session is closed after an idle period and
reopened on demand. If the Live API is unavailable the caller falls back to the
plain TTS endpoint (see bot.tts_wav).

Needs the `websockets` package.
"""

import asyncio
import base64
import json
import os
import queue
import threading
import time
import wave

LIVE_URL = ("wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key=%s")

READ_PROMPT = (
    "اقرأ النص التالي بصوتك بالحرف، زي ما هو، من غير أي إضافة أو تعليق أو مقدمات، "
    "وبنبرة طبيعية احترافية:\n\n%s"
)

SYSTEM = "أنت قارئ نصوص. مهمتك الوحيدة إنك تقرأ النص اللي بيوصلك بصوتك بالحرف."


class LiveVoice:
    def __init__(self, api_key, model="models/gemini-2.0-flash-live-001",
                 voice="Charon", idle_seconds=120, out_dir="/tmp/pilot-voice"):
        self.api_key = api_key
        self.model = model if model.startswith("models/") else "models/" + model
        self.voice = voice
        self.idle_seconds = idle_seconds
        self.out_dir = out_dir
        self._jobs = queue.Queue()
        self._thread = None
        self._ready = threading.Event()
        self._error = None
        self._unavailable = False
        self._sessions_opened = 0

    # ---------------------------------------------------------------- public

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        try:
            import websockets  # noqa: F401
        except Exception:
            self._unavailable = True
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def speak(self, text, timeout=90):
        """Blocking: returns a WAV path, or None on failure."""
        if not self.api_key or not text.strip() or self._unavailable:
            return None
        self.start()
        if self._unavailable:
            return None
        job = {"text": text, "event": threading.Event(), "path": None, "error": None}
        self._jobs.put(job)
        if not job["event"].wait(timeout):
            return None
        return job["path"]

    @property
    def stats(self):
        return {"sessions_opened": self._sessions_opened, "queued": self._jobs.qsize()}

    # ---------------------------------------------------------------- thread

    def _loop(self):
        try:
            asyncio.run(self._main())
        except Exception as e:  # pragma: no cover
            self._error = e
            self._ready.set()

    async def _main(self):
        try:
            import websockets  # noqa: F401
        except Exception as e:
            self._error = e
            self._ready.set()
            return
        ws = None
        last_used = 0.0
        while True:
            try:
                job = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: self._jobs.get(timeout=5))
            except queue.Empty:
                if ws is not None and (time.time() - last_used) > self.idle_seconds:
                    await self._close(ws)
                    ws = None
                continue
            try:
                if ws is None:
                    ws = await self._connect()
                path = await asyncio.wait_for(self._turn(ws, job["text"]), timeout=75)
                job["path"] = path
                last_used = time.time()
            except Exception as e:
                job["error"] = e
                await self._close(ws)
                ws = None
                # one retry on a fresh session
                try:
                    ws = await self._connect()
                    job["path"] = await asyncio.wait_for(self._turn(ws, job["text"]), timeout=75)
                    job["error"] = None
                    last_used = time.time()
                except Exception as e2:
                    job["error"] = e2
                    await self._close(ws)
                    ws = None
            finally:
                job["event"].set()

    async def _close(self, ws):
        if ws is None:
            return
        try:
            await ws.close()
        except Exception:
            pass

    async def _connect(self):
        import websockets
        ws = await websockets.connect(LIVE_URL % self.api_key, max_size=16 * 1024 * 1024,
                                      ping_interval=20, ping_timeout=20)
        setup = {
            "setup": {
                "model": self.model,
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}
                    },
                },
                "systemInstruction": {"parts": [{"text": SYSTEM}]},
            }
        }
        await ws.send(json.dumps(setup))
        # wait for setupComplete
        deadline = time.time() + 20
        while time.time() < deadline:
            raw = await asyncio.wait_for(ws.recv(), timeout=20)
            msg = json.loads(raw)
            if "setupComplete" in msg:
                break
            if "error" in msg:
                raise RuntimeError("live setup error: %s" % str(msg)[:200])
        self._sessions_opened += 1
        return ws

    async def _turn(self, ws, text):
        payload = {
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": READ_PROMPT % text[:4000]}]}],
                "turnComplete": True,
            }
        }
        await ws.send(json.dumps(payload))
        chunks = []
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=45)
            msg = json.loads(raw)
            sc = msg.get("serverContent") or {}
            for part in (sc.get("modelTurn") or {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data") or {}
                data = inline.get("data")
                if data:
                    chunks.append(base64.b64decode(data))
            if sc.get("turnComplete"):
                break
            if msg.get("error"):
                raise RuntimeError("live turn error: %s" % str(msg)[:200])
        if not chunks:
            raise RuntimeError("live turn returned no audio")
        return self._write_wav(b"".join(chunks))

    def _write_wav(self, pcm, rate=24000):
        os.makedirs(self.out_dir, exist_ok=True)
        path = os.path.join(self.out_dir, "live_%d.wav" % int(time.time() * 1000))
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return path
