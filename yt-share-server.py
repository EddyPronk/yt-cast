#!/usr/bin/env python3
"""Receive YouTube links over Wi-Fi (e.g. from Android's share menu) and cast them.

Endpoints:
  GET  /         small page: paste a URL, cast, stop, see what's playing
  POST /cast     body: form field `url` (or `text`), JSON {"url": ...}, or raw text.
                 Any text containing a YouTube link works (shared text often has
                 the title in front). Optional `keep=1` saves the video (yt-cast -k).
                 A new cast replaces the one that's playing.
  POST /stop     stop playback
  GET  /status   JSON: what's playing

Settings (environment):
  YT_SHARE_PORT   port (default 8765)
  YT_SHARE_TOKEN  if set, requests must send it as `token` (form/JSON/query) or
                  an "Authorization: Bearer <token>" header
  YT_SHARE_KEEP   1 = always keep downloaded videos (default 0)
  YT_SHARE_DIR    where kept videos go (default ~/Videos)
  YT_SHARE_CMD    command to run instead of yt-cast (testing)
"""
import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("YT_SHARE_PORT", "8765"))
TOKEN = os.environ.get("YT_SHARE_TOKEN", "")
ALWAYS_KEEP = os.environ.get("YT_SHARE_KEEP", "0") == "1"
SAVE_DIR = Path(os.environ.get("YT_SHARE_DIR", Path.home() / "Videos")).expanduser()
CMD = os.environ.get("YT_SHARE_CMD", str(HERE / "yt-cast")).split()
LOG = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "yt-cast" / "share-server.log"

YT_RE = re.compile(r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/[^\s\"'<>]+")

lock = threading.Lock()
job = {"proc": None, "url": None, "started": None, "keep": False}


def log(msg):
    line = "%s %s" % (time.strftime("%F %T"), msg)
    print(line, file=sys.stderr, flush=True)


def stop_job():
    """Stop the running yt-cast like Ctrl-C would, so it cleans up (and stops the TV)."""
    p = job["proc"]
    if not p or p.poll() is not None:
        return False
    log("stopping %s" % job["url"])
    try:
        os.killpg(p.pid, signal.SIGINT)
        p.wait(timeout=25)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGTERM)
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return True


def start_job(url, keep):
    with lock:
        stop_job()
        SAVE_DIR.mkdir(parents=True, exist_ok=True)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        args = CMD + (["-k"] if keep else []) + [url]
        log("casting %s%s" % (url, " (keep)" if keep else ""))
        out = open(LOG, "a")
        out.write("\n== %s %s\n" % (time.strftime("%F %T"), " ".join(args)))
        out.flush()
        job.update(
            proc=subprocess.Popen(args, cwd=SAVE_DIR, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, start_new_session=True),
            url=url, started=time.time(), keep=keep)
        out.close()


def status():
    p = job["proc"]
    running = bool(p and p.poll() is None)
    return {
        "playing": running,
        "url": job["url"],
        "keep": job["keep"],
        "since": time.strftime("%T", time.localtime(job["started"])) if job["started"] else None,
        "exit_code": None if running or not p else p.returncode,
    }


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>yt-share</title>
<style>body{font:16px system-ui,sans-serif;max-width:32em;margin:2em auto;padding:0 1em}
input[type=text]{width:100%%;padding:.5em;box-sizing:border-box}button{padding:.5em 1.2em;margin:.5em .5em 0 0}
.s{color:#555;margin-top:1.5em;word-break:break-all}</style></head><body>
<h1>Cast to TV</h1>
<form method="post" action="/cast">
<input type="text" name="url" placeholder="YouTube link" autofocus>%(token)s
<label><input type="checkbox" name="keep" value="1"%(keep)s> keep video</label><br>
<button>Cast</button><button formaction="/stop">Stop</button></form>
<p class="s">%(status)s</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        log("%s %s" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj) + "\n")

    def _params(self):
        """Merge query string and body (form, JSON or raw text) into one dict."""
        q = {k: v[-1] for k, v in parse_qs(urlparse(self.path).query).items()}
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace") if n else ""
        ctype = self.headers.get("Content-Type", "")
        if "application/x-www-form-urlencoded" in ctype:
            q.update({k: v[-1] for k, v in parse_qs(body).items()})
        elif "application/json" in ctype:
            try:
                q.update({k: str(v) for k, v in json.loads(body).items()})
            except (ValueError, AttributeError):
                pass
        elif body:
            q.setdefault("text", body)
        return q

    def _authorized(self, p):
        if not TOKEN:
            return True
        auth = self.headers.get("Authorization", "")
        return p.get("token") == TOKEN or auth == "Bearer " + TOKEN

    def _wants_html(self):
        return "text/html" in self.headers.get("Accept", "")

    def _page(self):
        s = status()
        if s["playing"]:
            st = "Playing since %s: %s" % (s["since"], html.escape(s["url"]))
        elif s["url"]:
            st = "Last: %s (finished, exit %s)" % (html.escape(s["url"]), s["exit_code"])
        else:
            st = "Nothing playing."
        tok = '<input type="hidden" name="token" value="%s">' % html.escape(TOKEN) if TOKEN else ""
        self._send(200, PAGE % {"status": st, "token": tok, "keep": " checked" if ALWAYS_KEEP else ""},
                   "text/html")

    def _redirect_home(self):
        self.send_response(303)
        self.send_header("Location", "/" + ("?token=" + TOKEN if TOKEN else ""))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        p = {k: v[-1] for k, v in parse_qs(urlparse(self.path).query).items()}
        if path in ("/", "/index.html"):
            if not self._authorized(p):
                return self._send(403, "Forbidden: add ?token=...\n", "text/plain")
            return self._page()
        if path == "/status":
            if not self._authorized(p):
                return self._json(403, {"error": "bad token"})
            return self._json(200, status())
        self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        p = self._params()
        if not self._authorized(p):
            return self._json(403, {"error": "bad token"})
        if path == "/cast":
            m = YT_RE.search(p.get("url") or p.get("text") or "")
            if not m:
                return self._json(400, {"error": "no YouTube link found"})
            keep = ALWAYS_KEEP or p.get("keep") in ("1", "true", "on", "yes")
            # Stopping the previous cast can take a few seconds: do it off the request.
            threading.Thread(target=start_job, args=(m.group(0), keep), daemon=True).start()
            return self._redirect_home() if self._wants_html() else self._json(202, {"casting": m.group(0), "keep": keep})
        if path == "/stop":
            with lock:
                stopped = stop_job()
            return self._redirect_home() if self._wants_html() else self._json(200, {"stopped": stopped})
        self._json(404, {"error": "not found"})


def shutdown(*_):
    with lock:
        stop_job()
    os._exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    log("listening on port %d (token %s, kept videos -> %s)" % (PORT, "on" if TOKEN else "off", SAVE_DIR))
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
