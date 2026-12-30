#!/usr/bin/env python3
"""Single public port for the Pilot container.

  /            -> bot health server (127.0.0.1:HEALTH_PORT)
  /vnc/*       -> noVNC (websockify on 127.0.0.1:NOVNC_PORT), HTTP and WebSocket

Free hosts expose one port only, so the browser's screen has to share it with
the bot's health endpoint.
"""
import os
import socket
import socketserver
import threading

LISTEN = int(os.environ.get("PROXY_PORT", os.environ.get("PORT", "7860")))
NOVNC = ("127.0.0.1", int(os.environ.get("NOVNC_PORT", "6080")))
HEALTH = ("127.0.0.1", int(os.environ.get("HEALTH_PORT", "7861")))
VNC_PREFIX = "/vnc"


def read_head(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
        if len(data) > 65536:
            break
    return data


def pump(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except Exception:
            pass


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        head = read_head(sock)
        if not head:
            return
        head_part, _, body = head.partition(b"\r\n\r\n")
        lines = head_part.split(b"\r\n")
        try:
            method, path, version = lines[0].decode("latin1").split(" ")
        except Exception:
            return
        low = head_part.lower()
        is_ws = b"upgrade: websocket" in low
        if is_ws or path.startswith(VNC_PREFIX):
            target = NOVNC
            if not is_ws:
                rest = path[len(VNC_PREFIX):] or "/"
                lines[0] = ("%s %s %s" % (method, rest, version)).encode("latin1")
                head_part = b"\r\n".join(lines)
        else:
            target = HEALTH
        try:
            back = socket.create_connection(target, timeout=15)
        except Exception:
            sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        back.sendall(head_part + b"\r\n\r\n" + body)
        t = threading.Thread(target=pump, args=(sock, back), daemon=True)
        t.start()
        pump(back, sock)
        t.join(timeout=5)
        try:
            back.close()
        except Exception:
            pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    print("proxy on :%d -> health :%d, novnc :%d" % (LISTEN, HEALTH[1], NOVNC[1]), flush=True)
    Server(("0.0.0.0", LISTEN), Handler).serve_forever()
