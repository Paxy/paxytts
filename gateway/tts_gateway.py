#!/usr/bin/env python3
"""TTS gateway: HTTP front-end in front of a GPU TTS box that sleeps when idle.

Why a gateway at all? A plain TCP proxy cannot
  1. wake the GPU machine when a request arrives while it is asleep,
  2. pick the GPU engine and fall back to a CPU engine when VRAM is taken,
  3. shut the machine down again when nobody is reading,
  4. stop the *host's own* idle-suspend from killing long playback,
  5. turn a web page URL into plain text for the reader (``/page``).

Endpoints (all except ``/health`` require the API token)
    GET  /health                 -> gateway + upstream state, no wake-up
    GET  /page?url=...           -> {"title", "text", "chars"} extracted from a web page
    GET  /hold?minutes=N         -> keep the machine awake for N minutes (0 = release)
    GET  /tts?text=...&fmt=pcm16 -> proxied to the active engine

Configuration is environment only, so nothing private ends up in the repo:

    TTS_HOST             hostname/IP of the GPU box            (default 192.168.1.50)
    GPU_PORT             port of the GPU engine                (default 8781)
    CPU_PORT             port of the CPU fallback engine       (default 8782)
    GW_PORT              listen port                           (default 8790)
    IDLE_TTL             seconds of silence before shutdown    (default 300)
    WAKE_TIMEOUT         seconds to wait for the box to boot   (default 150)
    TOKEN_FILE           file with the API token               (default /etc/paxytts/token)
    WAKE_CMD             shell command that powers the box on  (e.g. wakeonlan AA:BB:CC:DD:EE:FF)
    SLEEP_CMD            shell command that suspends it        (e.g. ssh tts@box 'systemctl suspend')
    INHIBIT_CMD          optional: block the box's own idle suspend while reading
    ALLOW_INHIBIT_CMD    optional: restore it afterwards
    BUSY_CMD             optional: command on the host printing {"busy": bool, "reasons": [...]}
                         (see tools/host_busy.py) — checked before every suspend
    BUSY_CHECK           set to 0 to disable the busy check          (default 1)
    BUSY_POLL            seconds to cache the busy answer            (default 25)

Token is accepted as ``?token=``, ``X-Api-Token:`` or ``Authorization: Bearer``.
"""
from __future__ import annotations

import hmac
import http.client
import json
import os
import socket
import subprocess
import threading
import time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TTS_HOST = os.environ.get("TTS_HOST", "192.168.1.50")
GPU_PORT = int(os.environ.get("GPU_PORT", "8781"))
CPU_PORT = int(os.environ.get("CPU_PORT", "8782"))
LISTEN = ("0.0.0.0", int(os.environ.get("GW_PORT", "8790")))
IDLE_TTL = int(os.environ.get("IDLE_TTL", "300"))
WAKE_TIMEOUT = int(os.environ.get("WAKE_TIMEOUT", "150"))
TOKEN_FILE = os.environ.get("TOKEN_FILE", "/etc/paxytts/token")
WAKE_CMD = os.environ.get("WAKE_CMD", "")
SLEEP_CMD = os.environ.get("SLEEP_CMD", "")
INHIBIT_CMD = os.environ.get("INHIBIT_CMD", "")
ALLOW_INHIBIT_CMD = os.environ.get("ALLOW_INHIBIT_CMD", "")
BUSY_CMD = os.environ.get("BUSY_CMD", "")
BUSY_CHECK = bool(BUSY_CMD) and os.environ.get("BUSY_CHECK", "1") != "0"
BUSY_POLL = int(os.environ.get("BUSY_POLL", "25"))

_lock = threading.Lock()
_state = {"last_activity": 0.0, "waking": False, "last_engine": None,
          "hold_until": 0.0, "suspend_allowed": None, "busy": None, "busy_checked": 0.0,
          "busy_log": None, "busy_log_t": 0.0}


def _load_token() -> str:
    t = os.environ.get("TTS_TOKEN", "").strip()
    if t:
        return t
    try:
        return Path(TOKEN_FILE).read_text().strip()
    except OSError:
        return ""


TOKEN = _load_token()


# ---------------------------------------------------------------- host control
def _run(cmd: str, timeout: int = 60) -> bool:
    if not cmd:
        print("no command configured for this action", flush=True)
        return False
    try:
        r = subprocess.run(cmd, shell=True, timeout=timeout, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"cmd failed ({r.returncode}): {cmd[:60]}... {r.stderr.strip()[:120]}", flush=True)
        return r.returncode == 0
    except Exception as exc:  # noqa: BLE001
        print(f"cmd error: {exc}", flush=True)
        return False


def port_open(port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((TTS_HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def set_idle_suspend(allowed: bool) -> None:
    """Block/allow the *box's* own idle suspend (desktop idle timer, logind, ...)."""
    ok = _run(ALLOW_INHIBIT_CMD if allowed else INHIBIT_CMD, timeout=45)
    if ok:
        _state["suspend_allowed"] = allowed
        print(f"host idle-suspend: {'allowed' if allowed else 'BLOCKED'}", flush=True)


def wake_host() -> bool:
    if port_open(GPU_PORT) or port_open(CPU_PORT):
        return True
    with _lock:
        if not _state["waking"]:
            _state["waking"] = True
            print("host asleep -> waking", flush=True)
            _run(WAKE_CMD)
        else:
            print("wake already in progress, waiting", flush=True)
    deadline = time.time() + WAKE_TIMEOUT
    while time.time() < deadline:
        if port_open(GPU_PORT) or port_open(CPU_PORT):
            time.sleep(2)                       # let the model finish loading
            with _lock:
                _state["waking"] = False
            print("host up", flush=True)
            return True
        time.sleep(2)
    with _lock:
        _state["waking"] = False
    print("host did not come up in time", flush=True)
    return False


# ---------------------------------------------------------------- upstream
def upstream_health(port: int, timeout: float = 4.0) -> dict | None:
    try:
        c = http.client.HTTPConnection(TTS_HOST, port, timeout=timeout)
        c.request("GET", "/health")
        r = c.getresponse()
        body = r.read()
        c.close()
        return json.loads(body.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


def pick_upstream() -> int | None:
    h = upstream_health(GPU_PORT)
    if h and h.get("ok"):
        _state["last_engine"] = "gpu"
        return GPU_PORT
    h2 = upstream_health(CPU_PORT)
    if h2 and h2.get("ok"):
        _state["last_engine"] = "cpu"
        return CPU_PORT
    return None


_busy_cache: dict = {"t": 0.0, "v": None}


def host_busy(force: bool = False) -> dict:
    """Ask the host whether anything else is using it (render, download, guest, a human).

    ``busy=True``  -> do not suspend it, and do not hand idle control back to its own timer
    ``busy=False`` -> free
    ``busy=None``  -> the probe failed; never suspend blind
    """
    if not BUSY_CHECK:
        return {"busy": False, "reasons": []}
    now = time.time()
    if not force and _busy_cache["v"] is not None and (now - _busy_cache["t"]) < BUSY_POLL:
        return _busy_cache["v"]
    try:
        r = subprocess.run(BUSY_CMD, shell=True, capture_output=True, text=True,
                           timeout=BUSY_POLL + 20)
        lines = (r.stdout or "").strip().splitlines()
        if r.returncode != 0 or not lines:
            raise RuntimeError(f"exit {r.returncode}: {(r.stderr or '').strip()[:120]}")
        v = json.loads(lines[-1])
        v.setdefault("reasons", [])
    except Exception as exc:  # noqa: BLE001
        v = {"busy": None, "reasons": [f"busy check failed ({type(exc).__name__})"]}
    _busy_cache.update(t=now, v=v)
    return v


def idle_watchdog() -> None:
    while True:
        time.sleep(15)
        hold = _state["hold_until"] - time.time()
        last = _state["last_activity"]
        awake = port_open(GPU_PORT, 1.0) or port_open(CPU_PORT, 1.0)
        reader_active = bool(last) and (time.time() - last) < IDLE_TTL
        b = host_busy() if (awake and hold <= 0) else {"busy": False, "reasons": []}
        busy = " ".join(b.get("reasons") or []) if b.get("busy") else ""
        _state["busy"] = busy or None
        _state["busy_checked"] = _busy_cache["t"]
        need = hold > 0 or reader_active or bool(busy)
        cur = _state["suspend_allowed"]
        if (cur is None or need != (not cur)) and awake:
            set_idle_suspend(not need)          # reading OR working: no self-suspend
        if busy:
            msg = f"host busy: {busy}"
            if msg != _state["busy_log"] or (time.time() - _state["busy_log_t"]) > 300:
                print(msg + " -> not suspending", flush=True)
                _state["busy_log"], _state["busy_log_t"] = msg, time.time()
        elif _state["busy_log"]:
            print("host no longer busy", flush=True)
            _state["busy_log"] = None
        if hold > 0 or busy:
            continue
        if last and (time.time() - last) > IDLE_TTL:
            if not awake:
                _state["last_activity"] = 0.0
                continue
            b2 = host_busy(force=True)          # last look, right before suspending
            if b2.get("busy") is not False:
                why = "; ".join(b2.get("reasons") or []) or "busy check failed"
                print(f"before suspend: {why} -> not suspending, retry in 2 min", flush=True)
                _state["last_activity"] = time.time() - IDLE_TTL + 120
                continue
            if _state["suspend_allowed"] is not True:
                set_idle_suspend(True)          # hand idle control back...
            print(f"idle {IDLE_TTL}s -> shutting the host down", flush=True)
            _run(SLEEP_CMD)                     # ...then suspend it
            _state["last_activity"] = 0.0


# ---------------------------------------------------------------- page reader
class _PageText(HTMLParser):
    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg"}
    KEEP = {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "article", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.title, self._buf = [], "", []
        self._skip, self._in_title = 0, False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.KEEP:
            self._buf = []

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.KEEP:
            t = " ".join("".join(self._buf).split())
            if len(t) > 20:
                self.parts.append(t)
            self._buf = []

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self._buf.append(data)


def extract_page(url: str, timeout: float = 20.0) -> dict:
    import urllib.request

    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130 Safari/537.36",
        "Accept-Language": "sr,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    html = raw.decode(charset, "replace")
    p = _PageText()
    p.feed(html)
    text = "\n".join(p.parts)
    if len(text) < 200:                       # fallback for odd markup
        import re
        text = " ".join(re.sub(r"<[^>]+>", " ", html).split())
    text = text[:20000]
    return {"title": " ".join(p.title.split())[:200], "chars": len(text), "text": text}


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "tts-gateway/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def _auth_ok(self, qs: dict) -> bool:
        if not TOKEN:
            return True
        supplied = (qs.get("token") or [""])[0] or self.headers.get("X-Api-Token", "")
        if not supplied:
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        return bool(supplied) and hmac.compare_digest(supplied, TOKEN)

    def _send_json(self, obj: dict, code: int = 200) -> None:
        data = json.dumps(obj).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                      # the phone hung up (skip/stop) — not an error

    def _proxy(self, port: int, path: str, body: bytes = b"", method: str = "GET") -> None:
        c = http.client.HTTPConnection(TTS_HOST, port, timeout=120)
        headers = {}
        if body:
            headers["Content-Type"] = self.headers.get("Content-Type", "application/json")
        c.request(method, path, body=body or None, headers=headers)
        r = c.getresponse()
        try:
            self.send_response(r.status)
        except (BrokenPipeError, ConnectionResetError):
            c.close()
            return
        for k, v in r.getheaders():
            if k.lower() in ("transfer-encoding", "connection", "content-length"):
                continue
            self.send_header(k, v)
        data = r.read()
        try:
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass                      # the client gave up mid-response
        c.close()

    def _handle(self, method: str) -> None:
        path = urlsplit(self.path)
        qs = parse_qs(path.query)
        body = b""
        if method == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""

        if path.path == "/health":
            gpu = upstream_health(GPU_PORT, 2.0)
            cpu = upstream_health(CPU_PORT, 2.0)
            self._send_json({
                "ok": bool((gpu and gpu.get("ok")) or (cpu and cpu.get("ok"))),
                "host_awake": bool(gpu or cpu),
                "gpu_engine": (gpu or {}).get("ok", False),
                "cpu_engine": (cpu or {}).get("ok", False),
                "last_engine": _state["last_engine"],
                "idle_ttl_s": IDLE_TTL,
                "hold_remaining_s": int(max(0, _state["hold_until"] - time.time())),
                "waking": _state["waking"],
                "busy": _state["busy"],
                "busy_checked_s_ago": (int(time.time() - _state["busy_checked"])
                                       if _state["busy_checked"] else None),
                "auth_required": bool(TOKEN),
            })
            return

        if not self._auth_ok(qs):
            self._send_json({"ok": False, "error": "invalid token"}, 401)
            return

        if path.path == "/page":
            url = (qs.get("url") or [""])[0]
            if not url.startswith("http"):
                self._send_json({"ok": False, "error": "url must start with http"}, 400)
                return
            try:
                page = extract_page(url)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 502)
                return
            page.update({"ok": True, "url": url})
            self._send_json(page)
            return

        if path.path == "/hold":
            try:
                minutes = float((qs.get("minutes") or ["0"])[0])
            except ValueError:
                minutes = 0.0
            if minutes <= 0:
                _state["hold_until"] = 0.0
                set_idle_suspend(True)
                print("hold released", flush=True)
            else:
                _state["hold_until"] = time.time() + minutes * 60
                set_idle_suspend(False)
                print(f"hold for {minutes:.0f} min", flush=True)
            self._send_json({"ok": True,
                             "hold_remaining_s": int(max(0, _state["hold_until"] - time.time()))})
            return

        if path.path.startswith("/tts"):
            if not wake_host():
                self._send_json({"ok": False, "error": "host unreachable"}, 503)
                return
            port = pick_upstream()
            if not port:
                self._send_json({"ok": False, "error": "no engine ready"}, 503)
                return
            _state["last_activity"] = time.time()
            self._proxy(port, self.path, body, method)
            return

        self._send_json({"ok": False, "error": "unknown path"}, 404)

    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")


def main() -> None:
    threading.Thread(target=idle_watchdog, daemon=True).start()
    srv = ThreadingHTTPServer(LISTEN, Handler)
    print(f"gateway {LISTEN[0]}:{LISTEN[1]} -> {TTS_HOST}:{GPU_PORT}(gpu) / {CPU_PORT}(cpu), "
          f"idle_ttl={IDLE_TTL}s, token={'on' if TOKEN else 'OFF'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
