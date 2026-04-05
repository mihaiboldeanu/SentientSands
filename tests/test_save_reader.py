import os
import tempfile
import unittest

from services.save_reader import build_world_index_from_save
from services.save_reader import ensure_registry_entries_for_index


class SaveReaderTests(unittest.TestCase):
    def test_build_world_index_and_registry_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            save_dir = os.path.join(temp_dir, "save_001")
            platoon_dir = os.path.join(save_dir, "platoon")
            registry_dir = os.path.join(temp_dir, "registry")
            os.makedirs(platoon_dir)

            with open(os.path.join(platoon_dir, "squad.platoon"), "wb") as handle:
                handle.write(b"Ruka Beep Dustbandit The")

            index = build_world_index_from_save(save_dir)
            self.assertIn("Ruka", index)
            self.assertIn("Beep", index)

            ensure_registry_entries_for_index(index, registry_dir)
            self.assertTrue(os.path.exists(os.path.join(registry_dir, "Ruka_init.txt")))

