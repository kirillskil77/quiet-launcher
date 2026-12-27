"""Прямое подключение друзей через воркер: записки, пробивка (по loopback), канал до «мира»."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ql import friends, lanshare, p2p, p2pshare  # noqa: E402
from ql.config import Store  # noqa: E402
from tests.test_friends import SERVER, node_ok  # noqa: E402


def echo_server():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(5)

    def serve(c):
        try:
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(d)
        except OSError:
            pass
        c.close()

    def loop():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return s


@unittest.skipUnless(node_ok(), "нужен Node 22+")
class P2PShareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen([node_ok(), "--no-warnings", SERVER, "0"], stdout=subprocess.PIPE)
        cls.base = "http://127.0.0.1:%s" % cls.proc.stdout.readline().decode().strip().split()[-1]
        cls.tmp = tempfile.mkdtemp()
        cls.host, cls.guest, cls.stranger = [friends.Friends(Store(os.path.join(cls.tmp, n)), base=cls.base) for n in ("h", "g", "s")]
        cls.host.register("Hosty")                       # регистраций не больше пяти в час с одного адреса
        cls.guest.register("Guesty")
        cls.stranger.register("Stranger")
        cls.guest.request_friend(cls.host.profile["code"])
        cls.host.respond(cls.guest.profile["id"], True)
        cls.orig = p2p.discover
        p2p.discover = lambda sock, servers=None: (("127.0.0.1", sock.getsockname()[1]), "cone")

    @classmethod
    def tearDownClass(cls):
        p2p.discover = cls.orig
        cls.proc.terminate()
        cls.proc.wait(5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.world = echo_server()
        self.hub = None

    def tearDown(self):
        if self.hub:
            self.hub.stop()
        self.world.close()

    def test_guest_reaches_world(self):
        self.hub = p2pshare.Hub(self.host, lambda: self.world.getsockname()[1], poll=0.2)
        self.hub.start()
        link = p2pshare.connect(self.guest, self.host.profile["id"], answer_wait=15, punch_timeout=10)
        try:
            c = socket.create_connection(("127.0.0.1", link.port), timeout=5)
            msg = os.urandom(50000)
            c.sendall(msg)
            got = b""
            while len(got) < len(msg):
                d = c.recv(65536)
                if not d:
                    break
                got += d
            c.close()
            self.assertEqual(got, msg)
            self.assertTrue(link.alive)
            self.assertEqual(self.hub.guests, 1)
        finally:
            link.close()

    def test_host_not_sharing(self):
        with self.assertRaises(p2p.P2PError) as ctx:
            p2pshare.connect(self.guest, self.host.profile["id"], answer_wait=2.5)
        self.assertIn("не ответил", str(ctx.exception))

    def test_not_friends(self):
        with self.assertRaises(p2p.P2PError) as ctx:
            p2pshare.connect(self.stranger, self.host.profile["id"], answer_wait=2)
        self.assertIn("не друзья", str(ctx.exception))

    def test_lanshare_full_chain(self):
        """Раздача целиком: LanShare поднимает фильтр и хаб; гость заходит напрямую, чужой ник отсекается."""
        import time
        gdir = tempfile.mkdtemp()
        os.makedirs(os.path.join(gdir, "logs"))
        lan = lanshare.LanShare({"share_method": "p2p", "share_mode": "friends"}, lambda: ["Guesty", "Hosty"], lambda *_: None,
                                api_fn=lambda: self.host)
        lan.start(gdir)
        try:
            lan.set_port(self.world.getsockname()[1])
            end = time.time() + 15
            while time.time() < end and lan.state != "up":
                time.sleep(0.1)
            self.assertEqual(lan.state, "up")
            self.assertTrue(lan.p2p)
            self.assertEqual(lanshare.status_for(lan.address, "1.20.1", lan.p2p), "world:-|1.20.1|p2p")
            link = p2pshare.connect(self.guest, self.host.profile["id"], answer_wait=15, punch_timeout=10)
            try:
                def hello(name):
                    def vi(n):
                        return bytes([n])
                    hs = b"\x00" + vi(47) + vi(9) + b"localhost" + b"\x63\xdd" + vi(2)
                    nm = name.encode()
                    ls = b"\x00" + vi(len(nm)) + nm
                    return vi(len(hs)) + hs + vi(len(ls)) + ls
                ok = socket.create_connection(("127.0.0.1", link.port), timeout=5)
                ok.sendall(hello("Guesty"))
                got = b""
                while len(got) < len(hello("Guesty")):
                    d = ok.recv(4096)
                    if not d:
                        break
                    got += d
                self.assertEqual(got, hello("Guesty"))              # пустили: эхо мира вернуло то же самое
                ok.close()
                bad = socket.create_connection(("127.0.0.1", link.port), timeout=5)
                bad.sendall(hello("Evil"))
                data = b""
                while True:
                    d = bad.recv(4096)
                    if not d:
                        break
                    data += d
                self.assertIn("Evil".encode(), data)                # отказ «Вас нет в списке…»
                self.assertIn("списке".encode("utf-8"), data)
            finally:
                link.close()
        finally:
            lan.stop()
            shutil.rmtree(gdir, ignore_errors=True)

    def test_status(self):
        self.assertEqual(lanshare.status_for("bore.pub:1234", "1.20.1", True), "world:bore.pub:1234|1.20.1|p2p")
        self.assertEqual(lanshare.status_for("", "1.20.1", True), "world:-|1.20.1|p2p")
        self.assertEqual(lanshare.status_for("", "", True), "world:-||p2p")
        self.assertEqual(lanshare.status_for("", "1.20.1", False), "")
        self.assertEqual(lanshare.parse_world("world:-|1.20.1|p2p"), {"addr": "", "ver": "1.20.1", "p2p": True})
        self.assertEqual(lanshare.parse_world("world:bore.pub:1234|1.20.1"), {"addr": "bore.pub:1234", "ver": "1.20.1", "p2p": False})
        self.assertIsNone(lanshare.parse_world("world:-|1.20.1"))
        self.assertIsNone(lanshare.parse_world("играет"))
        self.assertEqual(lanshare.parse_status("world:-|1.20.1|p2p"), ("", "1.20.1"))     # адреса нет: старый код не предложит зайти


if __name__ == "__main__":
    unittest.main()
