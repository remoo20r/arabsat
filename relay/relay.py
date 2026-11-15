"""Arabesk TV video relay (runs on the free Oracle server).

The iPhone web app can't play movies straight from the IPTV servers (they only speak plain http and send a
broken Accept-Ranges header), so the video passes through here instead of through the Google server.
Oracle's free plan includes 10 TB/month of outgoing data; a monthly counter stops the relay well before that.

GET /px/<s>/<kind>/<u>/<p>/<file>  -> streams the file (the real address is asked from the main server's /play)
GET /health                         -> {"ok": true, "month": ..., "gb": ..., "cap_gb": ...}
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAIN = os.environ.get("MAIN", "http://arabsat.34-74-192-199.sslip.io")
PORT = int(os.environ.get("PORT", "8080"))
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("STATE_DIR", "/var/lib/arabesk-relay")
CAP_GB = float(os.environ.get("CAP_GB", "9000"))     # Oracle free plan: 10 TB/month outbound
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"

_lock = threading.Lock()
_resolved = {}   # play path -> (time, real url)

# Memory cache of movie pieces customers already watched (faster start/seek, fewer trips to the IPTV server).
# Only on the big server: up to ~30% of its memory.
BS = 1024 * 1024
try:
    _mem = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
except Exception:
    _mem = 0
CACHE_MAX = int(float(os.environ.get("CACHE_GB", "0")) * 1024 ** 3) or (int(_mem * 0.3) if _mem > 4 * 1024 ** 3 else 0)
_cache = __import__("collections").OrderedDict()   # (path, block) -> bytes
_sizes = {}                                        # path -> full file size
_cache_bytes = 0
_clock = threading.Lock()


def cache_get(key):
    with _clock:
        b = _cache.get(key)
        if b is not None:
            _cache.move_to_end(key)
        return b


def cache_put(key, data):
    global _cache_bytes
    if not CACHE_MAX or len(data) != BS:
        return
    with _clock:
        if key in _cache:
            return
        _cache[key] = data
        _cache_bytes += len(data)
        while _cache_bytes > CACHE_MAX and _cache:
            _, old = _cache.popitem(last=False)
            _cache_bytes -= len(old)


# How many viewers at once before new ones are told "full" (the iPhone app then uses VLC, which costs nothing).
# Small AMD server ~50 Mbit/s -> 12 viewers; the big Arm server ~2 Gbit/s -> 300.
MAX_VIEWERS = int(os.environ.get("MAX_VIEWERS", "0")) or (300 if _mem > 4 * 1024 ** 3 else 12)
_active = {}   # (client ip, file) -> open requests
_alock = threading.Lock()


def viewers():
    with _alock:
        return len({k[0] + "|" + k[1].split("/", 3)[-1] for k in _active})


# The small server hands videos to the big Arm server once it exists (watch.sh writes its address here)
_peer = {"t": 0, "url": ""}


def peer():
    if time.time() - _peer["t"] < 30:
        return _peer["url"]
    _peer["t"] = time.time()
    url = ""
    try:
        with open(os.path.join(STATE, "peer")) as f:
            cand = f.read().strip()
        if cand:
            with urllib.request.urlopen(cand + "/health", timeout=4) as r:
                if json.loads(r.read()).get("ok"):
                    url = cand
    except Exception:
        url = ""
    _peer["url"] = url
    return url


def watch_status():
    def tail(name, n):
        try:
            with open(os.path.join(STATE, name), errors="replace") as f:
                return f.read()[-n:].strip()
        except Exception:
            return ""
    return {"cli": os.path.exists("/opt/oci/bin/oci"), "log": tail("watch.log", 300), "err": tail("watch.err", 300),
            "ran": int(os.path.getmtime(os.path.join(STATE, "watch.err"))) if os.path.exists(os.path.join(STATE, "watch.err")) else 0}


def parse_range(h):
    try:
        a, b = h.split("=", 1)[1].split(",")[0].split("-")
        return int(a), (int(b) if b.strip() else None)
    except Exception:
        return None, None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_noredir = urllib.request.build_opener(NoRedirect)


def traffic():
    try:
        with open(os.path.join(STATE, "traffic.json")) as f:
            t = json.load(f)
    except Exception:
        t = {}
    m = time.strftime("%Y-%m")
    return t if t.get("month") == m else {"month": m, "bytes": 0}


def add_traffic(n):
    if n <= 0:
        return
    with _lock:
        t = traffic()
        t["bytes"] = int(t["bytes"]) + n
        os.makedirs(STATE, exist_ok=True)
        tmp = os.path.join(STATE, "traffic.json.tmp")
        with open(tmp, "w") as f:
            json.dump(t, f)
        os.replace(tmp, os.path.join(STATE, "traffic.json"))


def resolve(path):
    """Ask the main server where this file really is (it answers with a redirect; no video passes there)."""
    hit = _resolved.get(path)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    req = urllib.request.Request(MAIN + "/play/" + path, headers={"User-Agent": UA})
    try:
        r = _noredir.open(req, timeout=15)
        loc = r.headers.get("Location")
        r.close()
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) else None
        if not loc:
            raise
    if not loc or not loc.startswith(("http://", "https://")):
        raise ValueError("no address")
    if len(_resolved) > 5000:
        _resolved.clear()
    _resolved[path] = (time.time(), loc)
    return loc


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Range")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")

    def small(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.end_headers()
        self.wfile.write(b)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            t = traffic()
            return self.small(200, {"ok": True, "month": t["month"], "gb": round(t["bytes"] / 1024 ** 3, 2), "cap_gb": CAP_GB,
                                    "cache_mb": _cache_bytes // BS, "peer": _peer["url"], "watch": watch_status(),
                                    "viewers": viewers(), "max_viewers": MAX_VIEWERS})
        parts = path.split("/")
        if len(parts) != 7 or parts[1] != "px" or parts[3] not in ("live", "movie", "series"):
            return self.small(404, {"error": "not found"})
        if traffic()["bytes"] >= CAP_GB * 1024 ** 3:
            return self.small(429, {"error": "cap"})
        rel = "/".join(parts[2:])
        pu = peer()
        if pu:
            self.send_response(302)
            self.send_header("Location", pu + path)
            self.send_header("Content-Length", "0")
            self.cors()
            self.end_headers()
            return
        live = parts[3] == "live"
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        key = (ip, rel)
        with _alock:
            known = key in _active
            busy = not known and len({k[0] + "|" + k[1].split("/", 3)[-1] for k in _active}) >= MAX_VIEWERS
            if not busy:
                _active[key] = _active.get(key, 0) + 1
        if busy:
            return self.small(503, {"error": "full"})
        try:
            return self.stream(parts, rel, live)
        finally:
            with _alock:
                n = _active.get(key, 1) - 1
                if n > 0:
                    _active[key] = n
                else:
                    _active.pop(key, None)

    def stream(self, parts, rel, live):
        start, end = parse_range(self.headers.get("Range", "bytes=0-"))
        if not live and CACHE_MAX and start is not None and rel in _sizes and cache_get((rel, start // BS)) is not None:
            return self.from_cache(rel, start, end)
        try:
            target = resolve(rel)
        except Exception:
            return self.small(502, {"error": "Server not reachable"})
        hdr = {"User-Agent": self.headers.get("User-Agent") or UA}
        if self.headers.get("Range"):
            hdr["Range"] = self.headers["Range"]
        try:
            r = urllib.request.urlopen(urllib.request.Request(target, headers=hdr), timeout=20)
        except urllib.error.HTTPError as e:
            _resolved.pop(rel, None)
            return self.small(e.code if e.code in (401, 403, 404, 429, 509) else 502, {"error": "upstream %d" % e.code})
        except Exception:
            _resolved.pop(rel, None)
            return self.small(504, {"error": "Server not reachable"})
        total = None
        cr = r.headers.get("Content-Range") or ""
        if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
            total = int(cr.rsplit("/", 1)[1])
            _sizes[rel] = total
        off = start if (r.status == 206 and start is not None) else 0
        self.send_response(r.status)
        for h in ("Content-Type", "Content-Length", "Content-Range"):
            if r.headers.get(h):
                self.send_header(h, r.headers[h])
        if not live and (r.status == 206 or r.headers.get("Content-Length")):
            self.send_header("Accept-Ranges", "bytes")   # the IPTV servers send a value iPhones refuse
        if not r.headers.get("Content-Length"):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.end_headers()
        if self.command == "HEAD":
            r.close()
            return
        sent = 0
        pending = bytearray()
        bstart = None if live or not CACHE_MAX else off
        if bstart is not None and bstart % BS:
            skip = BS - bstart % BS   # only whole, aligned pieces go to the cache
        else:
            skip = 0
        try:
            while True:
                chunk = r.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
                sent += len(chunk)
                if bstart is not None:
                    c = chunk
                    if skip:
                        cut = min(skip, len(c)); skip -= cut; c = c[cut:]
                        if not skip:
                            bstart = (off // BS + 1) * BS
                    if c:
                        pending += c
                        while len(pending) >= BS:
                            cache_put((rel, bstart // BS), bytes(pending[:BS]))
                            del pending[:BS]
                            bstart += BS
                if sent >= 64 * 1024 * 1024:
                    add_traffic(sent)
                    sent = 0
        except Exception:
            self.close_connection = True
        finally:
            r.close()
            add_traffic(sent)


    def from_cache(self, rel, start, end):
        total = _sizes[rel]
        end = total - 1 if end is None or end >= total else end
        if start > end:
            return self.small(416, {"error": "range"})
        self.send_response(206)
        self.send_header("Content-Type", "video/mp4" if rel.endswith(".mp4") else "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.end_headers()
        if self.command == "HEAD":
            return
        pos, sent = start, 0
        try:
            while pos <= end:   # serve the cached pieces...
                b = cache_get((rel, pos // BS))
                if b is None:
                    break
                piece = b[pos % BS: min(BS, end - (pos // BS) * BS + 1)]
                self.wfile.write(piece)
                pos += len(piece)
                sent += len(piece)
            if pos <= end:      # ...then the rest from the IPTV server
                target = resolve(rel)
                hdr = {"User-Agent": self.headers.get("User-Agent") or UA, "Range": "bytes=%d-%d" % (pos, end)}
                with urllib.request.urlopen(urllib.request.Request(target, headers=hdr), timeout=20) as r:
                    while True:
                        chunk = r.read(64 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        sent += len(chunk)
        except Exception:
            self.close_connection = True
        finally:
            add_traffic(sent)


if __name__ == "__main__":
    os.makedirs(STATE, exist_ok=True)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
