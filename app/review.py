"""Review mechanism of each conference, from conference_review_policies.json.

The file is hand-checked reference data kept in the project root: every verdict carries
the sentence it rests on and its source page. It is re-read whenever it changes.

mode:  reciprocal  submitting authors must review (or nominate an author who will)
       may_ask     authors may be asked to review, but it is not a condition of submission
       invited     reviewed by an appointed program committee / invited reviewers
       unknown     no usable statement found
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Dict, Optional

FILE = Path(__file__).resolve().parent.parent / "conference_review_policies.json"
MODES = ("reciprocal", "may_ask", "invited", "unknown")
BLIND = ("double", "single", "open", "mixed", None)

_lock = threading.Lock()
_cache = {"stamp": None, "data": {}}


def load(path: Path = FILE) -> Dict[str, dict]:
    """{conference key: policy}; empty when the file is missing or unreadable."""
    try:
        stat = path.stat()
        stamp = (str(path), stat.st_mtime_ns, stat.st_size)
        with _lock:
            if _cache["stamp"] != stamp:
                data = json.loads(path.read_text(encoding="utf-8"))["conferences"]
                _cache.update(stamp=stamp, data=data if isinstance(data, dict) else {})
            return _cache["data"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def policy(key: str) -> Optional[dict]:
    return load().get(key)


def brief(key: str) -> dict:
    """The part the conference table needs."""
    p = load().get(key) or {}
    mode = p.get("mode")
    return {"mode": mode if mode in MODES else "unknown", "blind": p.get("blind")}
