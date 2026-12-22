"""Standalone collector entry point: python -m collector [--source ...] [--force]."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import store
from .update import SOURCES, UpdateBusy, run_update


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m collector",
                                description="Update the local conference library.")
    p.add_argument("--source", choices=SOURCES + ("all",), default="all")
    p.add_argument("--force", action="store_true", help="ignore HTTP cache and update interval")
    p.add_argument("--if-due", type=float, metavar="HOURS",
                   help="only update sources whose last success is older than HOURS")
    p.add_argument("--data-dir", type=Path, default=store.DEFAULT_DATA_DIR)
    p.add_argument("--import-ref", type=Path, metavar="JSON",
                   help="import crawled previous-edition dates from JSON and re-estimate, then exit")
    args = p.parse_args(argv)

    if args.import_ref:
        from . import estimate, reference
        conn = store.connect(args.data_dir)
        try:
            report = {"reference": reference.import_file(conn, args.import_ref, force=True),
                      "estimates": estimate.apply(conn)}
        finally:
            conn.close()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["reference"].get("status") == "imported" else 1

    sources = SOURCES if args.source == "all" else (args.source,)
    try:
        report = run_update(args.data_dir, sources, force=args.force, interval_hours=args.if_due)
    except UpdateBusy as e:
        print("update skipped: {}".format(e), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if all(r.get("status") != "error" for r in report.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
