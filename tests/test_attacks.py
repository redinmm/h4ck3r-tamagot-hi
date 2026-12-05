"""Тесты каталога атак и безопасного построения команд (без pytest)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402


class AttackTests(unittest.TestCase):
    def test_catalog_covers_all_categories(self):
        attacks = {a["id"]: a for a in server.attack_catalog()}
        self.assertEqual(len(attacks), 16)
        by_category = {}
        for attack in attacks.values():
            by_category.setdefault(attack["category"], []).append(attack["title"])
        self.assertEqual(len(by_category["wireless"]), 5)
        self.assertEqual(len(by_category["network"]), 4)
        self.assertEqual(len(by_category["usb"]), 3)
        self.assertEqual(len(by_category["remote"]), 4)

    def test_deauth_command(self):
        prepared = server._attack_prepare({
            "attack": "deauth_flood",
            "variant": "aireplay-ng",
            "params": {
                "bssid": "AA:BB:CC:DD:EE:FF",
                "client": "11:22:33:44:55:66",
            },
        })
        self.assertEqual(
            prepared["argv"],
            ["aireplay-ng", "--deauth", "100", "-a", "AA:BB:CC:DD:EE:FF",
             "-c", "11:22:33:44:55:66", "wlan0mon"],
        )
        self.assertIn("aireplay-ng", prepared["command"])

    def test_invalid_mac_rejected(self):
        with self.assertRaises(server.ApiError):
            server._attack_prepare({
                "attack": "deauth_flood",
                "params": {"bssid": "not-a-mac", "client": "11:22:33:44:55:66"},
            })

    def test_template_keeps_shell_variables(self):
        rendered = server._attack_template(
            'G=$(ls /sys/class/udc); echo "$G" > "$G/UDC"; echo {payload}',
            {"payload": "/tmp/payload.sh"},
        )
        self.assertIn('$G/UDC', rendered)
        self.assertIn('/tmp/payload.sh', rendered)
        self.assertNotIn('{payload}', rendered)

    def test_preview_reports_missing_tools(self):
        preview = server.attack_preview({
            "attack": "nmap_port_scan",
            "params": {"network": "192.168.1.0/24"},
        })
        self.assertIn("nmap", preview["command"])
        self.assertIsInstance(preview["missing"], list)


if __name__ == "__main__":
    unittest.main()
