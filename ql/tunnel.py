"""Туннель к ретранслятору, совместимый с протоколом bore (https://github.com/ekzhang/bore).

Зачем: друзья заходят в ваш мир по публичному адресу «хост:порт», а ваш компьютер сам соединяется с ретранслятором,
поэтому ни роутер настраивать, ни VPN ставить не нужно. Только стандартная библиотека Python: работает и на Windows 7.

Протокол (сообщения JSON, каждое заканчивается нулевым байтом, не длиннее 256 байт):
  клиент -> {"Hello": порт}          сервер -> {"Hello": выданный_порт}
  сервер -> "Heartbeat" каждые ~0,5 с
  сервер -> {"Connection": "uuid"}   клиент открывает вторую связь к управляющему порту и шлёт {"Accept": "uuid"},
                                     после чего по ней идут сырые байты игрока.
"""
import json
import socket
import threading
import time

CONTROL_PORT = 7835
MAX_FRAME = 1024
IDLE_TIMEOUT = 12            # сервер шлёт Heartbeat каждые полсекунды: тишина дольше — связь потеряна


class TunnelError(Exception):
    pass


def encode(msg):
    return json.dumps(msg, separators=(",", ":")).encode("ascii") + b"\0"


class FrameReader(object):
    """Читает сообщения, разделённые нулевым байтом. Остаток после последнего сообщения сохраняется."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""

    def read(self):
        while b"\0" not in self.buf:
            if len(self.buf) > MAX_FRAME:
                raise TunnelError("слишком длинное сообщение от ретранслятора")
            chunk = self.sock.recv(4096)
            if not chunk:
                return None
            self.buf += chunk
        raw, self.buf = self.buf.split(b"\0", 1)
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise TunnelError("непонятное сообщение от ретранслятора")


def pipe(a, b):
    """Гоняет байты между двумя сокетами, пока один из них не закроется. Закрывает оба."""
    def copy(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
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


class BoreClient(object):
    """Открывает публичный порт на ретрансляторе и пересылает входящие соединения на 127.0.0.1:local_port."""

    def __init__(self, relay, local_port, log=None, control_port=CONTROL_PORT, local_host="127.0.0.1", on_state=None):
        self.relay = relay
        self.local_port = local_port
        self.local_host = local_host
        self.control_port = control_port
        self.log = log or (lambda *_: None)
        self.on_state = on_state or (lambda *_: None)
        self.remote_port = None
        self.stopped = threading.Event()
        self._ctl = None
        self._thread = None

    @property
    def address(self):
        return "%s:%d" % (self.relay, self.remote_port) if self.remote_port else ""

    # --- запуск
    def start(self):
        """Возвращает публичный порт или бросает TunnelError."""
        self.remote_port = self._connect(0)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self.remote_port

    def stop(self):
        self.stopped.set()
        s = self._ctl
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    def _connect(self, want_port):
        try:
            s = socket.create_connection((self.relay, self.control_port), timeout=6)
        except OSError as e:
            raise TunnelError("не удалось связаться с ретранслятором %s: %s" % (self.relay, e))
        try:
            s.settimeout(6)
            s.sendall(encode({"Hello": int(want_port)}))
            reader = FrameReader(s)
            msg = reader.read()
        except (OSError, TunnelError) as e:
            s.close()
            raise TunnelError("ретранслятор не ответил: %s" % e)
        if isinstance(msg, dict) and "Hello" in msg:
            s.settimeout(IDLE_TIMEOUT)
            self._ctl, self._reader = s, reader
            return int(msg["Hello"])
        s.close()
        if isinstance(msg, dict) and "Error" in msg:
            raise TunnelError("ретранслятор отказал: %s" % msg["Error"])
        raise TunnelError("ретранслятор прислал неожиданный ответ (это точно bore?)")

    # --- работа
    def _run(self):
        failures = 0
        while not self.stopped.is_set():
            try:
                self._listen()
                failures = 0
            except (OSError, TunnelError) as e:
                if self.stopped.is_set():
                    return
                self.log("Связь с ретранслятором потеряна: %s" % e)
            if self.stopped.is_set():
                return
            self.on_state("reconnecting")
            ok = False
            while not self.stopped.is_set() and failures < 8:
                failures += 1
                self.stopped.wait(min(2 * failures, 15))
                try:
                    port = self._connect(self.remote_port or 0)
                    if port != self.remote_port:
                        self.log("Ретранслятор выдал другой порт (%d), адрес изменился" % port)
                        self.remote_port = port
                    ok = True
                    break
                except TunnelError:
                    pass
            if not ok:
                self.on_state("lost")
                return
            self.on_state("up")

    def _listen(self):
        while not self.stopped.is_set():
            msg = self._reader.read()
            if msg is None:
                raise TunnelError("ретранслятор закрыл соединение")
            if isinstance(msg, dict) and "Connection" in msg:
                threading.Thread(target=self._handle, args=(str(msg["Connection"]),), daemon=True).start()
            elif isinstance(msg, dict) and "Error" in msg:
                raise TunnelError(str(msg["Error"]))

    def _handle(self, conn_id):
        local = remote = None
        try:
            local = socket.create_connection((self.local_host, self.local_port), timeout=5)
            remote = socket.create_connection((self.relay, self.control_port), timeout=6)
            remote.sendall(encode({"Accept": conn_id}))
            local.settimeout(None)
            remote.settimeout(None)
        except OSError as e:
            self.log("Не удалось принять подключение: %s" % e)
            for s in (local, remote):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            return
        pipe(local, remote)
