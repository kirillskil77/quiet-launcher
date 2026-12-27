import http.server
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "server"))

from ql import auth, config, game, instances, lanshare, tunnel, upnp  # noqa: E402
import relay as relay_server  # noqa: E402


def echo_server():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(8)

    def serve(c):
        try:
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(d.upper())
        except OSError:
            pass
        c.close()

    def loop():
        while True:
            try:
                c, _a = s.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return s, s.getsockname()[1]


def recv_all(sock, n, timeout=5):
    sock.settimeout(timeout)
    out = b""
    while len(out) < n:
        d = sock.recv(n - len(out))
        if not d:
            break
        out += d
    return out


def packet(pid, body):
    pl = lanshare._varint(pid) + body
    return lanshare._varint(len(pl)) + pl


def mcstr(s):
    b = s.encode()
    return lanshare._varint(len(b)) + b


def handshake(state, proto=763):
    return packet(0, lanshare._varint(proto) + mcstr("host") + b"\x63\xdd" + lanshare._varint(state))


def login(name):
    return packet(0, mcstr(name) + b"\x00" * 16)


class TunnelTests(unittest.TestCase):
    def test_round_trip_through_relay(self):
        srv, port = echo_server()
        rl = relay_server.Relay(host="127.0.0.1", control_port=0, min_port=21000, max_port=21999, heartbeat=0.1)
        cp = rl.start()
        c = tunnel.BoreClient("127.0.0.1", port, control_port=cp)
        try:
            rp = c.start()
            self.assertTrue(21000 <= rp <= 21999)
            self.assertEqual(c.address, "127.0.0.1:%d" % rp)
            for word in (b"hello", b"second connection"):
                p = socket.create_connection(("127.0.0.1", rp), timeout=5)
                p.sendall(word)
                self.assertEqual(recv_all(p, len(word)), word.upper())
                p.close()
        finally:
            c.stop()
            rl.stop()
            srv.close()

    def test_relay_limits_and_errors(self):
        rl = relay_server.Relay(host="127.0.0.1", control_port=0, min_port=21000, max_port=21999, per_ip=1, heartbeat=0.1)
        cp = rl.start()
        a = tunnel.BoreClient("127.0.0.1", 1, control_port=cp)
        try:
            a.start()
            with self.assertRaises(tunnel.TunnelError) as cm:
                tunnel.BoreClient("127.0.0.1", 1, control_port=cp).start()
            self.assertIn("слишком много", str(cm.exception))
        finally:
            a.stop()
            rl.stop()

    def test_unreachable_relay_is_clear_error(self):
        with self.assertRaises(tunnel.TunnelError) as cm:
            tunnel.BoreClient("127.0.0.1", 1, control_port=9).start()
        self.assertIn("не удалось связаться", str(cm.exception))

    def test_frames_split_across_packets(self):
        a, b = socket.socketpair()
        r = tunnel.FrameReader(b)
        a.sendall(b'{"Hel')
        a.sendall(b'lo":5}\0"Heartbeat"\0')
        self.assertEqual(r.read(), {"Hello": 5})
        self.assertEqual(r.read(), "Heartbeat")
        a.close()
        self.assertIsNone(r.read())


class GateTests(unittest.TestCase):
    def test_parse_hello(self):
        self.assertEqual(lanshare.parse_hello(handshake(1)), ("status", None))
        self.assertEqual(lanshare.parse_hello(handshake(2) + login("Steve")), ("login", "Steve"))
        full = handshake(2) + login("Alex_1")
        for cut in range(1, len(full)):                       # неполные данные — ждём, а не падаем
            self.assertIsNone(lanshare.parse_hello(full[:cut]), cut)
        self.assertIsNone(lanshare.parse_hello(b"GET / HTTP/1.1\r\n\r\n"))     # ждёт данных, а Gate оборвёт по таймауту
        with self.assertRaises(ValueError):
            lanshare.parse_hello(packet(5, b"abc"))                               # первый пакет — не handshake
        with self.assertRaises(ValueError):
            lanshare.parse_hello(b"\xff\xff\xff\xff\xff\xff\xff")

    def test_gate_filters_nicknames(self):
        srv, port = echo_server()
        g = lanshare.Gate(allowed=lambda n: n.lower() == "friend", host="127.0.0.1")
        g.backend_port = port
        try:
            c = socket.create_connection(("127.0.0.1", g.port), timeout=5)
            c.sendall(handshake(2) + login("Friend"))
            c.sendall(b"abc")
            self.assertEqual(recv_all(c, 3 + 0)[:0], b"")      # данные Login Start эхо-сервер вернёт заглавными
            c.close()
            bad = socket.create_connection(("127.0.0.1", g.port), timeout=5)
            bad.sendall(handshake(2) + login("Stranger"))
            data = recv_all(bad, 400)
            self.assertIn("Stranger".encode(), data)             # игроку объяснили причину
            bad.settimeout(2)
            self.assertEqual(bad.recv(10), b"")                 # и соединение закрыто
            self.assertIn("Stranger", g.rejected)
            st = socket.create_connection(("127.0.0.1", g.port), timeout=5)
            st.sendall(handshake(1))                           # пинг из списка серверов проходит
            self.assertTrue(recv_all(st, 5))
            garbage = socket.create_connection(("127.0.0.1", g.port), timeout=5)
            garbage.sendall(b"\x00" * 5000)
            garbage.settimeout(5)
            try:
                self.assertEqual(garbage.recv(10), b"")
            except ConnectionResetError:
                pass                                           # сброс соединения тоже отказ
        finally:
            g.close()
            srv.close()

    def test_find_port_and_status(self):
        log = "[12:00:00] [Server thread/INFO]: Starting\n[12:01:02] [Server thread/INFO]: Started serving on 54321\n"
        self.assertEqual(lanshare.find_port(log), 54321)
        self.assertEqual(lanshare.find_port("Local game hosted on port 40000"), 40000)
        self.assertEqual(lanshare.find_port("[12:00:00] [Render thread/INFO] (Minecraft) [CHAT] Локальная игра запущена на порту 51234"), 51234)
        self.assertEqual(lanshare.find_port("[Render thread/INFO]: [CHAT] Local game hosted on port 60347"), 60347)
        self.assertIsNone(lanshare.find_port("[CHAT] <Bob> мой код 12345"))                       # обычный чат не считается
        self.assertIsNone(lanshare.find_port("Started serving on 80"))
        self.assertIsNone(lanshare.find_port("ничего"))
        self.assertEqual(lanshare.status_for("bore.pub:41234"), "world:bore.pub:41234")
        self.assertEqual(lanshare.address_from_status("world:bore.pub:41234"), "bore.pub:41234")
        self.assertEqual(lanshare.status_for("bore.pub:41234", "1.20.4"), "world:bore.pub:41234|1.20.4")
        self.assertEqual(lanshare.parse_status("world:bore.pub:41234|1.20.4"), ("bore.pub:41234", "1.20.4"))
        self.assertEqual(lanshare.parse_status("world:bore.pub:41234|<script>"), ("bore.pub:41234", ""))
        self.assertEqual(lanshare.status_for("bore.pub:41234", "x" * 30), "world:bore.pub:41234")      # не влезла версия
        self.assertEqual(lanshare.address_from_status("world:evil host:1"), "")
        self.assertEqual(lanshare.address_from_status("играет"), "")
        self.assertEqual(lanshare.status_for("x" * 90 + ":1234"), "")

    def test_allowed_modes(self):
        s = {"share_mode": "friends", "share_extra": "Bob, carol"}
        ls = lanshare.LanShare(s, lambda: ["Anna", "Me"], lambda *_: None)
        self.assertTrue(ls._allowed("anna"))
        self.assertTrue(ls._allowed("CAROL"))
        self.assertFalse(ls._allowed("Mallory"))
        s["share_mode"] = "all"
        self.assertTrue(ls._allowed("Mallory"))

    def test_log_watcher_starts_sharing(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "logs"))
        path = os.path.join(d, "logs", "latest.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write("старое\n")
        srv, port = echo_server()
        rl = relay_server.Relay(host="127.0.0.1", control_port=0, min_port=22000, max_port=22999, heartbeat=0.1)
        cp = rl.start()
        s = {"share_relay": "127.0.0.1", "share_method": "relay"}
        ls = lanshare.LanShare(s, lambda: ["Friend"], lambda *_: None)
        real = tunnel.BoreClient

        class Patched(real):
            def __init__(self, relay, local_port, log=None, **kw):
                kw["control_port"] = cp
                real.__init__(self, relay, local_port, log, **kw)
        tunnel.BoreClient = Patched
        try:
            ls.start(d)
            time.sleep(1.3)
            with open(path, "a", encoding="utf-8") as f:
                f.write("[Server thread/INFO]: Started serving on %d\n" % port)
            for _ in range(60):
                if ls.state == "up":
                    break
                time.sleep(0.1)
            self.assertEqual(ls.state, "up", ls.text)
            host, rp = ls.address.rsplit(":", 1)
            c = socket.create_connection((host, int(rp)), timeout=5)
            c.sendall(handshake(2) + login("Friend"))
            c.close()
            bad = socket.create_connection((host, int(rp)), timeout=5)
            bad.sendall(handshake(2) + login("Stranger"))
            self.assertIn(b"Stranger", recv_all(bad, 400))
        finally:
            tunnel.BoreClient = real
            ls.stop()
            rl.stop()
            srv.close()
        self.assertEqual(ls.state, "off")


class WatcherModeTests(unittest.TestCase):
    def test_scan_existing_finds_port_opened_before_start(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "logs"))
        with open(os.path.join(d, "logs", "latest.log"), "w", encoding="utf-8") as f:
            f.write("[CHAT] Локальная игра запущена на порту 52000\n")
        found = []
        for scan, expect in ((False, 0), (True, 1)):
            ls = lanshare.LanShare({"share_relay": "127.0.0.1"}, lambda: [], lambda *_: None)
            ls._world_open = lambda port, stop, found=found: found.append(port)
            ls.start(d, scan_existing=scan)
            time.sleep(1.6)
            ls.stop()
            self.assertEqual(len(found), expect, scan)
        self.assertEqual(found, [52000])

    def test_manual_port(self):
        ls = lanshare.LanShare({}, lambda: [], lambda *_: None)
        got = []
        ls._world_open = lambda port, stop: got.append(port)
        with self.assertRaises(ValueError):
            ls.set_port(80)
        ls.start(tempfile.mkdtemp())
        ls.set_port(54321)
        time.sleep(0.3)
        ls.stop()
        self.assertEqual(got, [54321])


class IGD(http.server.BaseHTTPRequestHandler):
    calls = []
    ext = "8.8.8.8"

    def log_message(self, *a):
        pass

    def do_GET(self):
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        body = ('<root xmlns="urn:schemas-upnp-org:device-1-0"><device><serviceList><service>'
                '<serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>'
                '<controlURL>/ctl</controlURL></service></serviceList></device></root>').encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"])).decode()
        action = self.headers["SOAPAction"].split("#")[1].strip('"')
        IGD.calls.append((action, data))
        if action == "AddPortMapping" and "<NewLeaseDuration>0<" in data and IGD.reject_zero:
            body, code = b"<errorDescription>OnlyPermanentLeasesSupported</errorDescription>", 500
        elif action == "GetExternalIPAddress":
            body, code = ("<NewExternalIPAddress>%s</NewExternalIPAddress>" % IGD.ext).encode(), 200
        else:
            body, code = b"<ok/>", 200
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    reject_zero = False


class UpnpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), IGD)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.loc = "http://127.0.0.1:%d/desc.xml" % cls.http.server_address[1]
        cls.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cls.udp.bind(("127.0.0.1", 0))
        threading.Thread(target=cls._ssdp, daemon=True).start()

    @classmethod
    def _ssdp(cls):
        while True:
            try:
                data, addr = cls.udp.recvfrom(2048)
            except OSError:
                return
            cls.udp.sendto(("HTTP/1.1 200 OK\r\nLOCATION: %s\r\nST: x\r\n\r\n" % cls.loc).encode(), addr)

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.udp.close()

    def setUp(self):
        IGD.calls, IGD.ext, IGD.reject_zero = [], "8.8.8.8", False

    def test_discovery_and_mapping(self):
        loc = upnp.discover(timeout=2, target=self.udp.getsockname())
        self.assertEqual(loc, self.loc)
        gw, ip, ext = upnp.open_port(25000, location=loc)
        self.assertEqual((ip, ext), ("8.8.8.8", 25000))
        add = [d for a, d in IGD.calls if a == "AddPortMapping"][0]
        self.assertIn("<NewInternalPort>25000<", add)
        gw.remove(ext)
        self.assertIn("DeletePortMapping", [a for a, _d in IGD.calls])

    def test_retries_with_lease_when_router_rejects_permanent(self):
        IGD.reject_zero = True
        upnp.open_port(25001, location=self.loc)
        leases = [d for a, d in IGD.calls if a == "AddPortMapping"]
        self.assertEqual(len(leases), 2)
        self.assertIn("<NewLeaseDuration>7200<", leases[1])

    def test_cgnat_is_reported_and_mapping_removed(self):
        IGD.ext = "100.64.3.4"
        with self.assertRaises(upnp.UpnpError) as cm:
            upnp.open_port(25002, location=self.loc)
        self.assertIn("общий внешний адрес", str(cm.exception))
        self.assertIn("DeletePortMapping", [a for a, _d in IGD.calls])

    def test_is_public(self):
        for ip in ("8.8.8.8", "93.184.216.34"):
            self.assertTrue(upnp.is_public(ip), ip)
        for ip in ("192.168.1.5", "10.0.0.2", "100.64.0.1", "127.0.0.1", "", "abc"):
            self.assertFalse(upnp.is_public(ip), ip)


class JoinArgsTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.store = config.Store(os.path.join(self.home, "h"))

    def _cmd(self, version, join):
        inst = instances.create_instance(self.store, "T", "1.20.1")

        class P:
            pass
        p = P()
        p.java, p.classpath, p.natives_dir = "java", ["a.jar"], inst.natives_dir
        p.assets_root = p.game_assets = self.store.assets
        p.log_config = ""
        p.version = version
        return game.build_command(self.store, inst, p, auth.identity(auth.new_offline("Steve")), join=join)

    def test_quick_play_for_new_versions(self):
        v = {"id": "1.20.4", "mainClass": "Main", "assetIndex": {"id": "5"}, "arguments": {"jvm": [], "game": [
            {"rules": [{"action": "allow", "features": {"has_quick_plays_support": True}}],
             "value": ["--quickPlayPath", "${quickPlayPath}"]},
            {"rules": [{"action": "allow", "features": {"is_quick_play_multiplayer": True}}],
             "value": ["--quickPlayMultiplayer", "${quickPlayMultiplayer}"]}]}}
        cmd = self._cmd(v, "bore.pub:41234")
        self.assertEqual(cmd[cmd.index("--quickPlayMultiplayer") + 1], "bore.pub:41234")
        self.assertNotIn("--quickPlayMultiplayer", self._cmd(v, None))

    def test_server_port_for_older_versions(self):
        v = {"id": "1.16.5", "mainClass": "Main", "minecraftArguments": "--username ${auth_player_name}"}
        cmd = self._cmd(v, "1.2.3.4:25565")
        self.assertEqual(cmd[-4:], ["--server", "1.2.3.4", "--port", "25565"])
        v2 = {"id": "1.19.4", "mainClass": "Main", "assetIndex": {"id": "5"}, "arguments": {"jvm": [], "game": ["--username", "x"]}}
        self.assertEqual(self._cmd(v2, "h.example:1234")[-4:], ["--server", "h.example", "--port", "1234"])


if __name__ == "__main__":
    unittest.main()
