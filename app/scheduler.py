"""In-process update scheduling: check on startup, re-check periodically while the app
runs, and allow manual triggers. No background task survives the app closing."""
from __future__ import annotations

import collections
import threading
from pathlib import Path
from typing import Callable, Optional

from collector.timeutil import now_iso
from collector.update import UpdateBusy, run_update

CHECK_EVERY_SECONDS = 30 * 60


class Scheduler:
    def __init__(self, data_dir: Path, interval_hours: Callable[[], float]):
        self.data_dir = Path(data_dir)
        self.interval_hours = interval_hours
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.running = False
        self.last_report: Optional[dict] = None
        self.last_finished: Optional[str] = None
        self.log = collections.deque(maxlen=200)

    def _log(self, msg: str) -> None:
        self.log.append("{} {}".format(now_iso(), msg))

    def start(self, check_on_start: bool = True) -> None:
        t = threading.Thread(target=self._loop, args=(check_on_start,), daemon=True)
        t.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self, check_on_start: bool) -> None:
        if check_on_start:
            self.trigger(manual=False, wait=True)
        while not self._stop.wait(CHECK_EVERY_SECONDS):
            self.trigger(manual=False, wait=True)

    def trigger(self, manual: bool, wait: bool = False) -> bool:
        """Start an update. Manual updates check every source now; automatic ones only
        update sources whose interval has elapsed. Returns False if one is running."""
        with self._lock:
            if self.running:
                return False
            self.running = True
        interval = None if manual else float(self.interval_hours())

        def work():
            try:
                self._log("update started ({})".format("manual" if manual else "scheduled"))
                self.last_report = run_update(self.data_dir, interval_hours=interval, log=self._log)
            except UpdateBusy as e:
                self._log("update skipped: {}".format(e))
                self.last_report = {"busy": str(e)}
            except Exception as e:  # never let the scheduler thread die
                self._log("update crashed: {}: {}".format(type(e).__name__, e))
                self.last_report = {"error": str(e)}
            finally:
                self.last_finished = now_iso()
                self.running = False

        if wait:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()
        return True

    def status(self) -> dict:
        return {"running": self.running, "last_report": self.last_report,
                "last_finished": self.last_finished, "log": list(self.log)[-30:]}

