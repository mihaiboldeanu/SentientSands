import os
import tempfile
import unittest

from services import settings_store


class SettingsStoreTests(unittest.TestCase):
    def test_round_trip_and_radii_flattening(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            ini_path = os.path.join(temp_dir, "SentientSands_Config.ini")
            old_path = settings_store.INI_PATH
            settings_store.INI_PATH = ini_path
            try:
                settings_store.save_settings(
                    {
                        "enable_ambient": False,
                        "radii": {"radiant": 150, "talk": 75, "yell": 250},
                        "favorites": ["Ruka", "Beep"],
                        "bubble_life": 7.5,
                    }
                )
                loaded = settings_store.load_settings()
                self.assertFalse(loaded["enable_ambient"])
                self.assertEqual(loaded["radiant_range"], 150)
                self.assertEqual(loaded["talk_radius"], 75)
                self.assertEqual(loaded["yell_radius"], 250)
                self.assertEqual(loaded["favorites"], ["Ruka", "Beep"])
                self.assertEqual(loaded["bubble_life"], 7.5)
            finally:
                settings_store.INI_PATH = old_path
