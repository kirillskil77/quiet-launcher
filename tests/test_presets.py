import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ql import presets, theme  # noqa: E402


class PresetTests(unittest.TestCase):
    def test_every_preset_is_valid(self):
        from ql.ui import LAYOUTS
        for key, p in presets.PRESETS.items():
            self.assertIn(p["theme"], theme.THEMES, key)
            self.assertTrue(theme.valid_color(p["accent"]), key)
            self.assertIn(p["layout"], LAYOUTS, key)
            self.assertIn(p["shape"], theme.SHAPES, key)
            self.assertIn(p["background"], ("lava", "none"), key)
            self.assertIn(p["font"], ("default", "mono"), key)
            self.assertTrue(p["note"] and p["title"], key)

    def test_apply_and_current(self):
        s = {}
        presets.apply(s, "terminal")
        self.assertEqual(presets.current(s), "terminal")
        s["accent"] = "#123456"
        self.assertIsNone(presets.current(s))                    # правка отдельной части = «свой стиль»
        self.assertEqual(presets.current({}), "classic")          # настройки по умолчанию совпадают с классикой

    def test_needs_restart(self):
        a = {}
        presets.apply(a, "classic")
        b = dict(a, layout="right")
        self.assertFalse(presets.needs_restart(a, b))             # раскладка применяется сразу
        self.assertTrue(presets.needs_restart(a, dict(a, shape="square")))
        self.assertTrue(presets.needs_restart({}, dict(a, accent="#000001")))

    def test_palettes_are_readable(self):
        def lum(c):
            def ch(v):
                v /= 255.0
                return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
            r, g, b = theme._rgb(c)
            return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)

        def ratio(a, b):
            la, lb = sorted((lum(a), lum(b)), reverse=True)
            return (la + 0.05) / (lb + 0.05)
        for key, p in presets.PRESETS.items():
            theme.configure(p["theme"], p["accent"], p["shape"], p["font"])
            self.assertGreaterEqual(ratio(theme.FG, theme.PANEL), 7, key + ": текст на панели")
            self.assertGreaterEqual(ratio(theme.MUTED, theme.PANEL), 3.5, key + ": приглушённый текст")
            self.assertGreaterEqual(ratio(theme.ON_ACCENT, theme.ACCENT), 3, key + ": текст на кнопке акцента")
            self.assertGreaterEqual(ratio(theme.TITLE, theme.BG), 7, key + ": заголовок на фоне")
        theme.configure()


if __name__ == "__main__":
    unittest.main()
