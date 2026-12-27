import unittest
from ql import crash


class CrashTests(unittest.TestCase):
    def a(self, **kw):
        return [f.key for f in crash.analyze(crash.Ctx(**kw))]

    def test_oom(self):
        self.assertIn("oom", self.a(log="java.lang.OutOfMemoryError: Java heap space", ram=2048))

    def test_java_version(self):
        t = "UnsupportedClassVersionError: x has been compiled by a more recent version (class file version 65.0), this version of the Java Runtime only recognizes class file versions up to 52.0"
        f = crash.analyze(crash.Ctx(log=t))[0]
        self.assertEqual(f.key, "java_version")
        self.assertIn("21", f.text)

    def test_fabric_missing(self):
        t = "Mod 'Foo' (foo) 1.0 requires version 0.5 or later of fabric-api, which is missing!\n - Install fabric-api, version 0.5 or later."
        r = crash.analyze(crash.Ctx(log=t))
        self.assertEqual(r[0].key, "fabric_deps")
        self.assertIn("Fabric API", r[0].text + " ".join(r[0].tips))

    def test_missing_lib(self):
        self.assertIn("missing_lib", self.a(crash="NoClassDefFoundError: me/shedaniel/cloth/api/Foo".replace("/", ".")))

    def test_optifine_fabric(self):
        self.assertIn("optifine", self.a(loader="fabric", mods=["OptiFine_1.20.jar"]))

    def test_gpu(self):
        hs = "# Problematic frame:\n# C  [nvoglv64.dll+0x123]\nEXCEPTION_ACCESS_VIOLATION"
        self.assertEqual(self.a(hs=hs)[0], "gpu_driver")

    def test_unknown_and_scrub(self):
        self.assertEqual(crash.unknown_finding(crash.Ctx(code=3)).key, "unknown")
        self.assertNotIn("Ivan", crash.scrub(r"C:\Users\Ivan\AppData"))

    def test_exit_code(self):
        self.assertIn("exit_c0000135", self.a(code=0xC0000135))
        self.assertFalse(crash.should_explain(0, 0))


if __name__ == "__main__":
    unittest.main()
