"""What DraCor currently has loaded, from the DraCor API (cached)."""
from __future__ import annotations

import gzip
import json
import logging
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)


class DracorApi:
    """Reads `{api}/corpora/{name}` (corpus commit and, per play, ID, name and commit).

    Responses are cached for `ttl` seconds, a missing corpus (404) as well. If the API can't be
    reached, the last good answer is used; without one, the corpus counts as not loaded."""

    def __init__(self, api_base: str, ttl: float = 300, timeout: float = 10):
        self.api_base = api_base.rstrip("/")
        self.ttl = ttl
        self.timeout = timeout
        self._cache: dict[str, tuple[float, dict | None]] = {}
        self._lock = threading.Lock()

    def _get(self, url: str) -> dict | None:
        req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "Accept-Encoding": "gzip",
                                                   "User-Agent": "dracor-resolver"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = r.read()
        # dracor.org sends gzip whether asked or not; detect it by the magic number
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return json.loads(data)

    def corpus(self, name: str) -> dict | None:
        """{"name", "commit", "plays": {id: {"name", "commit"}}} or None if not loaded."""
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(name)
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        try:
            data = self._get(f"{self.api_base}/corpora/{name}")
            value = {"name": data["name"], "commit": data.get("commit"),
                     "plays": {p["id"]: {"name": p["name"], "commit": p.get("commit")}
                               for p in data.get("plays", ()) if p.get("id")}}
        except urllib.error.HTTPError as e:
            if e.code != 404:
                log.warning("DraCor API: %s for corpus %s", e.code, name)
                return hit[1] if hit else None
            value = None
        except Exception as e:  # network, JSON
            log.warning("DraCor API: corpus %s not readable: %s", name, e)
            return hit[1] if hit else None
        with self._lock:
            self._cache[name] = (now, value)
        return value
