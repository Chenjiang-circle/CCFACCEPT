"""Start the submission planner: python run.py [--port 8765] [--no-browser] [--no-update]."""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

if sys.version_info < (3, 8):
    sys.exit("Python 3.8 or newer is required.")

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    import yaml  # noqa: F401
except ImportError:
    sys.exit("Missing dependency PyYAML. Install it with:  python -m pip install -r requirements.txt")

from app.server import App, make_server  # noqa: E402
from collector.store import DEFAULT_DATA_DIR  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description="Conference submission planner (local).")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--lan", action="store_true", help="accept other devices on the local network (no login!)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    p.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    p.add_argument("--no-update", action="store_true", help="skip the update check on startup")
    args = p.parse_args()
    if args.lan:
        args.host = "0.0.0.0"

    app = App(args.data_dir)
    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = make_server(app, args.host, port)
            break
        except OSError:
            continue
    if server is None:
        print("No free port between {} and {}.".format(args.port, args.port + 19), file=sys.stderr)
        return 1

    url = "http://{}:{}/".format("127.0.0.1" if args.host in ("0.0.0.0", "") else args.host,
                                 server.server_address[1])
    print("Submission planner running at {}  (Ctrl+C to stop)".format(url), flush=True)
    if args.host == "0.0.0.0":
        print("Local network: http://<IP of this computer>:{}/  (no login: anyone on the network can edit)".format(
            server.server_address[1]), flush=True)
    app.scheduler.start(check_on_start=not args.no_update)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        app.scheduler.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
