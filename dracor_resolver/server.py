"""HTTP server and index refresh.

Configuration by environment variables (see README.md):

  PORT              port to listen on (8080)
  INDEX_REPO        git URL of dracor-version-index; cloned to DATA_DIR and pulled every
                    REFRESH_SECONDS. Empty: use INDEX_DIR as it is, no refresh.
  INDEX_BRANCH      branch of INDEX_REPO (main)
  DATA_DIR          where INDEX_REPO is cloned (./data)
  INDEX_DIR         the index folder; default DATA_DIR/index
  REFRESH_SECONDS   how often to check INDEX_REPO for a new index (3600)
  DRACOR_SITE       site for page redirects (https://dracor.org)
  DRACOR_API        API for loaded plays and corpora (DRACOR_SITE/api/v1)
  API_CACHE_SECONDS how long answers of the DraCor API are cached (300)
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from . import __version__
from .dracor import DracorApi
from .index import Index, load_index
from .resolve import Config, Resolver, Response, path_ref

log = logging.getLogger("dracor_resolver")

GIT = ["git", "-c", "credential.helper=", "-c", "core.askPass=", "-c", "safe.directory=*"]
GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


class IndexHolder:
    """Holds the current Index and replaces it as a whole when a new one has loaded."""

    def __init__(self, index_dir: Path, repo: str | None, branch: str, data_dir: Path):
        self.index_dir = index_dir
        self.repo = repo
        self.branch = branch
        self.data_dir = data_dir
        self.current: Index | None = None
        self.last_check: float | None = None
        self.last_error: str | None = None

    def __call__(self) -> Index | None:
        return self.current

    def _git(self, *args: str) -> str:
        r = subprocess.run(GIT + list(args), cwd=self.data_dir, env=GIT_ENV, capture_output=True,
                           text=True, timeout=600, check=True)
        return r.stdout.strip()

    def sync(self) -> str | None:
        """Clone or update INDEX_REPO (shallow). Returns its commit."""
        if not (self.data_dir / ".git").exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            log.info("cloning %s (%s) into %s", self.repo, self.branch, self.data_dir)
            self._git("clone", "--depth", "1", "--branch", self.branch, self.repo, ".")
        else:
            self._git("fetch", "--depth", "1", "origin", self.branch)
            if self._git("rev-parse", "HEAD") != self._git("rev-parse", "FETCH_HEAD"):
                self._git("reset", "--hard", "FETCH_HEAD")
        return self._git("rev-parse", "HEAD")

    def refresh(self) -> bool:
        """Update the data and reload if it changed. Returns True if a new index was loaded."""
        self.last_check = time.time()
        revision = None
        try:
            if self.repo:
                revision = self.sync()
                if self.current and self.current.revision == revision:
                    return False
            new = load_index(self.index_dir, revision)
            if not new.corpora:
                raise RuntimeError(f"no corpora found in {self.index_dir}")
            self.current = new
            self.last_error = None
            log.info("version index ready: %d corpora, revision %s", len(new.corpora),
                     (revision or "local")[:7])
            return True
        except Exception as e:
            self.last_error = str(e)
            log.exception("version index: refresh failed; keeping the previous index")
            return False

    def run_periodically(self, seconds: float):
        def loop():
            while True:
                time.sleep(seconds)
                self.refresh()
        threading.Thread(target=loop, name="index-refresh", daemon=True).start()

    def status(self) -> dict:
        ix = self.current
        return {
            "service": "dracor-resolver", "version": __version__,
            "index": None if ix is None else {
                "revision": ix.revision, "loadedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ix.loaded_at)),
                "corpora": {n: {"commits": len(c.commits), "head": c.head.sha if c.head else None,
                                "headDate": c.head.date if c.head else None}
                            for n, c in sorted(ix.corpora.items())},
            },
            "source": self.repo or str(self.index_dir),
            "lastCheck": None if self.last_check is None else
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.last_check)),
            "lastError": self.last_error,
        }


def make_handler(resolver: Resolver, holder: IndexHolder):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"dracor-resolver/{__version__}"
        protocol_version = "HTTP/1.1"

        def route(self) -> Response:
            parts = urlsplit(self.path)
            path = parts.path
            for prefix in ("/api/v1/id", "/id"):
                if path == prefix or path == prefix + "/":
                    ref = next((v for k, v in parse_qsl(parts.query, keep_blank_values=True) if k == "id"), "")
                    return resolver.resolve(ref, self.headers.get("Accept"), self.headers.get("Accept-Profile"))
                if path.startswith(prefix + "/"):
                    ref = path_ref(unquote(path[len(prefix) + 1:]), parts.query)
                    return resolver.resolve(ref, self.headers.get("Accept"), self.headers.get("Accept-Profile"))
            if path == "/health":
                ok = holder.current is not None
                return Response(200 if ok else 503, {"Content-Type": "text/plain"},
                                b"ok\n" if ok else b"index not loaded\n")
            if path in ("/", "/status"):
                return Response(200, {"Content-Type": "application/json; charset=utf-8"},
                                json.dumps(holder.status(), indent=2).encode())
            return Response(404)

        def respond(self, with_body: bool):
            try:
                res = self.route()
            except Exception:
                log.exception("error resolving %s", self.path)
                res = Response(500, {"Content-Type": "application/json"},
                               b'{"status": 500, "error": "internal", "message": "Internal error."}')
            self.send_response(res.status)
            for k, v in res.headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(res.body)))
            self.end_headers()
            if with_body and res.body:
                self.wfile.write(res.body)

        def do_GET(self):
            self.respond(True)

        def do_HEAD(self):
            self.respond(False)

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

    return Handler


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(message)s")
    data_dir = Path(os.environ.get("DATA_DIR", "data")).resolve()
    repo = os.environ.get("INDEX_REPO", "").strip() or None
    index_dir = Path(os.environ.get("INDEX_DIR") or data_dir / "index").resolve()
    holder = IndexHolder(index_dir, repo, os.environ.get("INDEX_BRANCH", "main"), data_dir)
    site = os.environ.get("DRACOR_SITE", "https://dracor.org").rstrip("/")
    api_base = os.environ.get("DRACOR_API", f"{site}/api/v1").rstrip("/")
    api = DracorApi(api_base, ttl=float(os.environ.get("API_CACHE_SECONDS", "300")))
    resolver = Resolver(holder, api, Config(site=site, api=api_base))

    holder.refresh()
    if repo:
        holder.run_periodically(float(os.environ.get("REFRESH_SECONDS", "3600")))
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(resolver, holder))
    log.info("listening on port %d; pages %s, API %s", port, site, api_base)
    server.serve_forever()


if __name__ == "__main__":
    main()
