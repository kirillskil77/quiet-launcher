import hashlib
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ql import endpoints, instances, mods  # noqa: E402
from ql.config import Store  # noqa: E402


def jar(name=None, kind="fabric", extra=b""):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if name and kind == "fabric":
            zf.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": "x", "name": name}))
        elif name and kind == "forge":
            zf.writestr("META-INF/mods.toml", '[[mods]]\nmodId="x"\ndisplayName="%s"\n' % name)
        zf.writestr("x.txt", extra)
    return buf.getvalue()


def sha1(b):
    return hashlib.sha1(b).hexdigest()


# проект -> версии от новой к старой: (id версии, тип, имя файла, содержимое, зависимости)
PROJECTS = {}
FILES = {}
CALLS = []


def setup_projects():
    PROJECTS.clear()
    FILES.clear()
    CALLS[:] = []
    spec = {
        "A": ("Alpha", [("A2", "release", "alpha-2.jar", jar("Alpha", extra=b"2"), []),
                        ("A1", "release", "alpha-1.jar", jar("Alpha", extra=b"1"), [])]),
        "B": ("Beta", [("B2", "release", "beta-2.jar", jar("Beta", extra=b"2"), ["D"]),
                       ("B1", "release", "beta-1.jar", jar("Beta", extra=b"1"), [])]),
        "C": ("Gamma", [("C3", "beta", "gamma-3b.jar", jar("Gamma", extra=b"3"), []),
                        ("C1", "release", "gamma-1.jar", jar("Gamma", extra=b"1"), [])]),
        "D": ("Delta lib", [("D1", "release", "delta-1.jar", jar("Delta", extra=b"d"), [])]),
        "RP": ("Pack", [("RP1", "release", "pack-1.zip", b"zip-pack", [])]),
        "NOVER": ("Nothing", []),
    }
    for pid, (title, versions) in spec.items():
        PROJECTS[pid] = {"title": title, "versions": versions}
        for vid, _t, fn, content, _d in versions:
            FILES["/files/" + fn] = content


class H(http.server.BaseHTTPRequestHandler):
    fail_bulk = False

    def log_message(self, *a):
        pass

    def _send(self, body, code=200):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _version(self, pid, v):
        vid, typ, fn, content, deps = v
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        return {"id": vid, "project_id": pid, "version_type": typ,
                "files": [{"primary": True, "filename": fn, "url": base + "/files/" + fn,
                           "hashes": {"sha1": sha1(content)}, "size": len(content)}],
                "dependencies": [{"project_id": d, "dependency_type": "required"} for d in deps]}

    def _by_hash(self, h):
        for pid, p in PROJECTS.items():
            for v in p["versions"]:
                if sha1(v[3]) == h:
                    return pid, p
        return None, None

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        CALLS.append("POST " + self.path)
        if self.path == "/api/version_files/update":
            if H.fail_bulk:
                return self._send({"error": "down"}, 500)
            out = {}
            for h in body["hashes"]:
                pid, p = self._by_hash(h)
                if pid and p["versions"]:
                    out[h] = self._version(pid, p["versions"][0])
            return self._send(out)
        if self.path == "/api/version_files":
            out = {}
            for h in body["hashes"]:
                pid, p = self._by_hash(h)
                if pid:
                    v = next(x for x in p["versions"] if sha1(x[3]) == h)
                    out[h] = self._version(pid, v)
            return self._send(out)
        self._send({}, 404)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        CALLS.append("GET " + u.path)
        if u.path in FILES:
            data = FILES[u.path]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        parts = u.path.split("/")
        if u.path == "/api/projects":
            ids = json.loads(urllib.parse.parse_qs(u.query)["ids"][0])
            return self._send([{"id": i, "title": PROJECTS[i]["title"]} for i in ids if i in PROJECTS])
        if len(parts) == 5 and parts[2] == "project" and parts[4] == "version":
            p = PROJECTS.get(parts[3])
            if p is None:
                return self._send([], 404)
            return self._send([self._version(parts[3], v) for v in p["versions"]])
        if len(parts) == 4 and parts[2] == "project":
            p = PROJECTS.get(parts[3])
            return self._send({"title": p["title"]} if p else {}, 200 if p else 404)
        self._send({}, 404)


class SyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.saved = endpoints.MODRINTH_API
        endpoints.MODRINTH_API = "http://127.0.0.1:%d/api" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        endpoints.MODRINTH_API = cls.saved
        cls.srv.shutdown()

    def setUp(self):
        setup_projects()
        H.fail_bulk = False
        mods._cache.clear()
        self.tmp = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.tmp, "home"))
        self.inst = instances.create_instance(self.store, "t", "1.20.1", "fabric", "0.15.0")
        self.mods_dir = os.path.join(self.inst.game_dir, "mods")
        os.makedirs(self.mods_dir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, name, content, folder="mods"):
        d = os.path.join(self.inst.game_dir, folder)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "wb") as f:
            f.write(content)

    # --- баг: список не обновлялся после ручных правок
    def test_manual_changes_are_picked_up(self):
        self.put("old.jar", jar("Old mod"))
        mods.sync_with_disk(self.inst)
        self.assertEqual([m["filename"] for m in self.inst.mods], ["old.jar"])
        os.remove(os.path.join(self.mods_dir, "old.jar"))                      # убрали руками
        self.put("new1.jar", jar("Brand New"))                                  # положили другие
        self.put("new2.jar", jar("Forge One", "forge"))
        self.put("plain.jar", jar(None))
        self.put("note.txt", b"not a mod")
        self.put("mine.zip", b"x", "resourcepacks")
        added, removed = mods.sync_with_disk(self.inst)
        self.assertEqual([m["filename"] for m in removed], ["old.jar"])
        titles = dict((m["filename"], m["title"]) for m in self.inst.mods)
        self.assertEqual(titles["new1.jar"], "Brand New")                       # название — из самого мода
        self.assertEqual(titles["new2.jar"], "Forge One")
        self.assertEqual(titles["plain.jar"], "plain")
        self.assertNotIn("note.txt", titles)
        self.assertNotIn("old.jar", titles)
        rp = [m for m in self.inst.mods if m["filename"] == "mine.zip"][0]
        self.assertEqual(rp["kind"], "resourcepack")
        self.assertEqual(mods.sync_with_disk(self.inst), ([], []))               # повтор ничего не меняет
        # состояние сохранено на диск
        again = instances.Instance(self.inst.folder, instances.read_json(os.path.join(self.inst.folder, "instance.json")))\
            if hasattr(instances, "read_json") else None
        if again is not None:
            self.assertEqual(sorted(m["filename"] for m in again.mods), sorted(m["filename"] for m in self.inst.mods))

    def test_missing_folder_does_not_wipe_records(self):
        self.inst.mods.append({"project_id": "A", "version_id": "A1", "filename": "alpha-1.jar", "title": "Alpha"})
        self.inst.mods.append({"project_id": "RP", "version_id": "RP1", "filename": "p.zip", "title": "P", "kind": "resourcepack"})
        shutil.rmtree(self.mods_dir)                                            # папки модов нет (диск отключили?)
        added, removed = mods.sync_with_disk(self.inst)
        self.assertEqual(removed, [])
        self.assertEqual(len(self.inst.mods), 2)

    def test_signature_changes_with_files(self):
        s1 = mods.disk_signature(self.inst)
        self.put("a.jar", jar("A"))
        s2 = mods.disk_signature(self.inst)
        self.assertNotEqual(s1, s2)
        self.assertEqual(s2, mods.disk_signature(self.inst))

    # --- опознание файлов, положенных вручную
    def test_identify_local_files_by_hash(self):
        self.put("whatever-name.jar", PROJECTS["A"]["versions"][1][3])          # это Alpha 1 под чужим именем
        self.put("unknown.jar", jar("Mystery"))
        mods.sync_with_disk(self.inst)
        self.assertEqual(mods.identify_local(self.inst), 1)
        e = [m for m in self.inst.mods if m["filename"] == "whatever-name.jar"][0]
        self.assertEqual((e["project_id"], e["version_id"], e["title"]), ("A", "A1", "Alpha"))
        self.assertEqual([m for m in self.inst.mods if m["filename"] == "unknown.jar"][0]["project_id"], "")

    # --- быстрое обновление
    def test_update_all_uses_one_bulk_request(self):
        self.put("alpha-1.jar", PROJECTS["A"]["versions"][1][3])
        self.put("beta-1.jar", PROJECTS["B"]["versions"][1][3])
        self.put("gamma-1.jar", PROJECTS["C"]["versions"][1][3])                # у Gamma новее только бета-версия
        self.put("delta-1.jar", PROJECTS["D"]["versions"][0][3])                # уже последняя
        self.put("manual-alpha.jar", PROJECTS["A"]["versions"][1][3])           # дубль-файл Alpha 1 без записи
        n = mods.update_mods(self.inst)
        names = sorted(os.listdir(self.mods_dir))
        self.assertIn("alpha-2.jar", names)
        self.assertIn("beta-2.jar", names)
        self.assertNotIn("alpha-1.jar", names)                                   # старые файлы убраны
        self.assertNotIn("beta-1.jar", names)
        self.assertIn("gamma-1.jar", names)                                      # бета-версию не навязываем
        self.assertIn("delta-1.jar", names)
        self.assertEqual(n, 3)                                                   # alpha-1, manual-alpha, beta-1
        self.assertEqual(CALLS.count("POST /api/version_files/update"), 1)
        self.assertEqual([c for c in CALLS if c.startswith("GET /api/project/")], [])   # ни одного запроса «по одному»
        e = [m for m in self.inst.mods if m["project_id"] == "B"][0]
        self.assertEqual((e["filename"], e["version_id"]), ("beta-2.jar", "B2"))

    def test_update_falls_back_when_bulk_endpoint_fails(self):
        H.fail_bulk = True
        self.put("alpha-1.jar", PROJECTS["A"]["versions"][1][3])
        mods.sync_with_disk(self.inst)
        mods.identify_local(self.inst)
        self.assertEqual(mods.update_mods(self.inst), 1)
        self.assertIn("alpha-2.jar", os.listdir(self.mods_dir))

    def test_update_offline_does_not_crash(self):
        old = endpoints.MODRINTH_API
        self.put("alpha-1.jar", PROJECTS["A"]["versions"][1][3])
        mods.sync_with_disk(self.inst)
        endpoints.MODRINTH_API = "http://127.0.0.1:9/api"
        try:
            try:
                mods.update_mods(self.inst)
            except Exception as e:                                               # noqa: BLE001
                self.assertNotIsInstance(e, KeyError)
        finally:
            endpoints.MODRINTH_API = old
        self.assertEqual([m["filename"] for m in self.inst.mods], ["alpha-1.jar"])   # запись не потеряна

    # --- параллельная установка
    def test_install_many_with_dependencies_and_skips(self):
        entries, skipped = mods.install_many(self.inst, [("B", "Beta", "mod"), ("A", "Alpha", "mod"),
                                                         ("RP", "Pack", "resourcepack"), ("NOVER", "Nothing", "mod"),
                                                         ("MISSING", "Ghost", "mod")])
        names = sorted(e["filename"] for e in entries)
        self.assertEqual(names, ["alpha-2.jar", "beta-2.jar", "delta-1.jar", "pack-1.zip"])    # Delta — зависимость Beta
        self.assertTrue(os.path.isfile(os.path.join(self.inst.game_dir, "resourcepacks", "pack-1.zip")))
        self.assertTrue(os.path.isfile(os.path.join(self.mods_dir, "delta-1.jar")))
        self.assertEqual(len(skipped), 2)
        self.assertTrue(any("Nothing" in s for s in skipped) and any("Ghost" in s for s in skipped))
        e2, s2 = mods.install_many(self.inst, [("A", "Alpha", "mod")])           # уже стоит — не дублируем
        self.assertEqual((e2, s2), ([], []))
        self.assertEqual(len([m for m in self.inst.mods if m["project_id"] == "A"]), 1)

    def test_install_many_refuses_mods_for_vanilla(self):
        v = instances.create_instance(self.store, "v", "1.20.1")
        entries, skipped = mods.install_many(v, [("A", "Alpha", "mod")])
        self.assertEqual(entries, [])
        self.assertEqual(len(skipped), 1)


if __name__ == "__main__":
    unittest.main()
