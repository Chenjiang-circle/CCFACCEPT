"""Polite HTTP fetching: timeout, limited retries, per-host spacing and an ETag cache."""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

USER_AGENT = "cjc-ccf-paper-planner/0.1 (personal local submission planner)"


class FetchError(Exception):
    pass


def _retry_after(header: Optional[str], default: float) -> float:
    """Seconds to wait after HTTP 429, capped so an update never hangs for long."""
    try:
        return min(max(float(header), 1.0), 60.0) if header else default
    except ValueError:
        return default


class FetchResult:
    def __init__(self, url: str, body: bytes, status: int, from_cache: bool, not_modified: bool):
        self.url = url
        self.body = body
        self.status = status
        self.from_cache = from_cache
        self.not_modified = not_modified

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class Fetcher:
    def __init__(self, cache_dir: Path, timeout: float = 30.0, retries: int = 3,
                 min_interval: float = 1.0):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.retries = retries
        self.min_interval = min_interval
        self._last_hit: Dict[str, float] = {}
        self._lock = threading.Lock()

    def _paths(self, url: str):
        h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return self.cache_dir / (h + ".body"), self.cache_dir / (h + ".json")

    def _wait_turn(self, host: str) -> None:
        with self._lock:
            last = self._last_hit.get(host, 0.0)
            delay = self.min_interval - (time.monotonic() - last)
            if delay > 0:
                time.sleep(delay)
            self._last_hit[host] = time.monotonic()

    def cached(self, url: str) -> Optional[FetchResult]:
        body_p, _ = self._paths(url)
        if body_p.exists():
            return FetchResult(url, body_p.read_bytes(), 200, True, False)
        return None

    def get(self, url: str, use_etag: bool = True) -> FetchResult:
        body_p, meta_p = self._paths(url)
        meta = {}
        if meta_p.exists():
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
            except ValueError:
                meta = {}
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        if use_etag and body_p.exists():
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]

        host = urlparse(url).netloc
        last_err = None
        for attempt in range(self.retries):
            self._wait_turn(host)
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read()
                    tmp = body_p.with_suffix(".tmp")
                    tmp.write_bytes(body)
                    tmp.replace(body_p)
                    meta_p.write_text(json.dumps({
                        "url": url,
                        "etag": resp.headers.get("ETag"),
                        "last_modified": resp.headers.get("Last-Modified"),
                        "fetched_at": time.time(),
                    }), encoding="utf-8")
                    return FetchResult(url, body, resp.status, False, False)
            except urllib.error.HTTPError as e:
                if e.code == 304 and body_p.exists():
                    return FetchResult(url, body_p.read_bytes(), 304, True, True)
                last_err = "HTTP {} for {}".format(e.code, url)
                if e.code == 429:
                    time.sleep(_retry_after(e.headers.get("Retry-After"), 15 * (attempt + 1)))
                    continue
                if 400 <= e.code < 500:
                    break
            except (urllib.error.URLError, OSError) as e:
                last_err = "{}: {}".format(type(e).__name__, e)
            time.sleep(min(2 ** attempt, 8))
        raise FetchError(last_err or "fetch failed: " + url)
