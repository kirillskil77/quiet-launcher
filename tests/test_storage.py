import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ql import config, storage  # noqa: E402
from ql.util import Cancelled  # noqa: E402


def make_tree(root):
    for rel, data in (("settings.json", b"{}"), ("shared/runtime/j/bin/java", b"\x7fELF" * 1000), ("instances/a/mods/x.jar", b"z" * 300000),
                      ("instances/a/saves/w/level.dat", b"1")):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
    os.chmod(os.path.join(root, "shared/runtime/j/bin/java"), 0o755)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_migrate_same_device_renames(self):
        src, dst = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        make_tree(src)
        storage.migrate(src, dst)
        self.assertTrue(os.path.exists(os.path.join(dst, "instances/a/mods/x.jar")))
        self.assertEqual(os.listdir(src), [])

    def test_migrate_copy_path(self):
        src, dst = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        make_tree(src)
        orig = storage._same_device
        storage._same_device = lambda a, b: False          # имитация другого диска
        seen = []
        try:
            storage.migrate(src, dst, lambda d, t: seen.append((d, t)))
        finally:
            storage._same_device = orig
        self.assertTrue(os.access(os.path.join(dst, "shared/runtime/j/bin/java"), os.X_OK))   # права сохранены
        self.assertEqual(os.path.getsize(os.path.join(dst, "instances/a/mods/x.jar")), 300000)
        self.assertEqual(os.listdir(src), [])
        self.assertEqual(seen[-1][0], seen[-1][1])

    def test_cancel_leaves_source_intact(self):
        src, dst = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        make_tree(src)
        orig = storage._same_device
        storage._same_device = lambda a, b: False
        ev = threading.Event()
        ev.set()
        try:
            with self.assertRaises(Cancelled):
                storage.migrate(src, dst, cancel=ev)
        finally:
            storage._same_device = orig
        self.assertTrue(os.path.exists(os.path.join(src, "instances/a/mods/x.jar")))
        self.assertFalse(any(files for _r, _d, files in os.walk(dst)))

    def test_rename_conflict_rolls_back(self):
        src, dst = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        make_tree(src)
        os.makedirs(os.path.join(dst, "shared"))
        with self.assertRaises(OSError):
            storage.migrate(src, dst)
        self.assertTrue(os.path.exists(os.path.join(src, "instances")))
        self.assertTrue(os.path.exists(os.path.join(src, "settings.json")))

    def test_resolve_and_check(self):
        folder = os.path.join(self.tmp, "Games")
        os.makedirs(folder)
        self.assertEqual(storage.resolve_target(folder), folder)                     # пустая — используем как есть
        open(os.path.join(folder, "other.txt"), "w").close()
        self.assertEqual(storage.resolve_target(folder), os.path.join(folder, "QuietLauncher"))
        self.assertIn("внутри", storage.check_target(self.tmp, os.path.join(self.tmp, "x")))
        self.assertIn("уже текущая", storage.check_target(self.tmp, self.tmp))
        self.assertEqual(storage.check_target(os.path.join(self.tmp, "src"), os.path.join(self.tmp, "ok")), "")

    def test_pointer_file(self):
        old = os.environ.get("XDG_DATA_HOME"), os.environ.get("APPDATA"), os.environ.get("QL_HOME")
        os.environ["XDG_DATA_HOME"] = os.environ["APPDATA"] = os.path.join(self.tmp, "anchor")
        os.environ.pop("QL_HOME", None)
        try:
            target = os.path.join(self.tmp, "D", "QuietLauncher")
            config.set_custom_home(target)
            self.assertEqual(config.custom_home(), target)
            self.assertEqual(config.Store().home, target)
            config.set_custom_home(None)
            self.assertIsNone(config.custom_home())
            config.set_custom_home(target)
            shutil.rmtree(os.path.join(self.tmp, "D"))
            os.chmod(self.tmp, 0o755)
        finally:
            for k, v in zip(("XDG_DATA_HOME", "APPDATA", "QL_HOME"), old):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_fmt(self):
        self.assertEqual(storage.fmt_size(5 * (1 << 30)), "5.0 ГБ")
        self.assertEqual(storage.fmt_size(None), "?")


if __name__ == "__main__":
    unittest.main()
