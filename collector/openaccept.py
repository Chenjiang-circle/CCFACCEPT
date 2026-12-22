"""OpenAccept source: per-conference acceptance statistics scraped from static HTML.

Only pages listed in the sitemap under /c/<category>/<slug>/ are fetched, one at a
time with spacing (robots.txt allows crawling). Data licence: CC BY-SA 4.0.
"""
from __future__ import annotations

import html
import re
from typing import Dict, Iterable, List, Optional, Tuple

BASE = "https://openaccept.org"
SITEMAP_URL = BASE + "/sitemap.xml"

_LOC_RE = re.compile(r"<loc>https://openaccept\.org/c/([a-z0-9-]+)/([a-z0-9-]+)/</loc>")
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_ABBR_RE = re.compile(r"<span>\s*\(([^)]*)\)\s*</span>")
_SECTION_RE = re.compile(
    r'<p class="eyebrow">([^<]*)</p>\s*<h2 id="((?:history|[a-z0-9-]+-track)-title)"', re.S)
_TBODY_RE = re.compile(r"<tbody>(.*?)</tbody>", re.S)
_TR_RE = re.compile(r"<tr>(.*?)</tr>", re.S)
_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_HREF_RE = re.compile(r'href="([^"]+)"')
_TAG_RE = re.compile(r"<[^>]+>")

# OpenAccept slug -> CCFDDL conference key, for names that differ between the sites.
ALIASES: Dict[str, str] = {
    "ieee-sandp": "SC/sp",
    "fse-esec": "SE/fse",
    "usenix-security": "SC/uss",
    "usenix-atc": "DS/atc",
    "acm-mm": "CG/mm",
    "codes-isss": "DS/codesisss",
    "eurographics": "CG/eg",
    "kdd": "DB/sigkdd",
    "siggraph": "CG/sig",
}

# OpenAccept rate-limits fast crawlers (HTTP 429 at 1 request/second).
REQUEST_INTERVAL = 2.5


def conference_pages(sitemap_xml: str) -> List[Tuple[str, str, str]]:
    """Return [(category, slug, url)] for English conference overview pages."""
    seen = set()
    out = []
    for cat, slug in _LOC_RE.findall(sitemap_xml):
        if (cat, slug) in seen:
            continue
        seen.add((cat, slug))
        out.append((cat, slug, "{}/c/{}/{}/".format(BASE, cat, slug)))
    return out


def _text(fragment: str) -> str:
    return html.unescape(_TAG_RE.sub("", fragment)).strip()


def _num(s: str) -> Optional[float]:
    s = s.replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse_page(page_html: str, page_url: str) -> dict:
    """Return {'full_name', 'abbr', 'tracks': [{'track', 'rows': [...]}]}."""
    full_name, abbr = "", ""
    m = _H1_RE.search(page_html)
    if m:
        h1 = m.group(1)
        am = _ABBR_RE.search(h1)
        if am:
            abbr = html.unescape(am.group(1)).strip()
            h1 = h1[:am.start()]
        full_name = _text(h1)

    tracks = []
    sections = list(_SECTION_RE.finditer(page_html))
    for i, s in enumerate(sections):
        end = sections[i + 1].start() if i + 1 < len(sections) else len(page_html)
        body = _TBODY_RE.search(page_html, s.end(), end)
        if not body:
            continue
        rows = []
        for tr in _TR_RE.findall(body.group(1)):
            cells = _TD_RE.findall(tr)
            if len(cells) < 4:
                continue
            year_txt = _text(cells[0])
            if not year_txt.isdigit():
                continue
            href = _HREF_RE.search(cells[0])
            pct = _num(_text(cells[3]))
            sub = _num(_text(cells[1]))
            acc = _num(_text(cells[2]))
            rows.append({
                "year": int(year_txt),
                "submitted": int(sub) if sub is not None else None,
                "accepted": int(acc) if acc is not None else None,
                "rate": pct / 100.0 if pct is not None else None,
                "label": _text(cells[3]) or None,
                "url": (BASE + href.group(1)) if href and href.group(1).startswith("/") else page_url,
            })
        tracks.append({"track": html.unescape(s.group(1)).strip() or None, "rows": rows})
    return {"full_name": full_name, "abbr": abbr, "tracks": tracks}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def match_conference(slug: str, abbr: str, conferences: Iterable[dict]) -> Tuple[Optional[str], str]:
    """Map an OpenAccept page to a CCFDDL conference key.

    Returns (key, how). key is None when there is no unique, explicit match: similar
    names alone are never enough to merge statistics.
    """
    confs = list(conferences)
    keys = {c["key"] for c in confs}
    if slug in ALIASES:
        k = ALIASES[slug]
        return (k, "alias") if k in keys else (None, "alias target missing: " + k)

    by_title = [c for c in confs if _norm(c["title"]) == _norm(abbr)] if abbr else []
    if len(by_title) == 1:
        return by_title[0]["key"], "title"
    if len(by_title) > 1:
        same_stem = [c for c in by_title if c["key"].split("/", 1)[1] == slug]
        if len(same_stem) == 1:
            return same_stem[0]["key"], "title+stem"
        return None, "ambiguous title: " + ", ".join(c["key"] for c in by_title)

    by_stem = [c for c in confs if c["key"].split("/", 1)[1] == slug]
    if len(by_stem) == 1:
        return by_stem[0]["key"], "stem"
    return None, "no match"


def rows_for(key: str, parsed: dict) -> List[dict]:
    out = []
    for t in parsed["tracks"]:
        for r in t["rows"]:
            row = dict(r)
            row.update({"conference_key": key, "source": "openaccept", "track": t["track"]})
            out.append(row)
    return out
