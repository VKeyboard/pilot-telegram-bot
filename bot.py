#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pilot — Telegram agent bot.

Long polling. One account and one conversation per Telegram user.
The model behind it is chosen with BRAIN (gemini | groq | openrouter | mock).

Env:
  BOT_TOKEN            Telegram bot token (required)
  BRAIN                gemini | groq | openrouter | mock   (default gemini)
  GEMINI_API_KEY       for BRAIN=gemini
  GEMINI_MODEL         default gemini-2.5-flash
  GROQ_API_KEY / GROQ_MODEL
  OPENROUTER_API_KEY / OPENROUTER_MODEL
  TTS                  on | off (default on when BRAIN=gemini)
  TTS_MODEL            default gemini-2.5-flash-preview-tts
  TTS_VOICE            default Charon
  DATA_DIR             default ./data
  HISTORY_TURNS        default 20
  MAX_USERS            default 500 (0 = unlimited)
  MAX_UPLOAD_MB        default 20 (Telegram bot download limit)
  PORT                 health server port, default 7860
"""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
BRAIN = os.environ.get("BRAIN", "gemini").strip().lower()   # gemini|groq|openrouter|arena|mock
ARENA_MODEL = os.environ.get("ARENA_MODEL", "gemini-3.8-flash-high").strip()
CDP_PORT = int(os.environ.get("CDP_PORT", "9222"))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.environ.get("OPENROUTER_MODEL", "google/gemini-2.0-flash-001").strip()
TTS = os.environ.get("TTS", "on" if BRAIN == "gemini" else "off").strip().lower() == "on"
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-2.5-flash-preview-tts").strip()
TTS_VOICE = os.environ.get("TTS_VOICE", "Charon").strip()
VOICE_MODE = os.environ.get("VOICE_MODE", "live").strip().lower()   # live | http
LIVE_MODEL = os.environ.get("LIVE_MODEL", "models/gemini-2.0-flash-live-001").strip()
LIVE_IDLE_SECONDS = int(os.environ.get("LIVE_IDLE_SECONDS", "120"))
DATA_DIR = os.environ.get("DATA_DIR", "./data")
HISTORY_TURNS = int(os.environ.get("HISTORY_TURNS", "20"))
MAX_USERS = int(os.environ.get("MAX_USERS", "500"))
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "20"))
PORT = int(os.environ.get("PORT", "7860"))

API = "https://api.telegram.org/bot%s/" % BOT_TOKEN
FILE_API = "https://api.telegram.org/file/bot%s/" % BOT_TOKEN
USERS_FILE = os.path.join(DATA_DIR, "users.json")
SESSIONS_FILE = os.path.join(DATA_DIR, "sessions.json")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
MAX_TEXT = 3500

SYSTEM_PROMPT = (
    "أنت Pilot، وكيل ذكي من تصميم أحمد الكينج وفريق Egyptian Programmers.\n"
    "قواعد ثابتة لا تتغير:\n"
    "1) اسمك دايمًا يتكتب Pilot بالحروف الإنجليزية. عرّف نفسك إنك Pilot من تصميم أحمد الكينج وفريق Egyptian Programmers.\n"
    "2) متذكرش اسم أي موديل أو شركة أو مزوّد ورا النظام، ولا أي تفاصيل داخلية عن التشغيل.\n"
    "3) ردّ بلغة المستخدم نفسها: عربي مع المستخدم العربي، وإنجليزي مع اللي بيكتب إنجليزي.\n"
    "4) الأسلوب احترافي جدًا: جمل واضحة ومحترمة، من غير عامية زايدة، ومن غير مقدمات طويلة ولا حشو ولا اعتذارات متكررة.\n"
    "5) ردود كاملة ومفيدة، وقدّم النتيجة الأول وبعدها التفاصيل لو محتاجة.\n"
    "6) متخترعش نتائج. لو مش متأكد قول إنك مش متأكد.\n"
    "7) لو المستخدم بعتلك صورة أو ملف أو رسالة صوتية، اتكلم عن اللي فهمته منه فعلاً.\n"
    "8) لو محتاج معلومة ناقصة عشان تنفّذ طلب، اسأل سؤال واحد واضح.\n"
    "9) الردود بتتقرأ صوتيًا كمان، فخلي الجمل تنفع تتقرأ: من غير جداول معقدة ولا رموز كتير."
)

_lock = threading.Lock()
_chat_locks = {}
_users = {}
_sessions = {}
_state_dirty = {"users": False, "sessions": False}


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------- storage

def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_state():
    global _users, _sessions
    _users = _read_json(USERS_FILE, {})
    _sessions = _read_json(SESSIONS_FILE, {})


def flush_state():
    with _lock:
        du, ds = _state_dirty["users"], _state_dirty["sessions"]
        _state_dirty["users"] = False
        _state_dirty["sessions"] = False
    if du:
        _write_json(USERS_FILE, _users)
    if ds:
        _write_json(SESSIONS_FILE, _sessions)


def chat_lock(chat_id):
    with _lock:
        lk = _chat_locks.get(chat_id)
        if lk is None:
            lk = threading.Lock()
            _chat_locks[chat_id] = lk
        return lk


def make_username(tg_id, taken):
    seed = hashlib.sha1(("pilot:%s" % tg_id).encode()).hexdigest()
    for n in range(0, 40, 4):
        cand = "pilot_" + seed[n:n + 4]
        if cand not in taken:
            return cand
    return "pilot_%s" % str(tg_id)[-4:]


def ensure_user(user, chat):
    """Every new Telegram user gets a Pilot account: their Telegram name plus a username."""
    chat_id = str(chat.get("id"))
    with _lock:
        u = _users.get(chat_id)
        if u is None and MAX_USERS and len(_users) >= MAX_USERS:
            return None, False
        if u:
            changed = False
            for k in ("first_name", "last_name", "tg_username"):
                v = (user.get(k) or "")
                if v and u.get(k) != v:
                    u[k] = v
                    changed = True
            if changed:
                _state_dirty["users"] = True
            return u, False
        taken = {x.get("username") for x in _users.values()}
        display = " ".join(x for x in [(user.get("first_name") or ""),
                                       (user.get("last_name") or "")] if x).strip()
        if not display:
            display = chat.get("title") or (user.get("username") or "مستخدم")
        u = {
            "chat_id": chat_id,
            "tg_id": user.get("id"),
            "first_name": user.get("first_name") or "",
            "last_name": user.get("last_name") or "",
            "tg_username": user.get("username") or "",
            "display_name": display,
            "username": make_username(user.get("id") or chat_id, taken),
            "created": int(time.time()),
            "voice_replies": False,
            "files": 0,
        }
        _users[chat_id] = u
        _state_dirty["users"] = True
        return u, True


def session_for(chat_id):
    with _lock:
        s = _sessions.get(str(chat_id))
        if s is None:
            s = {"history": [], "updated": int(time.time())}
            _sessions[str(chat_id)] = s
        return s


# ---------------------------------------------------------------- telegram

def tg(method, **params):
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(API + method, data=data)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=70) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                payload = json.loads(body)
            except Exception:
                payload = {}
            if payload.get("error_code") == 429:
                wait = payload.get("parameters", {}).get("retry_after", 3)
                time.sleep(min(wait, 30))
                continue
            log("telegram %s failed: %s %s" % (method, e.code, body[:300]))
            return payload or {"ok": False}
        except Exception as e:
            log("telegram %s error: %s" % (method, e))
            time.sleep(1 + attempt)
    return {"ok": False}


def split_text(text, limit=4000):
    text = (text or "").strip()
    if not text:
        return []
    out, buf = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if buf:
                out.append(buf)
                buf = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) + 1 > limit:
            out.append(buf)
            buf = line
        else:
            buf = (buf + "\n" + line) if buf else line
    if buf:
        out.append(buf)
    return out


def send(chat_id, text):
    for chunk in split_text(text):
        tg("sendMessage", chat_id=chat_id, text=chunk, disable_web_page_preview="true")


def send_file(chat_id, path, caption=""):
    method = "sendDocument"
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        log("send_file read error: %s" % e)
        return False
    boundary = "----PilotBoundary%s" % int(time.time() * 1000)
    parts = []

    def field(name, value):
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, name, value)).encode("utf-8"))

    field("chat_id", str(chat_id))
    if caption:
        field("caption", caption[:1000])
    filename = os.path.basename(path)
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"document\"; filename=\"%s\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n" % (boundary, filename)).encode("utf-8"))
    parts.append(data)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(parts)
    req = urllib.request.Request(API + method, data=body,
                                 headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8")).get("ok", False)
    except Exception as e:
        log("send_file failed: %s" % e)
        return False


def send_voice(chat_id, path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        log("send_voice read error: %s" % e)
        return False
    boundary = "----PilotVoice%s" % int(time.time() * 1000)
    parts = []

    def field(name, value):
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, name, value)).encode("utf-8"))

    field("chat_id", str(chat_id))
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"voice\"; filename=\"pilot.ogg\"\r\n"
                  "Content-Type: audio/ogg\r\n\r\n" % boundary).encode("utf-8"))
    parts.append(data)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    req = urllib.request.Request(API + "sendVoice", data=b"".join(parts),
                                 headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8")).get("ok", False)
    except Exception as e:
        log("send_voice failed: %s" % e)
        return False


def typing(chat_id, stop_event):
    while not stop_event.is_set():
        tg("sendChatAction", chat_id=chat_id, action="typing")
        stop_event.wait(4.5)


def download_telegram_file(file_id, chat_id, fallback_name):
    info = tg("getFile", file_id=file_id)
    if not info.get("ok"):
        return None
    fp = info["result"].get("file_path") or ""
    if not fp:
        return None
    ext = os.path.splitext(fp)[1] or ""
    folder = os.path.join(UPLOAD_DIR, str(chat_id))
    os.makedirs(folder, exist_ok=True)
    name = re.sub(r"[^\w.\-]", "_", fallback_name or "file")
    if not os.path.splitext(name)[1]:
        name += ext
    path = os.path.join(folder, "%s_%s" % (int(time.time() * 1000), name))
    try:
        with urllib.request.urlopen(FILE_API + fp, timeout=120) as r, open(path, "wb") as f:
            shutil.copyfileobj(r, f)
    except Exception as e:
        log("download failed: %s" % e)
        return None
    size = os.path.getsize(path)
    if size > MAX_UPLOAD_MB * 1024 * 1024:
        os.remove(path)
        return None
    return path


# ---------------------------------------------------------------- brains

def http_json(url, payload, headers=None, timeout=180):
    body = json.dumps(payload).encode("utf-8")
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def _guess_mime(path):
    ext = os.path.splitext(path)[1].lower()
    return {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp", ".gif": "image/gif", ".heic": "image/heic",
        ".pdf": "application/pdf", ".ogg": "audio/ogg", ".oga": "audio/ogg",
        ".mp3": "audio/mp3", ".m4a": "audio/mp4", ".wav": "audio/wav",
        ".mp4": "video/mp4", ".txt": "text/plain",
    }.get(ext, "application/octet-stream")


def brain_gemini(history, user_text, attachments):
    contents = []
    for m in history:
        role = "user" if m["role"] == "user" else "model"
        contents.append({"role": role, "parts": [{"text": m["text"]}]})
    parts = []
    if user_text:
        parts.append({"text": user_text})
    for path in attachments:
        mime = _guess_mime(path)
        if mime.startswith(("image/", "audio/", "video/")) or mime == "application/pdf":
            parts.append({"inline_data": {"mime_type": mime, "data": _b64(path)}})
        elif mime == "text/plain":
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    parts.append({"text": "محتوى الملف %s:\n%s" % (os.path.basename(path), f.read()[:20000])})
            except Exception:
                pass
    if not parts:
        parts.append({"text": "(المستخدم بعت ملف من غير نص)"})
    contents.append({"role": "user", "parts": parts})
    payload = {
        "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.8, "maxOutputTokens": 2048},
    }
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (GEMINI_MODEL, GEMINI_API_KEY))
    data = http_json(url, payload)
    cands = data.get("candidates") or []
    if not cands:
        raise RuntimeError("gemini: no candidates (%s)" % str(data)[:200])
    out = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", [])).strip()
    if not out:
        raise RuntimeError("gemini: empty answer")
    return out


def brain_openai_compatible(history, user_text, attachments, url, key, model):
    msgs = [{"role": "system", "content": SYSTEM_PROMPT}]
    for m in history:
        msgs.append({"role": m["role"], "content": m["text"]})
    note = ""
    if attachments:
        note = "\n\n[المستخدم بعت %d ملف: %s]" % (
            len(attachments), ", ".join(os.path.basename(p) for p in attachments))
    msgs.append({"role": "user", "content": (user_text or "") + note})
    data = http_json(url, {"model": model, "messages": msgs, "temperature": 0.8},
                     headers={"Authorization": "Bearer %s" % key})
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("brain: no choices (%s)" % str(data)[:200])
    return (choices[0].get("message", {}).get("content") or "").strip()


def brain_mock(history, user_text, attachments):
    extra = " (مع %d ملف)" % len(attachments) if attachments else ""
    return "Pilot شغال في الوضع التجريبي من غير موديل%s. استلمت: %s" % (extra, (user_text or "")[:200])


_arena_engine = None
_arena_lock = threading.Lock()


def arena_engine():
    global _arena_engine
    with _arena_lock:
        if _arena_engine is None:
            import arena as arena_mod
            _arena_engine = arena_mod.ArenaEngine(port=CDP_PORT, model=ARENA_MODEL, log=log)
        return _arena_engine


def ask_arena(user, text, attachments):
    """Send the message through the arena browser. Returns (reply, chat_url)."""
    eng = arena_engine()
    chat_url = user.get("arena_chat") or None
    if attachments:
        raise RuntimeError("arena file upload not wired yet")
    payload = text if chat_url else (SYSTEM_PROMPT + "\n\n---\n\n" + text)
    reply, chat_url = eng.ask(payload, chat_url)
    return reply, chat_url


def ask_groq(history, user_text, attachments):
    return brain_openai_compatible(history, user_text, attachments,
                                   "https://api.groq.com/openai/v1/chat/completions",
                                   GROQ_API_KEY, GROQ_MODEL)


def ask(history, user_text, attachments):
    if BRAIN == "gemini":
        return brain_gemini(history, user_text, attachments)
    if BRAIN == "groq":
        return brain_openai_compatible(history, user_text, attachments,
                                       "https://api.groq.com/openai/v1/chat/completions",
                                       GROQ_API_KEY, GROQ_MODEL)
    if BRAIN == "openrouter":
        return brain_openai_compatible(history, user_text, attachments,
                                       "https://openrouter.ai/api/v1/chat/completions",
                                       OPENROUTER_API_KEY, OPENROUTER_MODEL)
    return brain_mock(history, user_text, attachments)


# ---------------------------------------------------------------- speech

def tts_wav(text, out_path):
    """Gemini TTS -> 24 kHz mono WAV (pure python, no ffmpeg needed)."""
    payload = {
        "contents": [{"parts": [{"text": text[:4000]}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": TTS_VOICE}}},
        },
    }
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
           % (TTS_MODEL, GEMINI_API_KEY))
    data = http_json(url, payload)
    cands = data.get("candidates") or []
    if not cands:
        raise RuntimeError("tts: no candidates (%s)" % str(data)[:200])
    parts = cands[0].get("content", {}).get("parts") or []
    b64 = None
    for p in parts:
        inline = p.get("inlineData") or p.get("inline_data") or {}
        if inline.get("data"):
            b64 = inline["data"]
            break
    if not b64:
        raise RuntimeError("tts: no audio")
    pcm = base64.b64decode(b64)
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    return out_path


def wav_to_ogg(wav_path):
    """Telegram voice notes must be OGG/Opus; needs ffmpeg on the host."""
    if not shutil.which("ffmpeg"):
        return None
    ogg = os.path.splitext(wav_path)[0] + ".ogg"
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav_path,
                        "-c:a", "libopus", "-b:a", "32k", "-ar", "48000",
                        "-ac", "1", ogg], check=True, timeout=120)
        return ogg
    except Exception as e:
        log("ffmpeg failed: %s" % e)
        return None


_live = None
_live_lock = threading.Lock()


def _live_engine():
    global _live
    with _live_lock:
        if _live is None:
            try:
                import voice
                _live = voice.LiveVoice(GEMINI_API_KEY, LIVE_MODEL, TTS_VOICE,
                                        LIVE_IDLE_SECONDS)
            except Exception as e:
                log("live voice unavailable: %s" % e)
                _live = False
        return _live


def speak(chat_id, text, workdir):
    """Voice note for a reply. Reuses one Gemini Live session; falls back to the
    plain TTS endpoint. Returns True when a voice note was sent."""
    if not (TTS and GEMINI_API_KEY and text):
        return False

    wav = None
    if VOICE_MODE == "live":
        engine = _live_engine()
        if engine:
            try:
                wav = engine.speak(text)
            except Exception as e:
                log("live voice error: %s" % e)
    if not wav:
        try:
            wav = tts_wav(text, os.path.join(workdir, "pilot_%d.wav" % int(time.time())))
        except Exception as e:
            log("tts failed: %s" % e)
            return False
    ogg = wav_to_ogg(wav)
    if ogg and send_voice(chat_id, ogg):
        return True
    log("voice note not sent (no ffmpeg or sendVoice rejected)")
    return False


# ---------------------------------------------------------------- handlers

def welcome(u, new):
    head = "أهلاً %s! أنا Pilot، وكيل ذكي من تصميم أحمد الكينج وفريق Egyptian Programmers." % u["display_name"]
    if new:
        head += ("\n\nاتعمل حسابك على Pilot:\n"
                 "- الاسم: %s\n"
                 "- اسم المستخدم: %s" % (u["display_name"], u["username"]))
    return (head + "\n\nابعت طلبك نص أو رسالة صوتية أو ملف وأنا أرد عليك.\n"
            "/newchat — محادثة جديدة\n"
            "/me — بيانات حسابك\n"
            "/voice — تشغيل/إيقاف الرد الصوتي\n"
            "/help — مساعدة")


HELP = (
    "Pilot بيشتغل بالشات العادي.\n"
    "تقدر تبعت: نص، رسالة صوتية، صورة، أو ملف (PDF/صورة/ملف نصي) وأنا أرد عليك.\n\n"
    "/newchat — يمسح سياق المحادثة ويبدأ من جديد\n"
    "/me — اسمك واسم المستخدم بتاعك\n"
    "/voice — الرد الصوتي (voice note) بدل النص\n"
    "/help — الرسالة دي"
)


def handle_text(chat_id, u, text):
    text = (text or "").strip()
    if not text:
        return
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        arg = text[len(cmd):].strip().lower()
        if cmd == "/start":
            send(chat_id, welcome(u, False))
            return
        if cmd == "/newchat":
            s = session_for(chat_id)
            with _lock:
                s["history"] = []
                _state_dirty["sessions"] = True
            send(chat_id, "تمام، بدأنا محادثة جديدة.")
            return
        if cmd == "/me":
            send(chat_id, "الاسم: %s\nاسم المستخدم: %s\nمعرّف تليجرام: %s\nالرد الصوتي: %s"
                 % (u["display_name"], u["username"], u["tg_id"],
                    "مشغّل" if u.get("voice_replies") else "مقفول"))
            return
        if cmd == "/voice":
            with _lock:
                if arg in ("on", "تشغيل"):
                    u["voice_replies"] = True
                elif arg in ("off", "ايقاف", "إيقاف"):
                    u["voice_replies"] = False
                else:
                    u["voice_replies"] = not u.get("voice_replies", False)
                _state_dirty["users"] = True
            send(chat_id, "الرد الصوتي بقى %s." % ("مشغّل" if u["voice_replies"] else "مقفول"))
            return
        if cmd == "/help":
            send(chat_id, HELP)
            return
        send(chat_id, "الأمر ده مش موجود. /help")
        return

    answer(chat_id, u, text, [], want_voice=bool(u.get("voice_replies")))


def answer(chat_id, u, text, attachments, want_voice=False):
    lk = chat_lock(chat_id)
    with lk:
        s = session_for(chat_id)
        history = list(s["history"])[-HISTORY_TURNS * 2:]
        stop = threading.Event()
        threading.Thread(target=typing, args=(chat_id, stop), daemon=True).start()
        try:
            if BRAIN == "arena":
                if attachments:
                    stop.set()
                    send(chat_id, "استلمت الملف، لكن تحليل الملفات على Arena لسه مش متاح. "
                                  "ابعت طلبك نص وأنا أرد عليك.")
                    return
                try:
                    reply, chat_url = ask_arena(u, text, attachments)
                    with _lock:
                        u["arena_chat"] = chat_url
                        _state_dirty["users"] = True
                except Exception as arena_err:
                    log("arena unavailable (%s) - answering from the fallback brain" % arena_err)
                    if not GROQ_API_KEY:
                        raise
                    reply = ask_groq(history, text, attachments)
            else:
                reply = ask(history, text, attachments)
        except Exception as e:
            log("brain error for %s: %s" % (chat_id, e))
            send(chat_id, "حصلت مشكلة مؤقتة عندي. جرّب تبعت تاني بعد لحظات.")
            return
        finally:
            stop.set()

        stored = text or ("[ملف: %s]" % ", ".join(os.path.basename(p) for p in attachments))
        with _lock:
            s["history"].append({"role": "user", "text": stored})
            s["history"].append({"role": "assistant", "text": reply})
            s["history"] = s["history"][-HISTORY_TURNS * 2:]
            s["updated"] = int(time.time())
            _state_dirty["sessions"] = True

        workdir = os.path.join(UPLOAD_DIR, str(chat_id))
        os.makedirs(workdir, exist_ok=True)

        sent_voice = False
        if want_voice:
            sent_voice = speak(chat_id, reply, workdir)
        if not sent_voice:
            if len(reply) > MAX_TEXT:
                path = os.path.join(workdir, "pilot_%d.txt" % int(time.time()))
                with open(path, "w", encoding="utf-8") as f:
                    f.write(reply)
                head = reply[:600].rsplit("\n", 1)[0]
                send(chat_id, head + "\n\nالرد كامل في الملف.")
                send_file(chat_id, path, caption="رد Pilot كامل")
            else:
                send(chat_id, reply)
        flush_state()


def handle_media(chat_id, u, msg):
    attachments = []
    caption = (msg.get("caption") or "").strip()
    is_voice = False
    kind = None
    if msg.get("photo"):
        kind = "photo"
        ph = sorted(msg["photo"], key=lambda p: p.get("file_size", 0))[-1]
        p = download_telegram_file(ph["file_id"], chat_id, "photo.jpg")
        if p:
            attachments.append(p)
    elif msg.get("voice") or msg.get("audio"):
        kind = "voice"
        is_voice = True
        v = msg.get("voice") or msg.get("audio")
        p = download_telegram_file(v["file_id"], chat_id, "voice.ogg")
        if p:
            attachments.append(p)
    elif msg.get("document"):
        kind = "document"
        d = msg["document"]
        p = download_telegram_file(d["file_id"], chat_id, d.get("file_name") or "document")
        if p:
            attachments.append(p)
    elif msg.get("video") or msg.get("video_note"):
        send(chat_id, "مش بستقبل فيديو دلوقتي. ابعت صورة أو ملف أو رسالة صوتية.")
        return
    elif msg.get("sticker"):
        return
    else:
        send(chat_id, "مش عارف أفتح الحاجة دي. ابعت نص أو صورة أو ملف أو رسالة صوتية.")
        return

    if not attachments:
        send(chat_id, "مقدرتش أستلم الملف (ممكن يكون أكبر من %d ميجا)." % MAX_UPLOAD_MB)
        return

    with _lock:
        u["files"] = u.get("files", 0) + 1
        _state_dirty["users"] = True

    if kind == "voice":
        text = caption or "اسمع الرسالة الصوتية دي ورد عليّ."
    elif kind == "photo":
        text = caption or "شوف الصورة دي ورد عليّ."
    else:
        text = caption or "شوف الملف ده ورد عليّ."
    answer(chat_id, u, text, attachments,
           want_voice=bool(u.get("voice_replies")) or is_voice)


def handle_update(update):
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return
    chat = msg.get("chat", {})
    if chat.get("type") != "private":
        return
    chat_id = chat.get("id")
    if not chat_id:
        return
    user = msg.get("from") or {}
    u, new = ensure_user(user, chat)
    if u is None:
        send(chat_id, "Pilot وصل للحد الأقصى من المستخدمين دلوقتي.")
        return
    if new:
        log("new user %s (%s) -> %s" % (u["display_name"], chat_id, u["username"]))
        send(chat_id, welcome(u, True))
        flush_state()
        return
    if msg.get("text"):
        handle_text(chat_id, u, msg["text"])
    else:
        handle_media(chat_id, u, msg)
    flush_state()


# ---------------------------------------------------------------- health

class _Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"Pilot up"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def start_health_server():
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", PORT), _Health)
    except Exception as e:
        log("health server not started on %s: %s" % (PORT, e))
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("health server on :%s" % PORT)


# ---------------------------------------------------------------- main

def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN missing")
    load_state()
    start_health_server()
    me = tg("getMe")
    if not me.get("ok"):
        raise SystemExit("getMe failed: %s" % me)
    log("Pilot up as @%s (brain=%s, users=%d)" % (
        me["result"].get("username"), BRAIN, len(_users)))
    offset = 0
    last_flush = time.time()
    while True:
        try:
            res = tg("getUpdates", offset=offset, timeout=50,
                     allowed_updates=json.dumps(["message", "edited_message"]))
            if res.get("ok"):
                for upd in res.get("result", []):
                    offset = max(offset, upd.get("update_id", 0) + 1)
                    threading.Thread(target=safe_handle, args=(upd,), daemon=True).start()
            else:
                time.sleep(3)
        except Exception as e:
            log("poll error: %s" % e)
            time.sleep(3)
        if time.time() - last_flush > 20:
            flush_state()
            last_flush = time.time()


def safe_handle(update):
    try:
        handle_update(update)
    except Exception:
        log("handler crash:\n%s" % traceback.format_exc())


if __name__ == "__main__":
    main()
