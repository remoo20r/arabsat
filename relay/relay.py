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
            return self.small(200, {"ok": True, "month": t["month"], "gb": round(t["bytes"] / 1024 ** 3, 2), "cap_gb": CAP_GB})
        parts = path.split("/")
        if len(parts) != 7 or parts[1] != "px" or parts[3] not in ("live", "movie", "series"):
            return self.small(404, {"error": "not found"})
        if traffic()["bytes"] >= CAP_GB * 1024 ** 3:
            return self.small(429, {"error": "cap"})
        rel = "/".join(parts[2:])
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
        live = parts[3] == "live"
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
        try:
            while True:
                chunk = r.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
                sent += len(chunk)
                if sent >= 64 * 1024 * 1024:
                    add_traffic(sent)
                    sent = 0
        except Exception:
            self.close_connection = True
        finally:
            r.close()
            add_traffic(sent)


if __name__ == "__main__":
    os.makedirs(STATE, exist_ok=True)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
