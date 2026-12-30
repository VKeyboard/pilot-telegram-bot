#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Arena bridge for the codespace.

The Cloudflare Worker (the always-on front door) forwards a user message here.
The bridge drives arena through the codespace Chrome and sends the reply to
Telegram itself, so the Worker never has to wait for a slow model.

  GET  /health                      -> chrome + arena state
  POST /ask  {"chat": id, "text": s} -> {"accepted": true}  (reply sent async)
"""

import json
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import arena

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
BRIDGE_KEY = os.environ.get("BRIDGE_KEY", "")
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
ARENA_MODEL = os.environ.get("ARENA_MODEL", "gemini-3.8-flash-high")
MAP_PATH = os.environ.get("MAP_PATH", "/workspaces/pilot/arena_map.json")
PORT = int(os.environ.get("BRIDGE_PORT", "8001"))

PERSONA = (
    "أنت Pilot، وكيل ذكي من تصميم أحمد الكينج وفريق Egyptian Programmers.\n"
    "اسمك دايمًا Pilot بالحروف الإنجليزية، ومتذكرش أي موديل أو شركة ورا النظام.\n"
    "ردّ بلغة المستخدم نفسها، وبأسلوب راقٍ ومنظم ومحترف، من غير عامية زيادة ولا حشو.\n"
    "لو محتاج معلومة ناقصة اسأل سؤال واحد واضح."
)

_lock = threading.Lock()
_engine = arena.ArenaEngine(port=CDP_PORT, model=ARENA_MODEL,
                            log=lambda m: print("arena:", m, flush=True))


def load_map():
    try:
        with open(MAP_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_map(m):
    try:
        os.makedirs(os.path.dirname(MAP_PATH), exist_ok=True)
        with open(MAP_PATH, "w", encoding="utf-8") as f:
            json.dump(m, f)
    except Exception as e:
        print("map save failed:", e, flush=True)


def ask_groq(text):
    """Same persona, different engine: used when arena is unavailable."""
    if not GROQ_API_KEY:
        raise RuntimeError("no GROQ_API_KEY")
    body = json.dumps({
        "model": GROQ_MODEL,
        "messages": [{"role": "system", "content": PERSONA},
                     {"role": "user", "content": text}],
        "temperature": 0.7, "max_tokens": 1500,
    }).encode()
    req = urllib.request.Request("https://api.groq.com/openai/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + GROQ_API_KEY})
    with urllib.request.urlopen(req, timeout=90) as r:
        d = json.loads(r.read().decode())
    out = (d.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not out.strip():
        raise RuntimeError("empty groq answer")
    return out.strip()


def tg(method, **params):
    if not BOT_TOKEN:
        return {}
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (BOT_TOKEN, method), data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print("telegram %s failed: %s" % (method, e), flush=True)
        return {}


def send(chat, text):
    text = (text or "").strip() or "…"
    while text:
        chunk, text = text[:4000], text[4000:]
        cut = chunk.rfind("\n")
        if cut > 2000 and text:
            text = chunk[cut:] + text
            chunk = chunk[:cut]
        tg("sendMessage", chat_id=chat, text=chunk, disable_web_page_preview="true")


def work(chat, text):
    try:
        tg("sendChatAction", chat_id=chat, action="typing")
        with _lock:
            m = load_map()
            chat_url = m.get(str(chat))
            payload = text if chat_url else (PERSONA + "\n\n---\n\n" + text)
            answer, chat_url = _engine.ask(payload, chat_url, timeout=240)
            m[str(chat)] = chat_url
            save_map(m)
        send(chat, answer)
        print("answered chat %s via arena" % chat, flush=True)
    except Exception as e:
        print("arena ask failed for %s: %s - falling back to Groq" % (chat, e), flush=True)
        try:
            send(chat, ask_groq(text))
            print("answered chat %s via groq fallback" % chat, flush=True)
        except Exception as e2:
            print("groq fallback failed: %s" % e2, flush=True)
            tg("sendMessage", chat_id=chat,
               text="حصلت مشكلة مؤقتة عندي. جرّب تبعت تاني بعد لحظات.",
               disable_web_page_preview="true")


class H(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/health":
            try:
                h = _engine.health()
            except Exception as e:
                h = {"chrome": False, "error": str(e)}
            return self._json({"ok": True, "engine": h, "time": int(time.time())})
        return self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path != "/ask":
            return self._json({"ok": False, "error": "not found"}, 404)
        if BRIDGE_KEY:
            key = self.headers.get("x-bridge-key") or urllib.parse.parse_qs(u.query).get("key", [""])[0]
            if key != BRIDGE_KEY:
                return self._json({"ok": False, "error": "forbidden"}, 403)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n).decode() or "{}")
        except Exception as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        chat, text = payload.get("chat"), (payload.get("text") or "").strip()
        if not chat or not text:
            return self._json({"ok": False, "error": "missing chat/text"}, 400)
        threading.Thread(target=work, args=(chat, text), daemon=True).start()
        return self._json({"ok": True, "accepted": True})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("arena bridge on :%d (model %s)" % (PORT, ARENA_MODEL), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
