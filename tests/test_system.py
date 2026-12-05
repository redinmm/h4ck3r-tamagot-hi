"""Тесты парсеров System dashboard (стандартная библиотека, без pytest)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402


class SystemParserTests(unittest.TestCase):
    def test_parse_cpu_stat(self):
        stat = (
            "cpu  100 0 50 850 10 0 0 0 0 0\n"
            "cpu0 50 0 25 425 5 0 0 0 0 0\n"
            "intr 12345\n"
        )
        self.assertEqual(server._parse_cpu_stat(stat), {
            "idle": 860,
            "total": 1010,
        })
        self.assertEqual(server._parse_cpu_stat("intr 123\n"), {
            "idle": 0,
            "total": 0,
        })

    def test_parse_meminfo(self):
        meminfo = (
            "MemTotal:       1024000 kB\n"
            "MemFree:         100000 kB\n"
            "MemAvailable:    400000 kB\n"
            "SwapTotal:       204800 kB\n"
            "SwapFree:        204800 kB\n"
        )
        parsed = server._parse_meminfo(meminfo)
        self.assertEqual(parsed["MemTotal"], 1024000)
        self.assertEqual(parsed["MemAvailable"], 400000)
        self.assertEqual(parsed["SwapFree"], 204800)

    def test_percent_and_units(self):
        self.assertEqual(server._percent(1, 4), 25.0)
        self.assertIsNone(server._percent(5, 0))
        self.assertEqual(server._mb(1024), 1.0)
        self.assertEqual(server._gb_from_bytes(1024 ** 3), 1.0)


if __name__ == "__main__":
    unittest.main()
