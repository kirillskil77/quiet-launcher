"""Прямое соединение между двумя лаунчерами без сервера-посредника (UDP hole punching)
и надёжная передача TCP-потоков поверх UDP. Только стандартная библиотека: работает и на Windows 7.

Как это устроено (подробно, простыми словами — в README):
 1. STUN: каждый лаунчер спрашивает у публичного STUN-сервера, «с какого адреса и порта меня видно снаружи».
 2. Обмен кодами: друзья обмениваются этими адресами (код = адрес + случайное число для подписи пакетов).
 3. Пробивка: оба одновременно шлют друг другу UDP-пакеты. Роутеры видят «исходящий пакет» и пускают ответный
    внутрь — так в NAT появляется «дырка».
 4. Поверх UDP работает свой маленький TCP: нумерация пакетов, подтверждения, повторная отправка, окно.
    Игра общается с обычным TCP-портом на своём компьютере, а лаунчеры переносят байты по этому каналу.
 5. Каждый пакет подписан общим ключом (HMAC): посторонний не может вклиниться в канал.
Шифрования нет (в офлайн-режиме Minecraft его всё равно не использует): подпись защищает от подмены, но не от подсматривания.
"""
import base64
import collections
import hashlib
import hmac
import ipaddress
import json
import os
import queue
import socket
import struct
import threading
import time

STUN_SERVERS = (("stun.l.google.com", 19302), ("stun1.l.google.com", 19302),
                ("stun.cloudflare.com", 3478), ("stun.nextcloud.com", 3478))
CODE_PREFIX = "QLP1-"

MSS = 1100                      # полезных байт в пакете: заведомо меньше типичного MTU, чтобы пакеты не дробились
WINDOW = 96                     # пакетов «в полёте» без подтверждения (~100 КБ)
RWND = 512                      # сколько пакетов вперёд принимающий готов запомнить
MAC_LEN = 8
MAX_PENDING = 1 << 20           # сколько байт можно накопить в очереди на отправку, прежде чем write() начнёт ждать
SESSION_DEAD = 45.0             # тишина дольше этого — канал считается оборванным
KEEPALIVE = 8.0                 # раз в столько секунд шлём «я тут», чтобы роутер не закрыл «дырку»

HDR = struct.Struct(">BHI")     # тип пакета, номер потока, номер пакета
T_HELLO, T_HELLOACK, T_DATA, T_ACK, T_OPEN, T_FIN, T_RST, T_KEEP = range(1, 9)


class P2PError(Exception):
    pass


# ------------------------------------------------------------------ подпись пакетов

def pack(key, ptype, sid=0, seq=0, payload=b""):
    body = HDR.pack(ptype, sid, seq) + payload
    return body + hmac.new(key, body, hashlib.sha256).digest()[:MAC_LEN]


def unpack(key, data):
    """(тип, поток, номер, данные) или None, если пакет чужой или испорчен."""
    if len(data) < HDR.size + MAC_LEN:
        return None
    body, mac = data[:-MAC_LEN], data[-MAC_LEN:]
    if not hmac.compare_digest(hmac.new(key, body, hashlib.sha256).digest()[:MAC_LEN], mac):
        return None
    t, sid, seq = HDR.unpack(body[:HDR.size])
    if not T_HELLO <= t <= T_KEEP:
        return None
    return t, sid, seq, body[HDR.size:]


# ------------------------------------------------------------------ STUN

def stun_query(sock, server, timeout=1.6):
    """Внешний (ip, port) этого сокета с точки зрения STUN-сервера или None."""
    tid = os.urandom(12)
    try:
        ip = socket.gethostbyname(server[0])
        sock.sendto(struct.pack(">HHI", 1, 0, 0x2112A442) + tid, (ip, server[1]))
    except OSError:
        return None
    deadline = time.time() + timeout
    old = sock.gettimeout()
    try:
        while True:
            left = deadline - time.time()
            if left <= 0:
                return None
            sock.settimeout(left)
            try:
                data, _src = sock.recvfrom(2048)
            except (socket.timeout, OSError):
                return None
            if len(data) >= 20 and data[8:20] == tid and data[:2] == b"\x01\x01":
                return _parse_stun(data)
    finally:
        sock.settimeout(old)


def _parse_stun(data):
    pos = 20
    cookie = struct.pack(">I", 0x2112A442)
    while pos + 4 <= len(data):
        atype, alen = struct.unpack(">HH", data[pos:pos + 4])
        val = data[pos + 4:pos + 4 + alen]
        if atype == 0x0020 and len(val) >= 8 and val[1] == 1:               # XOR-MAPPED-ADDRESS, IPv4
            port = struct.unpack(">H", val[2:4])[0] ^ 0x2112
            return ".".join(str(a ^ b) for a, b in zip(val[4:8], cookie)), port
        if atype == 0x0001 and len(val) >= 8 and val[1] == 1:               # MAPPED-ADDRESS (старые серверы)
            return ".".join(str(b) for b in val[4:8]), struct.unpack(">H", val[2:4])[0]
        pos += 4 + alen + (-alen % 4)
    return None


def discover(sock, servers=STUN_SERVERS):
    """(внешний адрес, тип NAT) либо (None, причина). Тип: 'cone' — пробивка возможна, 'symmetric' — вряд ли."""
    seen = []
    for srv in servers:
        r = stun_query(sock, srv)
        if r:
            seen.append(r)
        if len(seen) == 2:
            break
    if not seen:
        return None, "ни один STUN-сервер не ответил (UDP заблокирован или нет интернета)"
    if len(seen) == 1:
        return seen[0], "unknown"
    return seen[0], ("cone" if seen[0][1] == seen[1][1] else "symmetric")


def local_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))                          # пакет не отправляется, нужен только выбор интерфейса
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips[:4]


# ------------------------------------------------------------------ коды соединения

def _addr_ok(text):
    try:
        ip, port = text.rsplit(":", 1)
        ipaddress.IPv4Address(ip)
        return 1 <= int(port) <= 65535
    except (ValueError, ipaddress.AddressValueError):
        return False


def make_code(pub, lan, port, nonce, nat="unknown"):
    obj = {"p": "%s:%d" % pub, "l": ["%s:%d" % (ip, port) for ip in lan], "n": nonce, "t": nat}
    raw = base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode("ascii")).decode("ascii")
    return CODE_PREFIX + raw.rstrip("=")


def parse_code(text):
    """Разбирает код друга. ValueError с понятным текстом, если код испорчен."""
    t = "".join((text or "").split())
    if not t.startswith(CODE_PREFIX):
        raise ValueError("Это не код соединения (должен начинаться с %s)" % CODE_PREFIX)
    raw = t[len(CODE_PREFIX):]
    try:
        obj = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("ascii"))
        cands = [obj["p"]] + list(obj.get("l", []))
        nonce = obj["n"]
        if not (isinstance(nonce, str) and len(nonce) == 32 and int(nonce, 16) >= 0):
            raise ValueError
        if len(cands) > 6 or not all(isinstance(c, str) and _addr_ok(c) for c in cands):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("Код повреждён: скопируйте его целиком")
    return {"public": cands[0], "candidates": cands, "nonce": nonce, "nat": str(obj.get("t", "unknown"))[:12]}


def split_addr(text):
    ip, port = text.rsplit(":", 1)
    return ip, int(port)


def derive_key(nonce_a, nonce_b):
    return hashlib.sha256("|".join(sorted([nonce_a, nonce_b])).encode("ascii")).digest()


def is_host(my_nonce, peer_nonce):
    """Кто из двоих «хозяин» в проверке: тот, у кого число меньше (обе стороны приходят к одному ответу)."""
    return my_nonce < peer_nonce


# ------------------------------------------------------------------ пробивка NAT

def punch(sock, candidates, key, timeout=20.0, log=None, stop=None):
    """Одновременно со второй стороной шлёт HELLO. Возвращает адрес, откуда пришло подтверждение, или None."""
    log = log or (lambda *_: None)
    targets = [split_addr(c) for c in candidates]
    hello, ack = pack(key, T_HELLO), pack(key, T_HELLOACK)
    deadline = time.time() + timeout
    last = 0.0
    old = sock.gettimeout()
    sock.settimeout(0.2)
    try:
        while time.time() < deadline and not (stop and stop.is_set()):
            if time.time() - last > 0.25:
                for t in targets:
                    try:
                        sock.sendto(hello, t)
                    except OSError:
                        pass
                last = time.time()
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return None
            p = unpack(key, data)
            if not p:
                continue
            if p[0] == T_HELLO:
                sock.sendto(ack, addr)                      # вторая сторона нас слышит — сообщаем ей об этом
            elif p[0] == T_HELLOACK:
                log("Ответ получен с %s:%d" % addr)
                return addr
        return None
    finally:
        sock.settimeout(old)


# ------------------------------------------------------------------ надёжный поток

class Stream(object):
    """Один TCP-подобный поток: байты приходят целыми и по порядку, потерянные пакеты отправляются заново."""

    def __init__(self, sess, sid):
        self.sess, self.sid = sess, sid
        self.cv = threading.Condition(threading.RLock())
        self.pending = collections.deque()
        self.pending_bytes = 0
        self.next_seq = 0
        self.inflight = {}                  # номер -> [тип, данные, когда отправлен, когда впервые, повторов]
        self.fin_queued = False
        self.fin_seq = None
        self.fin_acked = False
        self.rcv_next = 0
        self.ooo = {}
        self.rq = queue.Queue()
        self.peer_fin = False
        self.srtt = None
        self.rttvar = 0.0
        self.rto = 0.5
        self.established = True             # у гостя до первого ответа False (см. Session.open_stream)
        self.open_sent = 0.0
        self.open_tries = 0
        self.dead = False
        self.done_at = None

    # --- отправка
    def write(self, data):
        with self.cv:
            while self.pending_bytes > MAX_PENDING and not self.dead:
                self.cv.wait(0.5)
            if self.dead:
                raise OSError("поток закрыт")
            if self.fin_queued:
                raise OSError("поток уже закрыт на отправку")
            for i in range(0, len(data), MSS):
                chunk = bytes(data[i:i + MSS])
                self.pending.append(chunk)
                self.pending_bytes += len(chunk)
            self._pump()

    def close(self):
        """Больше ничего не отправим: после всех данных уйдёт FIN."""
        with self.cv:
            if not self.fin_queued and not self.dead:
                self.fin_queued = True
                self._pump()

    def abort(self):
        with self.cv:
            if self.dead:
                return
            self._kill()
        for _ in range(3):
            self.sess._send(T_RST, self.sid)

    def _kill(self):
        self.dead = True
        self.rq.put(None)
        self.cv.notify_all()
        self.done_at = time.time()

    def _pump(self):
        now = time.time()
        while self.pending and len(self.inflight) < WINDOW:
            chunk = self.pending.popleft()
            self.pending_bytes -= len(chunk)
            self._transmit(T_DATA, chunk, now)
        if self.fin_queued and self.fin_seq is None and not self.pending and len(self.inflight) < WINDOW:
            self.fin_seq = self.next_seq
            self._transmit(T_FIN, b"", now)
        self.cv.notify_all()

    def _transmit(self, ptype, payload, now):
        seq = self.next_seq
        self.next_seq += 1
        self.inflight[seq] = [ptype, payload, now, now, 0]
        self.sess._send(ptype, self.sid, seq, payload)

    # --- приём
    def on_data(self, seq, payload, is_fin):
        with self.cv:
            if self.dead:
                return
            self.established = True
            if self.rcv_next <= seq < self.rcv_next + RWND and seq not in self.ooo:
                self.ooo[seq] = (is_fin, payload)
                while self.rcv_next in self.ooo:
                    fin, pl = self.ooo.pop(self.rcv_next)
                    self.rcv_next += 1
                    if fin:
                        self.peer_fin = True
                        self.rq.put(None)
                    else:
                        self.rq.put(pl)
            self._send_ack()
            self._check_done()

    def _send_ack(self):
        bits = 0
        for i in range(1, 32):
            if self.rcv_next + i in self.ooo:
                bits |= 1 << i
        self.sess._send(T_ACK, self.sid, self.rcv_next, struct.pack(">I", bits))

    def on_ack(self, cum, payload):
        now = time.time()
        with self.cv:
            if self.dead:
                return
            self.established = True
            bits = struct.unpack(">I", payload[:4])[0] if len(payload) >= 4 else 0
            sacked = []
            for seq in [x for x in self.inflight if x < cum]:
                self._acked(seq, now)
            for i in range(1, 32):
                if bits >> i & 1:
                    sacked.append(cum + i)
                    if cum + i in self.inflight:
                        self._acked(cum + i, now)
            wait = max(self.srtt or 0.1, 0.05) * 1.3
            for seq, ent in list(self.inflight.items()):               # быстрая повторная отправка: после дырки подтверждены 3+ более новых пакета
                if sum(1 for x in sacked if x > seq) >= 3 and now - ent[2] > wait:
                    ent[2] = now
                    ent[4] += 1
                    self.sess.stats["fast"] += 1
                    self.sess._send(ent[0], self.sid, seq, ent[1])
            if self.fin_seq is not None and not self.inflight:                  # FIN подтверждён, но ТОЛЬКО когда подтверждено и всё до него
                self.fin_acked = True
            self._pump()
            self._check_done()

    def _acked(self, seq, now):
        ent = self.inflight.pop(seq, None)
        if ent is None:
            return
        if ent[4] == 0:                                                 # время туда-обратно меряем только по пакетам без повторов
            rtt = now - ent[3]
            if self.srtt is None:
                self.srtt, self.rttvar = rtt, rtt / 2
            else:
                self.rttvar = 0.75 * self.rttvar + 0.25 * abs(self.srtt - rtt)
                self.srtt = 0.875 * self.srtt + 0.125 * rtt
            self.rto = min(max(self.srtt + 4 * self.rttvar, 0.12), 2.0)
        if self.established is False:
            self.established = True

    def _check_done(self):
        if self.fin_acked and self.peer_fin and self.done_at is None:
            self.done_at = time.time()

    def read(self, timeout=None):
        """Следующая порция байтов; None — собеседник закончил отправку (или поток оборван)."""
        try:
            item = self.rq.get(timeout=timeout)
        except queue.Empty:
            return b""
        if item is None:
            self.rq.put(None)
        return item

    # --- таймеры
    def tick(self, now):
        with self.cv:
            if self.dead:
                return
            if not self.established and now - self.open_sent > 0.4:
                if self.open_tries > 25:
                    self._kill()
                    return
                self.open_sent = now
                self.open_tries += 1
                self.sess._send(T_OPEN, self.sid)
            for seq, ent in list(self.inflight.items()):
                limit = min(self.rto * (2 ** min(ent[4], 5)), 3.0)
                if now - ent[2] > limit:
                    if ent[4] > 18:
                        self._kill()
                        return
                    ent[2] = now
                    ent[4] += 1
                    self.sess.stats["resent"] += 1
                    self.sess._send(ent[0], self.sid, seq, ent[1])


class Session(object):
    """Канал между двумя лаунчерами поверх одного UDP-сокета. После punch() сокет передаётся сюда."""

    def __init__(self, sock, peer, key, host, on_open=None, log=None):
        self.sock, self.peer, self.key, self.host = sock, peer, key, host
        self.on_open = on_open
        self.log = log or (lambda *_: None)
        self.streams = {}
        self.closed_ids = collections.OrderedDict()
        self.lock = threading.RLock()
        self.next_id = 2 if host else 1
        self.stats = {"sent": 0, "recv": 0, "resent": 0, "fast": 0, "bad": 0}
        self.last_rx = time.time()
        self.last_tx = 0.0
        self.alive = True
        self.on_dead = None
        self.served = threading.Event()                     # хозяин: хотя бы один поток обслужен до конца
        sock.settimeout(0.2)
        threading.Thread(target=self._rx, daemon=True).start()
        threading.Thread(target=self._tick, daemon=True).start()

    def _send(self, ptype, sid=0, seq=0, payload=b""):
        try:
            self.sock.sendto(pack(self.key, ptype, sid, seq, payload), self.peer)
            self.stats["sent"] += 1
            self.last_tx = time.time()
        except OSError:
            pass

    def open_stream(self):
        with self.lock:
            sid = self.next_id
            self.next_id += 2
            st = Stream(self, sid)
            st.established = False
            self.streams[sid] = st
        st.open_sent = time.time()
        self._send(T_OPEN, sid)
        return st

    def close(self):
        self.alive = False
        with self.lock:
            streams = list(self.streams.values())
        for st in streams:
            st.abort()
        try:
            self.sock.close()
        except OSError:
            pass

    def _rx(self):
        while self.alive:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            p = unpack(self.key, data)
            if not p:
                self.stats["bad"] += 1
                continue
            self.stats["recv"] += 1
            self.last_rx = time.time()
            if addr != self.peer:
                self.peer = addr                            # роутер сменил порт — идём за ним (подпись верна)
            t, sid, seq, payload = p
            if t == T_HELLO:
                self._send(T_HELLOACK)
            elif t in (T_HELLOACK, T_KEEP):
                continue
            else:
                self._stream_packet(t, sid, seq, payload)

    def _stream_packet(self, t, sid, seq, payload):
        with self.lock:
            st = self.streams.get(sid)
            if st is None:
                if sid in self.closed_ids or t in (T_ACK, T_RST) or not self.on_open:
                    return
                st = self.streams[sid] = Stream(self, sid)
                new = True
            else:
                new = False
        if new:
            threading.Thread(target=self._opened, args=(st,), daemon=True).start()
        if t == T_OPEN:
            self._send(T_ACK, sid, st.rcv_next, struct.pack(">I", 0))
        elif t == T_DATA:
            st.on_data(seq, payload, False)
        elif t == T_FIN:
            st.on_data(seq, b"", True)
        elif t == T_ACK:
            st.on_ack(seq, payload)
        elif t == T_RST:
            with st.cv:
                st._kill()

    def _opened(self, st):
        try:
            self.on_open(st)
        except Exception as e:                              # обработчик не должен ронять канал
            self.log("Ошибка обработчика потока: %s" % e)
            st.abort()

    def _tick(self):
        while self.alive:
            time.sleep(0.02)
            now = time.time()
            with self.lock:
                streams = list(self.streams.values())
            for st in streams:
                st.tick(now)
                if st.done_at is not None and now - st.done_at > (1.0 if not st.dead else 0.2):
                    with self.lock:
                        self.streams.pop(st.sid, None)
                        self.closed_ids[st.sid] = now
                        while len(self.closed_ids) > 2000:
                            self.closed_ids.popitem(last=False)
            if now - self.last_tx > KEEPALIVE:
                self._send(T_KEEP)
            if now - self.last_rx > SESSION_DEAD:
                self.log("Канал оборван: от собеседника давно нет пакетов")
                self.alive = False
                for st in streams:
                    st.abort()
                if self.on_dead:
                    self.on_dead()
                return


# ------------------------------------------------------------------ мосты между TCP и потоком

def bridge(tcp, stream):
    """Гоняет байты между обычным TCP-сокетом и потоком, пока оба не закончат."""
    done = threading.Event()
    pair = {"n": 0}
    lock = threading.Lock()

    def finish():
        with lock:
            pair["n"] += 1
            last = pair["n"] == 2
        if last:
            try:
                tcp.close()
            except OSError:
                pass
            stream.close()

    def up():
        try:
            while True:
                d = tcp.recv(16384)
                if not d:
                    break
                stream.write(d)
        except OSError:
            stream.abort()
        stream.close()
        finish()

    def down():
        try:
            while True:
                d = stream.read(timeout=1.0)
                if d is None:
                    break
                if d:
                    tcp.sendall(d)
        except OSError:
            stream.abort()
        try:
            tcp.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        finish()

    threading.Thread(target=up, daemon=True).start()
    threading.Thread(target=down, daemon=True).start()
    return done


def host_side(session_getter, gate_port, log=None):
    """Обработчик потоков хозяина: каждый новый поток соединяем с локальным портом (фильтр ников/мир)."""
    log = log or (lambda *_: None)

    def on_open(stream):
        try:
            tcp = socket.create_connection(("127.0.0.1", gate_port), timeout=5)
            tcp.settimeout(None)
        except OSError as e:
            log("Не удалось соединить поток с миром: %s" % e)
            stream.abort()
            return
        bridge(tcp, stream)
    return on_open


class GuestListener(object):
    """Гость: слушает 127.0.0.1:порт, игра подключается к нему, а каждое подключение уходит в отдельный поток канала."""

    def __init__(self, session, port=0, log=None):
        self.session = session
        self.log = log or (lambda *_: None)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.stopped = False
        threading.Thread(target=self._loop, daemon=True).start()

    def close(self):
        self.stopped = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _loop(self):
        while not self.stopped:
            try:
                tcp, _a = self.sock.accept()
            except OSError:
                return
            bridge(tcp, self.session.open_stream())


# ------------------------------------------------------------------ самопроверка канала

def echo_open(stream):
    """Обработчик для проверки: возвращает всё, что прислали."""
    def run():
        try:
            while True:
                d = stream.read(timeout=1.0)
                if d is None:
                    break
                if d:
                    stream.write(d)
        except OSError:
            pass
        stream.close()
        stream.sess.served.set()
    threading.Thread(target=run, daemon=True).start()


def speed_test(session, megabytes=1.0, timeout=60.0):
    """Гоняет случайные данные туда и обратно через echo_open на другой стороне. Возвращает словарь с результатом."""
    total = int(megabytes * 1024 * 1024)
    payload = os.urandom(total)
    st = session.open_stream()
    got = bytearray()
    t0 = time.time()

    def reader():
        while True:
            d = st.read(timeout=1.0)
            if d is None:
                return
            got.extend(d)
    rt = threading.Thread(target=reader, daemon=True)
    rt.start()
    try:
        for i in range(0, total, 16384):
            st.write(payload[i:i + 16384])
        st.close()
    except OSError:
        pass
    rt.join(timeout)
    dt = max(time.time() - t0, 1e-3)
    ok = bytes(got) == payload
    return {"ok": ok, "seconds": dt, "mbit": total * 2 * 8 / dt / 1e6 if ok else 0.0,
            "resent": session.stats["resent"] + session.stats["fast"], "sent": session.stats["sent"], "got": len(got), "want": total}


# ------------------------------------------------------------------ проверка «пробивается ли NAT» целиком

class Probe(object):
    """Шаги проверки для диалога и командной строки: свой код -> код друга -> пробивка -> скорость."""

    def __init__(self, log=None):
        self.log = log or (lambda *_: None)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.port = self.sock.getsockname()[1]
        self.nonce = os.urandom(16).hex()
        self.nat = "unknown"
        self.code = ""
        self.session = None

    def make_my_code(self):
        pub, nat = discover(self.sock)
        if not pub:
            raise P2PError(nat)
        self.nat = nat
        self.code = make_code(pub, local_ips(), self.port, self.nonce, nat)
        return self.code, pub, nat

    def run(self, friend_code, timeout=25.0, stop=None):
        """Пробивка и проверка скорости. Возвращает текстовый итог; бросает P2PError при неудаче."""
        peer = parse_code(friend_code)
        if peer["nonce"] == self.nonce:
            raise P2PError("Вы вставили собственный код. Нужен код друга.")
        key = derive_key(self.nonce, peer["nonce"])
        host = is_host(self.nonce, peer["nonce"])
        self.log("Пробиваю соединение… (оба должны нажать «Проверить» примерно одновременно)")
        addr = punch(self.sock, peer["candidates"], key, timeout=timeout, log=self.log, stop=stop)
        if not addr:
            hint = ""
            if "symmetric" in (self.nat, peer["nat"]):
                hint = " У одного из вас «симметричный» NAT: прямое соединение, скорее всего, невозможно."
            raise P2PError("Не удалось пробить соединение за %d с.%s" % (timeout, hint))
        self.session = Session(self.sock, addr, key, host, on_open=echo_open, log=self.log)
        self.log("Соединение есть (%s:%d). Проверяю скорость…" % addr)
        res = speed_test(self.session, 1.0) if not host else None
        if host:
            # принимающая сторона только отвечает; ждём, пока друг закончит проверку скорости
            self.session.served.wait(90)
            time.sleep(1.5)
            return "Связь работает. Проверка скорости шла на стороне друга: результат смотрите у него."
        if not res["ok"]:
            raise P2PError("Соединение установилось, но данные идут с потерями (получено %d из %d байт)." % (res["got"], res["want"]))
        return "Связь работает: %.1f Мбит/с, повторных пакетов: %d из %d." % (res["mbit"], res["resent"], res["sent"])

    def close(self):
        if self.session:
            self.session.close()
        else:
            try:
                self.sock.close()
            except OSError:
                pass


def main():
    """Запуск без лаунчера: python -m ql.p2p"""
    pr = Probe(log=print)
    try:
        code, pub, nat = pr.make_my_code()
    except P2PError as e:
        print("Ошибка:", e)
        return 1
    print("Ваш адрес снаружи: %s:%d, тип NAT: %s" % (pub[0], pub[1], nat))
    print("\nВАШ КОД (отправьте другу целиком):\n%s\n" % code)
    friend = input("Вставьте код друга и нажмите Enter, когда друг сделает то же: ")
    try:
        print(pr.run(friend))
    except (P2PError, ValueError) as e:
        print("Ошибка:", e)
        return 1
    finally:
        pr.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
