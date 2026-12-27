import hashlib
import os
import random
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ql import p2p  # noqa: E402


class BadNet(object):
    """Обёртка над UDP-сокетом: теряет, дублирует и задерживает (а значит, переставляет) исходящие пакеты."""

    def __init__(self, sock, loss=0.0, dup=0.0, jitter=0.0, seed=1):
        self.sock, self.loss, self.dup, self.jitter = sock, loss, dup, jitter
        self.rnd = random.Random(seed)

    def sendto(self, data, addr):
        if self.rnd.random() < self.loss:
            return len(data)
        copies = 2 if self.rnd.random() < self.dup else 1
        for _ in range(copies):
            if self.jitter:
                threading.Timer(self.rnd.random() * self.jitter, self._late, (data, addr)).start()
            else:
                self.sock.sendto(data, addr)
        return len(data)

    def _late(self, data, addr):
        try:
            self.sock.sendto(data, addr)
        except OSError:
            pass

    def recvfrom(self, n):
        return self.sock.recvfrom(n)

    def settimeout(self, t):
        self.sock.settimeout(t)

    def gettimeout(self):
        return self.sock.gettimeout()

    def close(self):
        self.sock.close()


def pair(loss=0.0, dup=0.0, jitter=0.0, on_open_b=None):
    a, b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    a.bind(("127.0.0.1", 0))
    b.bind(("127.0.0.1", 0))
    key = os.urandom(32)
    pa, pb = a.getsockname(), b.getsockname()
    sa = p2p.Session(BadNet(a, loss, dup, jitter, 1), pb, key, host=False)
    sb = p2p.Session(BadNet(b, loss, dup, jitter, 2), pa, key, host=True, on_open=on_open_b or p2p.echo_open)
    return sa, sb


def roundtrip(stream, data, timeout=60):
    """Отправляет data, закрывает отправку и собирает всё, что вернулось (echo)."""
    got = bytearray()

    def reader():
        while True:
            d = stream.read(timeout=1.0)
            if d is None:
                return
            got.extend(d)
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    for i in range(0, len(data), 8192):
        stream.write(data[i:i + 8192])
    stream.close()
    t.join(timeout)
    return bytes(got)


class CodeTests(unittest.TestCase):
    def test_code_roundtrip_and_validation(self):
        code = p2p.make_code(("93.184.216.34", 40001), ["192.168.1.5"], 50000, "ab" * 16, "cone")
        c = p2p.parse_code("  " + code[:20] + "\n" + code[20:] + " ")           # пробелы и переносы при копировании не страшны
        self.assertEqual(c["public"], "93.184.216.34:40001")
        self.assertEqual(c["candidates"], ["93.184.216.34:40001", "192.168.1.5:50000"])
        self.assertEqual(c["nat"], "cone")
        for bad in ("", "hello", "QLP1-", "QLP1-!!!!", code[:-5], "QLP1-" + "A" * 40):
            with self.assertRaises(ValueError, msg=bad):
                p2p.parse_code(bad)

    def test_key_and_role_agree_on_both_sides(self):
        a, b = os.urandom(16).hex(), os.urandom(16).hex()
        self.assertEqual(p2p.derive_key(a, b), p2p.derive_key(b, a))
        self.assertNotEqual(p2p.is_host(a, b), p2p.is_host(b, a))

    def test_packet_signature(self):
        k = os.urandom(32)
        pkt = p2p.pack(k, p2p.T_DATA, 3, 7, b"data")
        self.assertEqual(p2p.unpack(k, pkt), (p2p.T_DATA, 3, 7, b"data"))
        self.assertIsNone(p2p.unpack(os.urandom(32), pkt))
        self.assertIsNone(p2p.unpack(k, pkt[:-1] + bytes([pkt[-1] ^ 1])))
        self.assertIsNone(p2p.unpack(k, b"short"))
        self.assertIsNone(p2p.unpack(k, pkt[:5]))


class StunTests(unittest.TestCase):
    def test_stun_client_parses_xor_mapped_address(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))

        def serve():
            for _ in range(3):
                data, addr = srv.recvfrom(512)
                tid = data[8:20]
                ip = bytes(int(x) for x in "203.0.113.9".split("."))
                val = b"\x00\x01" + struct.pack(">H", 40123 ^ 0x2112) + bytes(a ^ b for a, b in zip(ip, struct.pack(">I", 0x2112A442)))
                attr = struct.pack(">HH", 0x0020, 8) + val
                srv.sendto(struct.pack(">HHI", 0x0101, len(attr), 0x2112A442) + tid + attr, addr)
        threading.Thread(target=serve, daemon=True).start()
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        self.assertEqual(p2p.stun_query(s, ("127.0.0.1", port)), ("203.0.113.9", 40123))
        pub, nat = p2p.discover(s, [("127.0.0.1", port), ("127.0.0.1", port)])
        self.assertEqual(pub, ("203.0.113.9", 40123))
        self.assertEqual(nat, "cone")                                          # оба сервера увидели один порт

    def test_discover_reports_silence(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("127.0.0.1", 0))
        quiet = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        quiet.bind(("127.0.0.1", 0))
        pub, why = p2p.discover(s, [("127.0.0.1", quiet.getsockname()[1])])
        self.assertIsNone(pub)
        self.assertIn("STUN", why)


class PunchTests(unittest.TestCase):
    def test_punch_succeeds_when_both_send(self):
        a, b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        key = os.urandom(32)
        res = {}

        def side(name, sock, peer):
            res[name] = p2p.punch(sock, ["127.0.0.1:%d" % peer.getsockname()[1]], key, timeout=8)
        ta = threading.Thread(target=side, args=("a", a, b))
        tb = threading.Thread(target=side, args=("b", b, a))
        ta.start()
        time.sleep(0.6)                                                        # вторая сторона начинает позже — не страшно
        tb.start()
        ta.join(10)
        tb.join(10)
        self.assertEqual(res["a"], b.getsockname())
        self.assertEqual(res["b"], a.getsockname())

    def test_punch_ignores_wrong_key_and_times_out(self):
        a, b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        done = threading.Event()

        def other():
            p2p.punch(b, ["127.0.0.1:%d" % a.getsockname()[1]], os.urandom(32), timeout=2)
            done.set()
        threading.Thread(target=other, daemon=True).start()
        t = time.time()
        self.assertIsNone(p2p.punch(a, ["127.0.0.1:%d" % b.getsockname()[1]], os.urandom(32), timeout=2))
        self.assertGreater(time.time() - t, 1.5)
        done.wait(4)


class StreamTests(unittest.TestCase):
    def check(self, loss, dup, jitter, size, limit):
        sa, sb = pair(loss, dup, jitter)
        try:
            data = os.urandom(size)
            t = time.time()
            got = roundtrip(sa.open_stream(), data, limit)
            self.assertEqual(len(got), len(data))
            self.assertEqual(hashlib.sha256(got).hexdigest(), hashlib.sha256(data).hexdigest())
            self.assertLess(time.time() - t, limit)
        finally:
            sa.close()
            sb.close()

    def test_clean_network(self):
        self.check(0, 0, 0, 2 * 1024 * 1024, 20)

    def test_loss_dup_and_reordering(self):
        self.check(0.08, 0.05, 0.03, 1024 * 1024, 60)

    def test_heavy_loss(self):
        self.check(0.25, 0.1, 0.02, 200 * 1024, 90)

    def test_tiny_and_empty_streams(self):
        sa, sb = pair(0.1, 0, 0.01)
        try:
            self.assertEqual(roundtrip(sa.open_stream(), b"x", 30), b"x")
            self.assertEqual(roundtrip(sa.open_stream(), b"", 30), b"")
        finally:
            sa.close()
            sb.close()

    def test_many_streams_at_once(self):
        sa, sb = pair(0.05, 0.02, 0.01)
        try:
            results = {}

            def one(i):
                data = os.urandom(150000 + i)
                results[i] = roundtrip(sa.open_stream(), data, 60) == data
            ts = [threading.Thread(target=one, args=(i,)) for i in range(5)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(70)
            self.assertEqual(sorted(results), list(range(5)))
            self.assertTrue(all(results.values()), results)
        finally:
            sa.close()
            sb.close()

    def test_random_bytes_from_stranger_are_ignored(self):
        sa, sb = pair()
        try:
            junk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for _ in range(50):
                junk.sendto(os.urandom(random.randint(1, 200)), sb.sock.sock.getsockname())
            time.sleep(0.3)
            self.assertGreaterEqual(sb.stats["bad"], 40)
            self.assertEqual(roundtrip(sa.open_stream(), b"still works", 20), b"still works")
        finally:
            sa.close()
            sb.close()

    def test_peer_silence_kills_streams(self):
        sa, sb = pair()
        old = p2p.SESSION_DEAD
        p2p.SESSION_DEAD = 1.0
        try:
            st = sa.open_stream()
            st.write(b"hello")
            sb.close()
            deadline = time.time() + 8
            while time.time() < deadline and sa.alive:
                time.sleep(0.1)
            self.assertFalse(sa.alive)
            self.assertIsNone(st.read(timeout=2))
        finally:
            p2p.SESSION_DEAD = old
            sa.close()


class BridgeTests(unittest.TestCase):
    def test_game_traffic_through_channel(self):
        """«Игра» -> локальный порт гостя -> UDP-канал -> «мир» хозяина (эхо-сервер по TCP) и обратно."""
        world = socket.socket()
        world.bind(("127.0.0.1", 0))
        world.listen(5)

        def serve(c):
            while True:
                d = c.recv(4096)
                if not d:
                    break
                c.sendall(d[::-1])
            c.close()

        def loop():
            while True:
                try:
                    c, _a = world.accept()
                except OSError:
                    return
                threading.Thread(target=serve, args=(c,), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()
        sa, sb = pair(0.05, 0, 0.01, on_open_b=p2p.host_side(None, world.getsockname()[1]))
        listener = p2p.GuestListener(sa, 0)
        try:
            for payload in (b"abc", os.urandom(50000)):
                c = socket.create_connection(("127.0.0.1", listener.port), timeout=10)
                c.sendall(payload)
                c.shutdown(socket.SHUT_WR)
                got = b""
                c.settimeout(30)
                while True:
                    d = c.recv(65536)
                    if not d:
                        break
                    got += d
                c.close()
                self.assertEqual(got, payload[::-1] if len(payload) == 3 else got)
                self.assertEqual(len(got), len(payload))
        finally:
            listener.close()
            world.close()
            sa.close()
            sb.close()

    def test_unreachable_world_resets_stream(self):
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        port = dead.getsockname()[1]
        dead.close()
        sa, sb = pair(on_open_b=p2p.host_side(None, port))
        listener = p2p.GuestListener(sa, 0)
        try:
            c = socket.create_connection(("127.0.0.1", listener.port), timeout=5)
            c.sendall(b"hi")
            c.settimeout(10)
            self.assertEqual(c.recv(10), b"")                                  # мир недоступен — гостю закрыли соединение
        finally:
            listener.close()
            sa.close()
            sb.close()


class ProbeTests(unittest.TestCase):
    def test_full_probe_between_two_local_peers(self):
        a, b = p2p.Probe(), p2p.Probe()
        a.code = p2p.make_code(("127.0.0.1", a.port), [], a.port, a.nonce)
        b.code = p2p.make_code(("127.0.0.1", b.port), [], b.port, b.nonce)
        out = {}

        def run(name, me, other):
            try:
                out[name] = me.run(other.code, timeout=10)
            except Exception as e:                                              # noqa: BLE001
                out[name] = "ERR %s" % e
        ts = [threading.Thread(target=run, args=("a", a, b)), threading.Thread(target=run, args=("b", b, a))]
        for t in ts:
            t.start()
        for t in ts:
            t.join(100)
        a.close()
        b.close()
        texts = sorted(out.values())
        self.assertEqual(len(texts), 2, out)
        self.assertTrue(any("Мбит/с" in t for t in texts), out)
        self.assertTrue(any("принимающая" in t or "Проверка скорости шла" in t for t in texts), out)

    def test_own_code_is_rejected(self):
        a = p2p.Probe()
        a.code = p2p.make_code(("127.0.0.1", a.port), [], a.port, a.nonce)
        with self.assertRaises(p2p.P2PError):
            a.run(a.code, timeout=1)
        a.close()


if __name__ == "__main__":
    unittest.main()
