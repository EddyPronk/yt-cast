"""Serve one file over HTTP while it is still being written (like `tail -f`).

Usage: python tail-serve.py FILE DONE_MARKER PORT [OWNER_PID] [SIZE_HINT]

While FILE is growing:
- "bytes=X-" (including X = 0): 206 from byte X, streamed as it grows, with
  SIZE_HINT (expected final size) as the total. The Chromecast receiver needs a
  total size: without one, a dropped connection looks like the end of the video;
  with one, it reconnects with the next range and resumes. It also gives up on a
  206 that only covers the bytes available so far ("bytes 0-N/*"), which is
  what this falls back to when there is no hint.
- No Range header: 200, streamed as it grows, no Content-Length; the body ends
  when DONE_MARKER exists and the end is reached.
Once DONE_MARKER exists: normal range handling with the real size (a request
past the end gets 416, which the TV sends when playback finishes).
Exits when OWNER_PID (if given, 0 = none) is gone.
"""
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

path, done_marker, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
owner = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] != "0" else None
size_hint = int(sys.argv[5]) if len(sys.argv) > 5 else None
test_cut = int(os.environ.get("TAIL_SERVE_TEST_CUT", "0"))  # testing: drop 1st connection after N bytes
mime = "video/webm" if path.endswith(".webm") else "video/x-matroska"
MIN_CHUNK = 2 * 1024 * 1024  # while growing, wait for at least this much past X (or 3 s)
BUF = 256 * 1024
RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)$")


def size():
    try:
        return os.path.getsize(path)
    except FileNotFoundError:
        return 0


def done():
    return os.path.exists(done_marker)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("tail-serve: %s %s range=%s\n"
                         % (self.address_string(), fmt % args, self.headers.get("Range")))

    def _common(self):
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-cache")

    def do_HEAD(self):
        self.send_response(200)
        self._common()
        if done():
            self.send_header("Content-Length", str(size()))
        self.end_headers()

    def do_GET(self):
        m = RANGE_RE.match(self.headers.get("Range", "").strip())
        try:
            first = int(m.group(1)) if m else 0
            last = int(m.group(2)) if m and m.group(2) else None
            if done() and m:
                self._range(first, last)
            elif not done() and m and last is None and size_hint:
                self._tail_from(first)
            elif not done() and first == 0 and last is None:
                self._tail()
            elif m:
                self._range(first, last)
            else:
                self._tail()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _tail(self):
        """Whole file as it grows; body ends when the connection closes."""
        self.send_response(200)
        self._common()
        if done():
            self.send_header("Content-Length", str(size()))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self._stream(0, None)

    def _tail_from(self, first):
        """Reconnect while growing: 206 from `first`, total = size hint, streamed as it grows."""
        while size() <= first and not done():
            time.sleep(0.1)
        total = max(size_hint, size())
        if first >= total:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % total)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(206)
        self._common()
        self.send_header("Content-Range", "bytes %d-%d/%d" % (first, total - 1, total))
        self.send_header("Content-Length", str(total - first))
        self.end_headers()
        self._stream(first, total - first)
        self.close_connection = True  # real file may end short of the hint

    def _stream(self, first, limit):
        """Send from `first`, waiting for growth, until done+EOF or `limit` bytes."""
        global test_cut
        sent = 0
        with open(path, "rb") as f:
            f.seek(first)
            while limit is None or sent < limit:
                chunk = f.read(BUF if limit is None else min(BUF, limit - sent))
                if chunk:
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    if test_cut and sent >= test_cut:
                        test_cut = 0
                        self.close_connection = True
                        return
                elif done():
                    break
                else:
                    time.sleep(0.2)

    def _range(self, first, last):
        # Wait for byte `first` (plus a reasonable chunk) to exist.
        deadline = time.time() + 3
        while not done() and (size() <= first or (size() - first < MIN_CHUNK and time.time() < deadline)):
            time.sleep(0.1)
        total_known = done()
        avail = size()
        if first >= avail:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % avail)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        end = avail - 1 if last is None else min(last, avail - 1)
        length = end - first + 1
        self.send_response(206)
        self._common()
        self.send_header("Content-Range", "bytes %d-%d/%s" % (first, end, avail if total_known else "*"))
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(first)
            while length > 0:
                chunk = f.read(min(BUF, length))
                if not chunk:
                    break
                self.wfile.write(chunk)
                length -= len(chunk)


def watch_owner():
    while True:
        try:
            os.kill(owner, 0)
        except ProcessLookupError:
            os._exit(0)
        time.sleep(1)


if owner:
    threading.Thread(target=watch_owner, daemon=True).start()
ThreadingHTTPServer.allow_reuse_address = True
ThreadingHTTPServer(("", port), Handler).serve_forever()
