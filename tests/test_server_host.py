"""Host header guard: localhost only by default, plus bare IP addresses in LAN mode."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.server import Handler  # noqa: E402


def allowed(host, lan):
    h = Handler.__new__(Handler)
    h.headers, h.lan = {"Host": host}, lan
    return h._host_ok()


class HostGuardTests(unittest.TestCase):
    def test_local_mode(self):
        self.assertTrue(allowed("127.0.0.1:8765", False))
        self.assertTrue(allowed("localhost:8765", False))
        self.assertFalse(allowed("192.168.1.5:8765", False))

    def test_lan_mode_accepts_addresses_but_not_domains(self):
        self.assertTrue(allowed("192.168.1.5:8765", True))
        self.assertTrue(allowed("[fe80::1]:8765", True))
        self.assertFalse(allowed("evil.example:8765", True))
        self.assertFalse(allowed("", True))


if __name__ == "__main__":
    unittest.main()
