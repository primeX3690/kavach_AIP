import os, shutil, subprocess, unittest


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestFrontendSmoke(unittest.TestCase):
    def test_app_js_executes_against_fake_dom(self):
        here = os.path.dirname(__file__)
        r = subprocess.run(["node", os.path.join(here, "frontend_smoke.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("FRONTEND SMOKE OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
