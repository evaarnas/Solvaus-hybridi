import importlib.util
import unittest
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "configure_android", Path(__file__).with_name("configure-android.py")
)
assert spec and spec.loader
configure_android = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configure_android)


class GullicubeConfigurationTests(unittest.TestCase):
    def test_adds_packaging_and_is_idempotent(self):
        source = 'plugins { id("com.android.application") }\nandroid {\n}\n'
        configured = configure_android.configure_gullicube(source)
        self.assertIn("useLegacyPackaging = true", configured)
        self.assertIn(configure_android.GULLICUBE_BUNDLE_CHECK, configured)
        self.assertEqual(configure_android.configure_gullicube(configured), configured)

    def test_overrides_existing_false_setting(self):
        source = "android {\n    packaging { jniLibs { useLegacyPackaging = false } }\n}\n"
        configured = configure_android.configure_gullicube(source)
        self.assertNotIn("useLegacyPackaging = false", configured)
        self.assertEqual(configured.count("useLegacyPackaging = true"), 1)

    def test_rejects_unrecognized_setting(self):
        with self.assertRaises(SystemExit):
            configure_android.configure_gullicube("android {\n useLegacyPackaging = someValue\n}\n")


if __name__ == "__main__":
    unittest.main()
