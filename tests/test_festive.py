import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ql import festive, notify

D = dt.date
T = dt.datetime


class Festive(unittest.TestCase):
    def test_season(self):
        self.assertTrue(festive.in_season(D(2026, 12, 1)))
        self.assertTrue(festive.in_season(D(2027, 1, 14)))
        self.assertFalse(festive.in_season(D(2026, 11, 30)))
        self.assertFalse(festive.in_season(D(2027, 1, 15)))
        self.assertFalse(festive.in_season(D(2026, 7, 1)))

    def test_switch_off(self):
        self.assertTrue(festive.enabled({}, D(2026, 12, 20)))
        self.assertFalse(festive.enabled({"festive": False}, D(2026, 12, 20)))
        self.assertFalse(festive.enabled({}, D(2026, 5, 5)))

    def test_greeting_text(self):
        self.assertIn("2027", festive.greeting(D(2026, 12, 31))[0])
        self.assertIn("наступающим", festive.greeting(D(2026, 12, 31))[0])
        self.assertEqual(festive.greeting(D(2027, 1, 1))[0], "С Новым 2027 годом!")
        self.assertIsNone(festive.greeting(D(2026, 12, 30)))

    def test_dialog_once_a_day(self):
        s = {}
        self.assertTrue(festive.dialog_due(s, D(2026, 12, 31)))
        s["ny_greeted"] = "2026-12-31"
        self.assertFalse(festive.dialog_due(s, D(2026, 12, 31)))
        self.assertTrue(festive.dialog_due(s, D(2027, 1, 1)))
        self.assertFalse(festive.dialog_due({"festive": False}, D(2026, 12, 31)))
        self.assertFalse(festive.dialog_due({}, D(2026, 12, 25)))

    def test_midnight(self):
        s = {}
        self.assertTrue(festive.midnight_due(s, T(2026, 12, 31, 23, 59, 50), T(2027, 1, 1, 0, 0, 5)))
        self.assertFalse(festive.midnight_due(s, T(2026, 12, 31, 23, 59, 0), T(2026, 12, 31, 23, 59, 40)))
        self.assertFalse(festive.midnight_due(s, T(2027, 1, 1, 0, 1, 0), T(2027, 1, 1, 0, 1, 20)))      # уже после полуночи
        self.assertFalse(festive.midnight_due(s, T(2026, 12, 31, 22, 0, 0), T(2027, 1, 1, 8, 0, 0)))    # компьютер спал: не «в 00»
        self.assertFalse(festive.midnight_due(s, None, T(2027, 1, 1, 0, 0, 5)))
        s["ny_toast"] = "2027"
        self.assertFalse(festive.midnight_due(s, T(2026, 12, 31, 23, 59, 50), T(2027, 1, 1, 0, 0, 5)))
        self.assertFalse(festive.midnight_due({"festive": False}, T(2026, 12, 31, 23, 59, 50), T(2027, 1, 1, 0, 0, 5)))

    def test_windows_command_is_safe(self):
        cmd = notify.windows_command()
        self.assertEqual(cmd[0], "powershell")
        self.assertIn("-EncodedCommand", cmd)
        import base64
        script = base64.b64decode(cmd[-1]).decode("utf-16-le")
        self.assertIn("$env:QL_TITLE", script)              # текст идёт через окружение, а не в команде


if __name__ == "__main__":
    unittest.main()
