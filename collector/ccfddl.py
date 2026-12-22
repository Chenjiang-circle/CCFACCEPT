"""CCFDDL source: parse the ccfddl/ccf-deadlines repository archive.

The archive is read in memory; only YAML files under conference/ and accept_rates/
are considered, and nothing is extracted to disk.
"""
from __future__ import annotations

import io
import re
import tarfile
from typing import Dict, List, Tuple

import yaml

from .timeutil import parse_source_datetime

ARCHIVE_URL = "https://codeload.github.com/ccfddl/ccf-deadlines/tar.gz/refs/heads/main"
REPO_URL = "https://github.com/ccfddl/ccf-deadlines"
SITE_URL = "https://ccfddl.top/"

_MEMBER_RE = re.compile(r"^(conference|accept_rates)/([A-Za-z]+)/([A-Za-z0-9_.&+-]+)\.ya?ml$")
_MAX_FILE = 2 * 1024 * 1024

# source key -> our date kind
DATE_KEYS = (
    ("abstract_deadline", "abstract"),
    ("deadline", "full"),
    ("rebuttal_deadline", "rebuttal"),
    ("decision_deadline", "notification"),
)


def read_archive(data: bytes) -> Dict[str, str]:
    """Return {relative_path: text} for the relevant YAML files in a .tar.gz archive."""
    files: Dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            if not member.isfile() or member.size > _MAX_FILE:
                continue
            parts = member.name.split("/", 1)
            if len(parts) != 2:
                continue
            rel = parts[1]
            if rel != "conference/types.yml" and not _MEMBER_RE.match(rel):
                continue
            f = tar.extractfile(member)
            if f is None:
                continue
            files[rel] = f.read().decode("utf-8", errors="replace")
    return files


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def parse_types(files: Dict[str, str]) -> List[dict]:
    text = files.get("conference/types.yml")
    if not text:
        return []
    out = []
    for item in yaml.safe_load(text) or []:
        if isinstance(item, dict) and item.get("sub"):
            out.append({"sub": _s(item["sub"]), "name": _s(item.get("name")),
                        "name_en": _s(item.get("name_en"))})
    return out


def parse_conferences(files: Dict[str, str]) -> Tuple[List[dict], List[dict], List[str]]:
    """Return (conferences, opportunities, issues)."""
    conferences: List[dict] = []
    opportunities: List[dict] = []
    issues: List[str] = []
    for rel in sorted(files):
        m = _MEMBER_RE.match(rel)
        if not m or m.group(1) != "conference":
            continue
        sub_dir, stem = m.group(2), m.group(3)
        try:
            entries = yaml.safe_load(files[rel]) or []
        except yaml.YAMLError as e:
            issues.append("{}: YAML error {}".format(rel, e))
            continue
        if not isinstance(entries, list):
            issues.append("{}: unexpected top-level structure".format(rel))
            continue
        for idx, c in enumerate(entries):
            if not isinstance(c, dict) or not c.get("title"):
                issues.append("{}[{}]: missing title".format(rel, idx))
                continue
            key = "{}/{}".format(sub_dir, stem) if idx == 0 else "{}/{}~{}".format(sub_dir, stem, idx)
            rank = c.get("rank") or {}
            conferences.append({
                "key": key,
                "title": _s(c.get("title")),
                "full_name": _s(c.get("description")),
                "sub": _s(c.get("sub")) or sub_dir,
                "ccf_rank": _s(rank.get("ccf")) or None,
                "core_rank": _s(rank.get("core")) or None,
                "thcpl_rank": _s(rank.get("thcpl")) or None,
                "dblp": _s(c.get("dblp")) or None,
                "source_path": rel,
            })
            for e in c.get("confs") or []:
                if not isinstance(e, dict) or e.get("year") is None:
                    continue
                try:
                    year = int(e["year"])
                except (TypeError, ValueError):
                    issues.append("{}: bad year {!r}".format(rel, e.get("year")))
                    continue
                tz = _s(e.get("timezone")) or None
                for r_idx, t in enumerate(e.get("timeline") or []):
                    if not isinstance(t, dict):
                        continue
                    dates = {}
                    for src_key, kind in DATE_KEYS:
                        raw = t.get(src_key)
                        value, status = parse_source_datetime(raw, tz)
                        if status == "invalid":
                            issues.append("{} {} {}: cannot parse {!r} ({})".format(
                                rel, year, src_key, raw, tz))
                        dates[kind] = {
                            "raw": None if raw is None else _s(raw),
                            "value_utc": value,
                            "status": status,
                            # Notification dates are announced per day; times in the source
                            # are placeholders, so keep day precision for them.
                            "precision": "date" if kind == "notification" else "datetime",
                        }
                    opportunities.append({
                        "id": "{}/{}#{}".format(key, year, r_idx),
                        "conference_key": key,
                        "year": year,
                        "edition_id": _s(e.get("id")) or None,
                        "round_index": r_idx,
                        "round_label": _s(t.get("comment")) or None,
                        "link": _s(e.get("link")) or None,
                        "timezone": tz,
                        "date_text": _s(e.get("date")) or None,
                        "place": _s(e.get("place")) or None,
                        "dates": dates,
                    })
    return conferences, opportunities, issues


def parse_accept_rates(files: Dict[str, str], conf_keys) -> Tuple[List[dict], List[str]]:
    """Accept-rate files mirror conference file paths (accept_rates/AI/aaai.yml)."""
    rows: List[dict] = []
    issues: List[str] = []
    for rel in sorted(files):
        m = _MEMBER_RE.match(rel)
        if not m or m.group(1) != "accept_rates":
            continue
        key = "{}/{}".format(m.group(2), m.group(3))
        if key not in conf_keys:
            issues.append("{}: no matching conference file".format(rel))
            continue
        try:
            entries = yaml.safe_load(files[rel]) or []
        except yaml.YAMLError as e:
            issues.append("{}: YAML error {}".format(rel, e))
            continue
        for c in entries if isinstance(entries, list) else []:
            if not isinstance(c, dict):
                continue
            for r in c.get("accept_rates") or []:
                if not isinstance(r, dict) or r.get("year") is None:
                    continue
                rows.append({
                    "conference_key": key,
                    "source": "ccfddl",
                    "track": None,
                    "year": _int(r.get("year")),
                    "submitted": _int(r.get("submitted")),
                    "accepted": _int(r.get("accepted")),
                    "rate": _float(r.get("rate")),
                    "label": _s(r.get("str")) or None,
                    "url": _s(r.get("source")) or None,
                })
    return rows, issues


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
