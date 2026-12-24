import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import wereadlab as app


class UpstreamPinTests(unittest.TestCase):
    """Use a local Git repository in place of the public upstream."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.remote = root / "remote"
        self.local = root / "home" / "upstream" / "weread.koplugin"
        self.remote.mkdir()
        self.git("init", "-q")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        self.script = self.remote / app.UPSTREAM_SCRIPT
        self.script.parent.mkdir()
        self.script.write_text("version = 1\n", encoding="utf-8")
        self.pinned = self.commit("pinned")
        for name, value in (("UPSTREAM", self.local), ("UPSTREAM_SHA", self.pinned),
                            ("UPSTREAM_REPO", self.remote.as_uri())):
            patch = mock.patch.object(app, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.remote), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def remove_script(self):
        self.script.unlink()
        (self.remote / "README.md").write_text("notice\n", encoding="utf-8")
        return self.commit("remove code")

    def test_fresh_install_uses_pin_after_upstream_removes_code(self):
        self.remove_script()
        self.assertTrue(app.ensure_upstream().is_file())
        self.assertEqual(app.git_commit(self.local), self.pinned)

    def test_update_refuses_head_without_script_and_keeps_local_copy(self):
        script = app.ensure_upstream()
        self.remove_script()
        with self.assertRaisesRegex(RuntimeError, "本地版本保持不变"):
            app.ensure_upstream(update=True)
        self.assertTrue(script.is_file())
        self.assertEqual(app.git_commit(self.local), self.pinned)

    def test_update_accepts_head_that_still_has_script(self):
        script = app.ensure_upstream()
        self.script.write_text("version = 2\n", encoding="utf-8")
        newer = self.commit("newer")
        self.assertEqual(app.ensure_upstream(update=True).read_text(encoding="utf-8").strip(),
                         "version = 2")
        self.assertEqual(app.git_commit(self.local), newer)
        self.assertTrue(script.is_file())

    def test_emptied_checkout_is_restored_to_pin(self):
        self.remove_script()
        subprocess.run(["git", "clone", "-q", self.remote.as_uri(), str(self.local)], check=True)
        self.assertFalse((self.local / app.UPSTREAM_SCRIPT).exists())
        self.assertTrue(app.ensure_upstream().is_file())
        self.assertEqual(app.git_commit(self.local), self.pinned)


class UpstreamConfigTests(unittest.TestCase):
    def test_pin_matches_watch_baseline(self):
        pins = json.loads((app.ROOT / ".github/upstreams.json").read_text(encoding="utf-8"))
        self.assertEqual(pins["finlater/weread.koplugin"], app.UPSTREAM_SHA)


if __name__ == "__main__":
    unittest.main()
