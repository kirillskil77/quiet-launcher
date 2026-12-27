import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ql import game


class VersionName(unittest.TestCase):
    def _cmd(self, version):
        store = types.SimpleNamespace(settings={"ram_mb": 2048, "jvm_tuning": False}, libraries="/lib")
        inst = types.SimpleNamespace(ram_mb=0, jvm_args="", game_dir="/g")
        prep = types.SimpleNamespace(version=version, classpath=["/lib/a.jar", "/v/1.21.1/1.21.1.jar"], java="java",
                                     assets_root="/a", game_assets="/a", natives_dir="/n", log_config=None)
        ident = {"username": "S", "uuid": "u", "access_token": "t", "user_type": "legacy"}
        return game.build_command(store, inst, prep, ident)

    def test_ignorelist_matches_client_jar_name(self):
        v = {"id": "neoforge-21.1.268", "_jar_id": "1.21.1", "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
             "arguments": {"jvm": ["-DignoreList=asm,neoforge-,${version_name}.jar", "-cp", "${classpath}"],
                           "game": ["--version", "${version_name}"]}}
        cmd = self._cmd(v)
        self.assertIn("-DignoreList=asm,neoforge-,1.21.1.jar", cmd)
        self.assertTrue(any(c.endswith("1.21.1.jar") for c in cmd[cmd.index("-cp") + 1].split(os.pathsep)))


if __name__ == "__main__":
    unittest.main()
