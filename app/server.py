"""server.py -- the local web page of the DFT dashboard. Only this PC can open it (127.0.0.1)."""
import json
import os
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

APP = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP)
sys.dont_write_bytecode = True
try:
    import core
except ImportError as exc:
    sys.exit("\n   Missing package: %s\n   Type this once:   python -m pip install numpy spglib\n" % exc.name)

arg = lambda name, default: sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
PORT = int(arg("--port", "8765"))
STORE = core.Store(arg("--base", core.BASE))
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/view3d.js": ("view3d.js", "text/javascript"),
         "/elements.js": ("elements.js", "text/javascript"), "/style.css": ("style.css", "text/css")}


class Page(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, body, kind="application/json", code=200, name=None):
        body = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body, allow_nan=False)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:")
        if name:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """Other web pages must not be able to talk to this server."""
        mine = ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in mine and (origin is None or origin in ["http://" + m for m in mine])

    def answer(self, work):
        try:
            if not self.allowed():
                return self.send({"error": "not allowed"}, code=403)
            work()
        except KeyError:
            self.send({"error": "not found, the data may have changed"}, code=404)
        except ValueError as exc:
            self.send({"error": str(exc)}, code=400)
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as exc:
            traceback.print_exc()
            self.send({"error": "%s: %s" % (type(exc).__name__, exc)}, code=500)

    def do_GET(self):
        self.answer(self.get)

    def do_POST(self):
        self.answer(self.post)

    def get(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path in FILES:
            with open(os.path.join(APP, FILES[u.path][0]), "rb") as fh:
                return self.send(fh.read(), FILES[u.path][1])
        if u.path == "/api/state":
            with STORE.lock:
                if q.get("v") == str(STORE.version):
                    return self.send({"same": True, "busy": STORE.busy, "error": STORE.error})
                return self.send(dict(STORE.state, busy=STORE.busy, error=STORE.error))
        if u.path == "/api/structure":
            return self.send(STORE.structure(q["id"]))
        if u.path == "/api/run":
            return self.send(STORE.run(q["id"]))
        if u.path == "/api/plots":
            return self.send(STORE.plots(q["key"]))
        if u.path == "/api/text":
            return self.send(STORE.text(q["id"]), "text/plain")
        if u.path == "/results.csv":
            return self.send(STORE.csv(), "text/csv", name="dft_results.csv")
        self.send({"error": "not found"}, code=404)

    def post(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100000 or "json" not in (self.headers.get("Content-Type") or ""):
            raise ValueError("bad request")
        p = json.loads(self.rfile.read(n).decode("utf-8"))
        if self.path == "/api/plan":
            return self.send({"ok": STORE.edit(p["cmd"], p["args"])})
        if self.path == "/api/note":
            STORE.note(p.get("text", ""), p.get("name", ""), p.get("delete"))
            return self.send({"ok": "saved"})
        if self.path == "/api/refresh":
            STORE.refresh(force=True)
            return self.send({"ok": "refreshed"})
        self.send({"error": "not found"}, code=404)


def watch():
    while True:
        try:
            STORE.refresh()
        except Exception as exc:
            traceback.print_exc()
            STORE.error = "%s: %s" % (type(exc).__name__, exc)
        time.sleep(6)


if __name__ == "__main__":
    url = "http://127.0.0.1:%d/" % PORT
    try:
        ThreadingHTTPServer.allow_reuse_address = os.name != "nt"
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Page)
    except OSError:
        print("   The dashboard is already open: " + url)
        webbrowser.open(url)
        sys.exit(0)
    threading.Thread(target=watch, daemon=True).start()
    print("\n   DFT dashboard:  %s\n   Drop zips into:  %s\n   Close this window to stop.\n" % (url, STORE.inbox_dir))
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
