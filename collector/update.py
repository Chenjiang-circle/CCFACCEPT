"""Update orchestration shared by the CLI and the local app.

A lock file prevents the CLI and the app from updating at the same time. A failure
in one source never blocks the other, and the last good data is always kept.
"""
from __future__ import annotations

import os
import time
import traceback
from datetime import timedelta
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional

from . import ccfddl, estimate, openaccept, reference, store
from .http import FetchError, Fetcher
from .timeutil import from_iso, now_iso

SOURCES = ("ccfddl", "openaccept")
LOCK_NAME = "update.lock"
STALE_LOCK_SECONDS = 3600

Log = Callable[[str], None]


class UpdateBusy(Exception):
    pass


class _Lock:
    def __init__(self, path: Path):
        self.path = path
        self.fd = None

    def __enter__(self):
        if self.path.exists() and time.time() - self.path.stat().st_mtime > STALE_LOCK_SECONDS:
            try:
                self.path.unlink()
            except OSError:
                pass
        try:
            self.fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise UpdateBusy("another update is running")
        os.write(self.fd, str(os.getpid()).encode())
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
        try:
            self.path.unlink()
        except OSError:
            pass


def is_due(conn, source: str, interval_hours: float) -> bool:
    row = store.get_state(conn, source)
    if row is None or not row["last_success"]:
        return True
    last = from_iso(row["last_success"])
    now = from_iso(now_iso())
    return now - last >= timedelta(hours=interval_hours)


def run_update(data_dir: Path = store.DEFAULT_DATA_DIR, sources: Iterable[str] = SOURCES,
               force: bool = False, interval_hours: Optional[float] = None,
               log: Log = print) -> Dict[str, dict]:
    """Update the given sources. With interval_hours, skip sources that are not due."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    fetcher = Fetcher(data_dir / "cache")
    report: Dict[str, dict] = {}
    with _Lock(data_dir / LOCK_NAME):
        conn = store.connect(data_dir)
        try:
            for source in sources:
                if interval_hours is not None and not force and not is_due(conn, source, interval_hours):
                    report[source] = {"status": "skipped", "reason": "not due"}
                    continue
                store.mark_attempt(conn, source)
                try:
                    if source == "ccfddl":
                        report[source] = _update_ccfddl(conn, fetcher, force, log)
                    elif source == "openaccept":
                        report[source] = _update_openaccept(conn, fetcher, force, log)
                    else:
                        report[source] = {"status": "error", "error": "unknown source"}
                except Exception as e:  # keep last good data, record the error
                    msg = "{}: {}".format(type(e).__name__, e)
                    log("[{}] failed: {}".format(source, msg))
                    if not isinstance(e, FetchError):
                        log(traceback.format_exc())
                    store.mark_failure(conn, source, msg)
                    report[source] = {"status": "error", "error": msg}
        finally:
            conn.close()
    return report


def _update_ccfddl(conn, fetcher: Fetcher, force: bool, log: Log) -> dict:
    log("[ccfddl] downloading repository archive")
    res = fetcher.get(ccfddl.ARCHIVE_URL, use_etag=not force)
    state = store.get_state(conn, "ccfddl")
    if res.not_modified and state is not None and state["version"] and not force:
        store.mark_unchanged(conn, "ccfddl", "archive not modified")
        log("[ccfddl] not modified")
        ref = reference.import_file(conn)  # picks up an edited crawl file
        est = estimate.apply(conn)  # "now" moved on, so predictions may change
        return {"status": "unchanged", "reference": ref, "estimates": est}
    files = ccfddl.read_archive(res.body)
    types = ccfddl.parse_types(files)
    conferences, opportunities, issues = ccfddl.parse_conferences(files)
    if not conferences:
        raise ValueError("archive contained no conferences; keeping previous data")
    rates, rate_issues = ccfddl.parse_accept_rates(files, {c["key"] for c in conferences})
    version = "{} bytes @ {}".format(len(res.body), now_iso())
    summary = store.write_ccfddl(conn, types, conferences, opportunities, rates,
                                 issues + rate_issues, version)
    log("[ccfddl] {conferences} conferences, {opportunities} opportunities, "
        "{rates} rate rows, {changes} date changes, {issues} issues".format(**summary))
    # Rounds may have changed, so re-pair the crawled reference dates before estimating.
    summary["reference"] = reference.import_file(conn, force=True)
    summary["estimates"] = estimate.apply(conn)
    log("[ccfddl] estimates: {estimate_changes} changed, {predicted} predicted rounds, "
        "{replaced} predicted rounds replaced by listed editions".format(**summary["estimates"]))
    summary["status"] = "ok"
    return summary


def _update_openaccept(conn, fetcher: Fetcher, force: bool, log: Log) -> dict:
    if not store.conference_index(conn):
        raise ValueError("conference library is empty; update ccfddl first")
    fetcher.min_interval = max(fetcher.min_interval, openaccept.REQUEST_INTERVAL)
    log("[openaccept] reading sitemap")
    sitemap = fetcher.get(openaccept.SITEMAP_URL, use_etag=not force).text()
    pages = openaccept.conference_pages(sitemap)
    if not pages:
        raise ValueError("no conference pages found in sitemap")
    conferences = store.conference_index(conn)
    matched, failed = 0, []
    for i, (cat, slug, url) in enumerate(pages, 1):
        try:
            page = fetcher.get(url, use_etag=not force)
            parsed = openaccept.parse_page(page.text(), url)
        except FetchError as e:
            failed.append("{}: {}".format(slug, e))
            continue
        key, how = openaccept.match_conference(slug, parsed["abbr"], conferences)
        rows = openaccept.rows_for(key, parsed) if key else []
        store.write_openaccept_page(conn, "{}/{}".format(cat, slug), key, how, rows)
        if key:
            matched += 1
        if i % 20 == 0:
            log("[openaccept] {}/{} pages".format(i, len(pages)))
    store.finish_openaccept(conn, len(pages), matched, failed)
    log("[openaccept] {} pages, {} matched, {} failed".format(len(pages), matched, len(failed)))
    return {"status": "ok" if len(failed) < len(pages) else "error",
            "pages": len(pages), "matched": matched, "failed": len(failed)}
