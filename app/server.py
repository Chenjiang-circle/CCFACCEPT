"""Local HTTP server: static front-end plus a small JSON API (standard library only).

Security for a localhost app:
- binds to 127.0.0.1 by default;
- rejects requests whose Host header is not localhost (DNS-rebinding guard); when bound
  to the LAN, bare IP addresses are accepted too, since rebinding needs a domain name;
- write endpoints require Content-Type: application/json, which a foreign web page
  cannot send cross-origin without a CORS preflight (never answered here).
"""
from __future__ import annotations

import ipaddress
import json
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from collector import estimate, reference, store
from collector.timeutil import from_iso, now_iso

from . import library, workspace
from .planning import NotFound, Planning
from .scheduler import Scheduler
from .settings import Settings

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

# Windows can map .js to text/plain through the registry; browsers then refuse the
# script because of X-Content-Type-Options: nosniff. Pin the types we serve.
_TYPES = {".html": "text/html", ".js": "application/javascript", ".css": "text/css",
          ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
          ".json": "application/json"}
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "[::1]")


class App:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.settings = Settings(self.data_dir)
        self.planning = Planning(self.data_dir)
        self.scheduler = Scheduler(self.data_dir, lambda: self.settings.get("update_interval_hours"))
        conn = store.connect(self.data_dir)  # create/upgrade the schema once
        try:
            # Libraries collected before estimates existed get them now instead of
            # waiting for the next scheduled refresh.
            done = conn.execute("SELECT value FROM meta WHERE key='estimated_at'").fetchone()
            if conn.execute("SELECT 1 FROM opportunity LIMIT 1").fetchone():
                # A new or edited crawl file in the project root is imported at startup.
                ref = reference.import_file(conn)
                if ref.get("status") == "imported" or not done:
                    estimate.apply(conn)
        finally:
            conn.close()
        self._local = threading.local()

    def library(self):
        """Per-thread read connection (sqlite connections are not shared across threads)."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = store.connect(self.data_dir, init=False)
            self._local.conn = conn
        return conn


class Handler(BaseHTTPRequestHandler):
    server_version = "SubmissionPlanner/0.1"
    app: App = None  # set by make_server
    lan = False

    # ------------------------------------------------------------ plumbing
    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host in ALLOWED_HOSTS:
            return True
        if not self.lan:
            return False
        try:
            ipaddress.ip_address(host.strip("[]"))
            return True
        except ValueError:
            return False

    def _send(self, status: int, body: bytes, ctype: str, extra=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _read_json(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise PermissionError("Content-Type must be application/json")
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1_000_000:
            raise ValueError("request too large")
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    # ------------------------------------------------------------ dispatch
    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def _dispatch(self, method: str) -> None:
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        url = urlparse(self.path)
        try:
            if url.path.startswith("/api/"):
                return self._api(method, url.path[5:], parse_qs(url.query))
            if method != "GET":
                return self._error(HTTPStatus.METHOD_NOT_ALLOWED, "method not allowed")
            return self._static(url.path)
        except PermissionError as e:
            return self._error(HTTPStatus.FORBIDDEN, str(e))
        except NotFound as e:
            return self._error(HTTPStatus.NOT_FOUND, str(e))
        except ValueError as e:
            return self._error(HTTPStatus.BAD_REQUEST, str(e))
        except Exception as e:  # report instead of dropping the connection
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "{}: {}".format(type(e).__name__, e))

    def _api(self, method: str, path: str, query) -> None:
        app = self.app
        if method == "GET" and path == "status":
            conn = app.library()
            return self._json({
                "now": now_iso(),
                "settings": app.settings.all(),
                "sources": library.source_states(conn),
                "update": app.scheduler.status(),
                "fields": library.fields(conn),
            })
        if method == "GET" and path == "opportunities":
            return self._json({"now": now_iso(), "items": library.list_opportunities(app.library())})
        if method == "GET" and path == "opportunity":
            opp_id = (query.get("id") or [""])[0]
            detail = library.opportunity_detail(app.library(), opp_id)
            if detail is None:
                return self._error(HTTPStatus.NOT_FOUND, "opportunity not found")
            return self._json(detail)
        if method == "POST" and path == "update":
            self._read_json()
            started = app.scheduler.trigger(manual=True)
            return self._json({"started": started, "update": app.scheduler.status()})
        if method == "PUT" and path == "settings":
            return self._json({"settings": app.settings.update(self._read_json())})
        if method == "GET" and path == "workspace":
            paper = (query.get("paper") or [None])[0]
            return self._json(workspace.build(app, int(paper) if paper else None))
        if method == "GET" and path == "insert-options":
            paper = int((query.get("paper") or ["0"])[0])
            opp = (query.get("opp") or [""])[0]
            return self._json(workspace.insert_options(app, paper, opp))
        if method == "GET" and path == "fit":
            return self._json(workspace.library_fit(app, int((query.get("paper") or ["0"])[0])))
        if method == "GET" and path == "changes":
            return self._json(store.recent_changes(app.library()))
        if method == "GET" and path == "date/impact":
            opp = (query.get("opp") or [""])[0]
            return self._json({"references": app.planning.references(opp)})
        if method == "POST" and path == "date/manual":
            body = self._read_json()
            _set_manual_date(app, body)
            return self._json({"ok": True, "references": app.planning.references(str(body["opportunity_id"]))})
        if method == "POST" and path == "paper/create":
            body = self._read_json()
            pid = app.planning.create_paper(body.get("name") or "新论文",
                                            body.get("ddl") or app.settings.get("default_ddl"))
            app.planning.set_current(pid)
            return self._json(workspace.build(app, pid))
        if method == "POST" and path == "paper/delete":
            body = self._read_json()
            pid = app.planning.delete_paper(_int(body, "paper_id"), app.settings.get("default_ddl"))
            return self._json(workspace.build(app, pid))
        if method == "POST" and path == "paper/switch":
            body = self._read_json()
            app.planning.set_current(_int(body, "paper_id"))
            return self._json(workspace.build(app, _int(body, "paper_id")))
        if method == "POST" and path in PLANNING_ACTIONS:
            body = self._read_json()
            new_ids = []
            if path == "candidates":
                new_ids = _ids(body, "add")
            elif path == "plan/items" and body.get("op") in ("insert", "replace"):
                new_ids = [str(body.get("opportunity_id") or "")]
            if new_ids:
                known = library.load_infos(app.library(), new_ids)
                unknown = [i for i in new_ids if i not in known]
                if unknown:
                    raise ValueError("unknown opportunity: " + unknown[0])
            paper_id = PLANNING_ACTIONS[path](app.planning, body)
            return self._json(workspace.build(app, paper_id))
        return self._error(HTTPStatus.NOT_FOUND, "unknown endpoint")

    def _static(self, path: str) -> None:
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        try:
            target.relative_to(WEB_DIR)
        except ValueError:
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        if not target.is_file():
            return self._error(HTTPStatus.NOT_FOUND, "not found")
        ctype = _TYPES.get(target.suffix.lower()) or mimetypes.guess_type(str(target))[0] \
            or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)


MANUAL_KINDS = ("abstract", "full", "rebuttal", "notification")


def _set_manual_date(app: App, body: dict) -> None:
    """Validate and store a manual date (value None clears it = restore collected value)."""
    opp = str(body.get("opportunity_id") or "")
    kind = body.get("kind")
    value = body.get("value")
    precision = body.get("precision") or "datetime"
    if kind not in MANUAL_KINDS:
        raise ValueError("invalid kind")
    if precision not in ("datetime", "date"):
        raise ValueError("invalid precision")
    conn = app.library()
    infos = library.load_infos(conn, [opp])
    if opp not in infos:
        raise ValueError("unknown opportunity")
    if value is not None:
        if not (isinstance(value, str) and len(value) == 20 and value.endswith("Z")):
            raise ValueError("invalid date value")
        from_iso(value)  # raises ValueError if malformed
    # Check abstract <= full <= notification with the new value in place.
    current = {k: infos[opp]["dates"][k]["v"] for k in ("abstract", "full", "notification")}
    if kind in current:
        if value is None:
            row = conn.execute("SELECT * FROM date_field WHERE opportunity_id=? AND kind=?", (opp, kind)).fetchone()
            if row is not None:
                tmp = dict(row)
                tmp["manual_utc"] = None
                current[kind] = library.effective(tmp)["v"]
        else:
            current[kind] = value
        order = [("abstract", "摘要截止"), ("full", "全文截止"), ("notification", "结果通知")]
        known = [(k, label, current[k]) for k, label in order if current[k]]
        for (k1, l1, v1), (k2, l2, v2) in zip(known, known[1:]):
            if v1 > v2:
                raise ValueError("{}不能晚于{}".format(l1, l2))
    store.set_manual(conn, opp, kind, value, precision if value else None)


def _int(body: dict, key: str) -> int:
    try:
        return int(body[key])
    except (KeyError, TypeError, ValueError):
        raise ValueError("missing or invalid " + key)


def _ids(body: dict, key: str) -> list:
    v = body.get(key) or []
    if not isinstance(v, list) or len(v) > 5000 or not all(isinstance(x, str) for x in v):
        raise ValueError("invalid " + key)
    return v


def _paper_update(pl: Planning, b: dict) -> int:
    pl.update_paper(_int(b, "paper_id"), {k: b[k] for k in
                                          ("name", "ddl", "smart_filter", "view", "current_plan_id") if k in b})
    return _int(b, "paper_id")


def _candidates(pl: Planning, b: dict) -> int:
    pl.set_candidates(_int(b, "paper_id"), _ids(b, "add"), _ids(b, "remove"))
    return _int(b, "paper_id")


def _visibility(pl: Planning, b: dict) -> int:
    pl.set_visibility(_int(b, "paper_id"), str(b.get("opportunity_id") or ""), b.get("mode"))
    return _int(b, "paper_id")


def _visibility_clear(pl: Planning, b: dict) -> int:
    pl.clear_visibility(_int(b, "paper_id"))
    return _int(b, "paper_id")


def _plan_create(pl: Planning, b: dict) -> int:
    pl.create_plan(_int(b, "paper_id"), b.get("name"), b.get("copy_from"))
    return _int(b, "paper_id")


def _plan_update(pl: Planning, b: dict) -> int:
    plan_id = _int(b, "plan_id")
    pl.update_plan(plan_id, {k: b[k] for k in ("name", "mode") if k in b})
    return pl.plan_paper(plan_id)


def _plan_delete(pl: Planning, b: dict) -> int:
    plan_id = _int(b, "plan_id")
    paper_id = pl.plan_paper(plan_id)
    pl.delete_plan(plan_id)
    return paper_id


def _plan_items(pl: Planning, b: dict) -> int:
    plan_id = _int(b, "plan_id")
    op = str(b.get("op"))
    pl.edit_items(plan_id, op, b.get("opportunity_id"), b.get("position"), b.get("target"))
    paper_id = pl.plan_paper(plan_id)
    if op in ("insert", "replace"):
        # Plan members are also candidates, so removing one later returns it to the
        # candidate area instead of making it disappear from the timeline.
        pl.set_candidates(paper_id, [str(b.get("opportunity_id"))], [])
    return paper_id


def _plan_undo(pl: Planning, b: dict) -> int:
    plan_id = _int(b, "plan_id")
    pl.undo(plan_id)
    return pl.plan_paper(plan_id)


PLANNING_ACTIONS = {
    "paper/update": _paper_update,
    "candidates": _candidates,
    "visibility": _visibility,
    "visibility/clear": _visibility_clear,
    "plan/create": _plan_create,
    "plan/update": _plan_update,
    "plan/delete": _plan_delete,
    "plan/items": _plan_items,
    "plan/undo": _plan_undo,
}


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app, "lan": host not in ("127.0.0.1", "localhost", "::1")})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server
