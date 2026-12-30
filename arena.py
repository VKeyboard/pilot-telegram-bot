#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Arena engine: drives the Chrome that runs inside the Pilot container.

One Chrome, one tab, one arena chat per Pilot user. The bot hands a message and
the user's arena chat URL; the engine types it into the arena composer, presses
Enter, and reads the reply out of the transcript.

Needs: Chrome with --remote-debugging-port=9222, `websocket-client`.
"""

import json
import re
import threading
import time
import urllib.request

import websocket  # websocket-client

ARENA = "https://arena.ai"
COMPOSER = '[role="textbox"][aria-label*="sk" i]'
TRANSCRIPT = 'ol[data-perf-target="transcript"]'


class ChromeError(RuntimeError):
    pass


class Chrome:
    """Minimal CDP client for one page target."""

    def __init__(self, port=9222, timeout=30):
        self.port = port
        self.timeout = timeout
        self._id = 0
        self._ws = None
        self._lock = threading.Lock()
        self._target = None

    # -------------------------------------------------------------- targets

    def _http(self, path):
        url = "http://127.0.0.1:%d%s" % (self.port, path)
        req = urllib.request.Request(url, method="PUT" if path.startswith("/json/new") else "GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def pages(self):
        try:
            return [t for t in self._http("/json/list") if t.get("type") == "page"]
        except Exception as e:
            raise ChromeError("chrome not reachable on %d: %s" % (self.port, e))

    def attach(self, url_filter=None):
        pages = self.pages()
        target = None
        if url_filter:
            for p in pages:
                if url_filter in (p.get("url") or ""):
                    target = p
                    break
        if target is None and pages:
            target = pages[0]
        if target is None:
            target = self._http("/json/new?about:blank")
        if self._ws is None or self._target != target.get("id"):
            self._connect(target)
        return target

    def _connect(self, target):
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
        self._ws = websocket.create_connection(target["webSocketDebuggerUrl"],
                                              timeout=self.timeout,
                                              max_size=32 * 1024 * 1024)
        self._target = target.get("id")

    # -------------------------------------------------------------- cdp

    def call(self, method, **params):
        with self._lock:
            self._id += 1
            msg_id = self._id
            self._ws.send(json.dumps({"id": msg_id, "method": method, "params": params}))
            deadline = time.time() + self.timeout
            while time.time() < deadline:
                raw = self._ws.recv()
                if not raw:
                    raise ChromeError("cdp socket closed")
                data = json.loads(raw)
                if data.get("id") != msg_id:
                    continue
                if "error" in data:
                    raise ChromeError("%s: %s" % (method, data["error"]))
                return data.get("result", {})
            raise ChromeError("%s timed out" % method)

    def eval(self, expr, await_promise=True):
        res = self.call("Runtime.evaluate", expression=expr, returnByValue=True,
                        awaitPromise=await_promise, userGesture=True)
        if res.get("exceptionDetails"):
            raise ChromeError("js error: %s" % str(res["exceptionDetails"])[:300])
        return (res.get("result") or {}).get("value")

    def goto(self, url):
        self.call("Page.enable")
        self.call("Page.navigate", url=url)
        return url

    def url(self):
        return self.eval("location.href")

    def wait_js(self, expr, timeout=30, interval=0.4):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.eval(expr):
                    return True
            except ChromeError:
                pass
            time.sleep(interval)
        return False


class ArenaEngine:
    """Thread-safe: one message at a time through a single arena tab."""

    def __init__(self, port=9222, model=None, answer_timeout=240, log=None):
        self.chrome = Chrome(port=port)
        self.model = model
        self.answer_timeout = answer_timeout
        self.log = log or (lambda m: None)
        self._lock = threading.Lock()

    # -------------------------------------------------------------- helpers

    def _focus_composer(self):
        return self.chrome.eval(
            "(() => { const el = document.querySelector('%s');"
            " if (!el) return false; el.focus();"
            " const sel = window.getSelection(); const r = document.createRange();"
            " r.selectNodeContents(el); r.collapse(false); sel.removeAllRanges(); sel.addRange(r);"
            " return true; })()" % COMPOSER)

    def _type(self, text):
        if not self._focus_composer():
            raise ChromeError("composer not found")
        # a real click on the composer: a page that never had focus ignores key events
        box = self.chrome.eval(
            "(() => { const el=document.querySelector('%s');"
            " if(!el) return null; const r=el.getBoundingClientRect();"
            " return [r.x + r.width/2, r.y + r.height/2]; })()" % COMPOSER)
        if box:
            x, y = box
            for t in ("mousePressed", "mouseReleased"):
                self.chrome.call("Input.dispatchMouseEvent", type=t, x=x, y=y,
                                 button="left", clickCount=1)
            time.sleep(0.3)
            self._focus_composer()
        # trusted text input, then Enter
        self.chrome.call("Input.insertText", text=text)
        time.sleep(0.2)
        for t in ("keyDown", "keyUp"):
            self.chrome.call("Input.dispatchKeyEvent", type=t, key="Enter",
                             code="Enter", windowsVirtualKeyCode=13, nativeVirtualKeyCode=13)

    def _busy(self):
        return bool(self.chrome.eval(
            "(() => { const b=[...document.querySelectorAll('button')]"
            ".some(x=>/stop/i.test(x.getAttribute('aria-label')||x.textContent||''));"
            " const g=/Generating/i.test(document.body.innerText); return b||g; })()"))

    def _last_answer(self):
        return self.chrome.eval("""(() => {
          const ol = document.querySelector('ol[data-perf-target="transcript"]');
          if (!ol) return null;
          const kids = [...ol.children];
          for (const k of kids) {
            const cls = typeof k.className === 'string' ? k.className : '';
            if (cls.indexOf('justify-end') >= 0) continue;      // user message
            const prose = k.querySelector('.prose');
            if (prose && prose.innerText.trim()) return prose.innerText.trim();
          }
          return null;
        })()""")

    # -------------------------------------------------------------- public

    def ask(self, text, chat_url=None, timeout=None):
        """Send one message; returns (answer_text, chat_url)."""
        timeout = timeout or self.answer_timeout
        with self._lock:
            self.chrome.attach("arena.ai")
            if chat_url:
                self.chrome.goto(chat_url)
            else:
                self.chrome.goto(ARENA + "/")
            if not self.chrome.wait_js("!!document.querySelector('%s')" % COMPOSER, timeout=60):
                raise ChromeError("arena composer never appeared (not signed in?)")
            if not chat_url and self.model:
                self._ensure_model()
            before = self._last_answer() if chat_url else None
            self._type(text)
            if not chat_url:
                if not self.chrome.wait_js("location.pathname.startsWith('/c/')", timeout=90):
                    raise ChromeError("chat url never appeared after sending")
                chat_url = self.chrome.url().split("?")[0]
            answer = self._wait_answer(before, timeout)
            return answer, chat_url

    def _ensure_model(self):
        """Pick the configured model once per fresh chat page (best effort)."""
        try:
            current = self.chrome.eval(
                "(() => { const b=[...document.querySelectorAll('button')]"
                ".find(x=>/Model/.test(x.getAttribute('aria-label')||''));"
                " return b ? b.innerText.trim() : ''; })()")
            if self.model and self.model not in (current or ""):
                self.chrome.eval(
                    "(() => { const b=[...document.querySelectorAll('button')]"
                    ".find(x=>/Model/.test(x.getAttribute('aria-label')||'')); if (b) b.click(); return true; })()")
                time.sleep(0.8)
                picked = self.chrome.eval(
                    "(() => { const o=[...document.querySelectorAll('[role=option]')]"
                    ".find(x=>x.innerText.trim().includes(%s)); if (o) { o.click(); return true; } return false; })()"
                    % json.dumps(self.model))
                if not picked:
                    self.log("model %s not found in the picker, using whatever is selected" % self.model)
                time.sleep(0.5)
        except Exception as e:
            self.log("model selection skipped: %s" % e)

    def _wait_answer(self, before, timeout):
        deadline = time.time() + timeout
        stable = 0
        last = None
        while time.time() < deadline:
            time.sleep(1.0)
            try:
                cur = self._last_answer()
                busy = self._busy()
            except ChromeError:
                continue
            if cur and cur != before:
                if cur == last:
                    stable += 1
                else:
                    stable = 0
                    last = cur
                if stable >= 2 and not busy:
                    return cur
            else:
                stable = 0
                last = cur
        raise ChromeError("no answer within %ss" % timeout)

    # -------------------------------------------------------------- misc

    def health(self):
        try:
            pages = self.chrome.pages()
        except Exception as e:
            return {"chrome": False, "error": str(e)}
        return {"chrome": True, "pages": len(pages),
                "arena_pages": [p.get("url") for p in pages if "arena.ai" in (p.get("url") or "")]}

    def chat_id(self, chat_url):
        m = re.search(r"/c/([0-9a-f\-]{8,})", chat_url or "")
        return m.group(1) if m else None
