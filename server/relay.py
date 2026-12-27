#!/usr/bin/env python3
"""Ретранслятор, совместимый с bore, для своего сервера (любой VPS с публичным IP, Python 3.8+, без зависимостей).

    python3 relay.py --min-port 20000 --max-port 20100

Откройте в файрволе TCP 7835 и диапазон портов. Лаунчер: Настройки → Миры → «Ретранслятор» → адрес вашего сервера.
Защита от злоупотреблений минимальная: не больше --per-ip туннелей с одного адреса и --max-tunnels всего.
Не выставляйте его в мир без файрвола и не гоните через него чужой трафик: это обычный TCP-ретранслятор.
"""
import argparse
import json
import random
import select
import socket
import sys
import threading
import time
import uuid

CONTROL_PORT = 7835
PENDING_TTL = 10


def encode(msg):
    return json.dumps(msg, separators=(",", ":")).encode("ascii") + b"\0"


def read_frame(sock, buf=b"", limit=1024):
    while b"\0" not in buf:
        if len(buf) > limit:
            raise ValueError("long frame")
        chunk = sock.recv(4096)
        if not chunk:
            return None, buf
        buf += chunk
    raw, buf = buf.split(b"\0", 1)
    return json.loads(raw.decode("utf-8")), buf


def pipe(a, b):
    def copy(src, dst):
        try:
            while True:
                d = src.recv(65536)
                if not d:
                    break
                dst.sendall(d)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
    t = threading.Thread(target=copy, args=(b, a), daemon=True)
    t.start()
    copy(a, b)
    t.join(2)
    for s in (a, b):
        try:
            s.close()
        except OSError:
            pass


class Relay(object):
    def __init__(self, host="0.0.0.0", control_port=CONTROL_PORT, min_port=1024, max_port=65535,
                 per_ip=3, max_tunnels=200, heartbeat=0.5, log=None):
        self.host, self.control_port = host, control_port
        self.min_port, self.max_port = min_port, max_port
        self.per_ip, self.max_tunnels, self.heartbeat = per_ip, max_tunnels, heartbeat
        self.log = log or (lambda *_: None)
        self.pending = {}                   # uuid -> (сокет игрока, время)
        self.tunnels = {}                   # id туннеля -> ip клиента
        self.lock = threading.Lock()
        self.listener = None
        self.stopped = threading.Event()

    def start(self):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((self.host, self.control_port))
        self.listener.listen(64)
        self.control_port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept_control, daemon=True).start()
        threading.Thread(target=self._sweep, daemon=True).start()
        return self.control_port

    def stop(self):
        self.stopped.set()
        try:
            self.listener.close()
        except OSError:
            pass

    def _sweep(self):
        while not self.stopped.wait(2):
            now = time.time()
            with self.lock:
                dead = [k for k, (_s, t) in self.pending.items() if now - t > PENDING_TTL]
                socks = [self.pending.pop(k)[0] for k in dead]
            for s in socks:
                s.close()

    def _accept_control(self):
        while not self.stopped.is_set():
            try:
                conn, addr = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._control, args=(conn, addr[0]), daemon=True).start()

    def _control(self, conn, ip):
        try:
            conn.settimeout(5)
            msg, buf = read_frame(conn)
            conn.settimeout(None)
            if isinstance(msg, dict) and "Accept" in msg:
                with self.lock:
                    entry = self.pending.pop(str(msg["Accept"]), None)
                if entry is None:
                    conn.close()
                    return
                if buf:
                    entry[0].sendall(buf)
                pipe(entry[0], conn)
            elif isinstance(msg, dict) and "Hello" in msg:
                self._tunnel(conn, ip, int(msg["Hello"]))
            else:
                conn.close()
        except (OSError, ValueError, TypeError):
            try:
                conn.close()
            except OSError:
                pass

    def _bind(self, want):
        ports = [want] if want else random.sample(range(self.min_port, self.max_port + 1),
                                                  min(40, self.max_port - self.min_port + 1))
        for p in ports:
            if not (self.min_port <= p <= self.max_port):
                raise ValueError("порт вне разрешённого диапазона %d–%d" % (self.min_port, self.max_port))
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((self.host, p))
                s.listen(32)
                return s
            except OSError:
                s.close()
        raise ValueError("нет свободных портов")

    def _tunnel(self, ctl, ip, want):
        with self.lock:
            mine = sum(1 for v in self.tunnels.values() if v == ip)
            if mine >= self.per_ip or len(self.tunnels) >= self.max_tunnels:
                ctl.sendall(encode({"Error": "слишком много туннелей"}))
                ctl.close()
                return
        try:
            lst = self._bind(want)
        except ValueError as e:
            ctl.sendall(encode({"Error": str(e)}))
            ctl.close()
            return
        tid = uuid.uuid4().hex
        with self.lock:
            self.tunnels[tid] = ip
        port = lst.getsockname()[1]
        self.log("туннель %s -> порт %d" % (ip, port))
        send_lock = threading.Lock()
        done = threading.Event()

        def send(msg):
            with send_lock:
                ctl.sendall(msg)

        def accept_players():
            while not done.is_set():
                try:
                    player, _a = lst.accept()
                except OSError:
                    return
                cid = str(uuid.uuid4())
                with self.lock:
                    self.pending[cid] = (player, time.time())
                try:
                    send(encode({"Connection": cid}))
                except OSError:
                    return

        try:
            send(encode({"Hello": port}))
            threading.Thread(target=accept_players, daemon=True).start()
            while not self.stopped.is_set():
                r, _, _ = select.select([ctl], [], [], self.heartbeat)
                if r:
                    if not ctl.recv(1024):          # клиент закрыл управляющую связь
                        break
                else:
                    send(encode("Heartbeat"))
        except OSError:
            pass
        finally:
            done.set()
            lst.close()
            ctl.close()
            with self.lock:
                self.tunnels.pop(tid, None)
            self.log("туннель на порту %d закрыт" % port)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--control-port", type=int, default=CONTROL_PORT)
    ap.add_argument("--min-port", type=int, default=20000)
    ap.add_argument("--max-port", type=int, default=20999)
    ap.add_argument("--per-ip", type=int, default=3)
    ap.add_argument("--max-tunnels", type=int, default=200)
    a = ap.parse_args()
    r = Relay(a.host, a.control_port, a.min_port, a.max_port, a.per_ip, a.max_tunnels,
              log=lambda m: print(time.strftime("%H:%M:%S"), m, flush=True))
    r.start()
    print("Ретранслятор слушает %s:%d, публичные порты %d–%d" % (a.host, r.control_port, a.min_port, a.max_port), flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        r.stop()


if __name__ == "__main__":
    sys.exit(main())
