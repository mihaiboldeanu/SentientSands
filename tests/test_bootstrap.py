import importlib
import importlib.util
import os
import sys
import unittest

HAS_FLASK = importlib.util.find_spec("flask") is not None


@unittest.skipUnless(HAS_FLASK, "Flask is not installed in this environment")
class BootstrapTests(unittest.TestCase):
    def test_module_imports_in_safe_mode(self):
        original = os.environ.get("SENTIENT_SANDS_TEST_MODE")
        os.environ["SENTIENT_SANDS_TEST_MODE"] = "1"
        sys.modules.pop("kenshi_llm_server", None)
        try:
            module = importlib.import_module("kenshi_llm_server")
            self.assertTrue(module.TEST_MODE)
            self.assertIsNotNone(module.app)
            self.assertIsNotNone(module.runtime)
            self.assertEqual(module.runtime.WORLD_INDEX, {})
        finally:
            sys.modules.pop("kenshi_llm_server", None)
            if original is None:
                os.environ.pop("SENTIENT_SANDS_TEST_MODE", None)
            else:
                os.environ["SENTIENT_SANDS_TEST_MODE"] = original
