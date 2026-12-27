"""«Раздать мир друзьям»: вы открываете мир для сети в игре, лаунчер находит порт, ставит перед ним фильтр по нику
и выставляет его наружу через ретранслятор (или UPnP). Создано, чтобы просто поиграть с друзьями, а не держать публичный сервер.

Безопасность:
 * наружу торчит только фильтр лаунчера, а не сам мир: по умолчанию пускает лишь ники ваших друзей;
 * ретранслятор скрывает ваш домашний IP (при UPnP друзья видят его в адресе);
 * адрес видят только принятые друзья, когда включён показ «я в лаунчере»;
 * после закрытия игры туннель и проброс порта снимаются.
"""
import json
import os
import re
import socket
import threading
import time

from . import p2pshare, tunnel, upnp
from .tunnel import pipe

PORT_PATTERNS = (re.compile(r"Started serving on (\d{2,5})"), re.compile(r"Local game hosted on port (\d{2,5})"),
                 re.compile(r"Started on (\d{2,5})"),
                 # сообщение чата попадает в лог на языке игры («Локальная игра запущена на порту 54321» и т.п.)
                 re.compile(r"\[CHAT\].*?(?:port|порт|puerto|porta)\w*\D{0,12}(\d{4,5})\b", re.I))
DEFAULT_RELAY = "bore.pub"
ADDR_RE = re.compile(r"^[A-Za-z0-9.\-]{1,100}:\d{2,5}$")
STATUS_PREFIX = "world:"
STATUS_MAX = 80
MAX_HELLO = 4096


def find_port(text):
    """Последний найденный в тексте лога порт открытого для сети мира или None."""
    found = None
    for line in text.splitlines():
        for rx in PORT_PATTERNS:
            m = rx.search(line)
            if m and 1024 <= int(m.group(1)) <= 65535:
                found = int(m.group(1))
    return found


# ------------------------------------------------------------------ разбор начала соединения Minecraft

def read_varint(buf, pos):
    """(значение, новая позиция); None, если байтов не хватает; ValueError, если число слишком длинное."""
    val = shift = 0
    while True:
        if pos >= len(buf):
            return None
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, pos
        shift += 7
        if shift > 35:
            raise ValueError("varint")


def read_string(buf, pos, limit=300):
    r = read_varint(buf, pos)
    if r is None:
        return None
    n, pos = r
    if n < 0 or n > limit:
        raise ValueError("string")
    if pos + n > len(buf):
        return None
    return buf[pos:pos + n].decode("utf-8", "replace"), pos + n


def parse_hello(buf):
    """Разбирает начало соединения. ('status', None) | ('login', ник) | None (ждём ещё байты). ValueError — мусор."""
    r = read_varint(buf, 0)
    if r is None:
        return None
    length, pos = r
    if length < 1 or length > 600:
        raise ValueError("handshake")
    if len(buf) < pos + length:
        return None
    end = pos + length
    pid = read_varint(buf, pos)
    if pid is None or pid[0] != 0:
        raise ValueError("not handshake")
    r = read_varint(buf, pid[1])                         # версия протокола
    if r is None:
        raise ValueError("handshake")
    s = read_string(buf, r[1], 300)                      # адрес (у Forge с добавкой)
    if s is None or s[1] + 2 > end:
        raise ValueError("handshake")
    r = read_varint(buf, s[1] + 2)
    if r is None:
        raise ValueError("handshake")
    state = r[0]
    if state == 1:
        return "status", None
    if state not in (2, 3):
        raise ValueError("state")
    r = read_varint(buf, end)                            # следующий пакет: Login Start
    if r is None:
        return None
    length2, pos2 = r
    if length2 < 1 or length2 > 600:
        raise ValueError("login")
    if len(buf) < pos2 + length2:
        return None
    pid = read_varint(buf, pos2)
    if pid is None or pid[0] != 0:
        raise ValueError("not login")
    name = read_string(buf, pid[1], 64)
    if name is None:
        raise ValueError("login")
    return "login", name[0]


def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def disconnect_packet(text):
    """Пакет «Login Disconnect»: игрок увидит причину отказа в игре."""
    body = json.dumps({"text": text}, ensure_ascii=False).encode("utf-8")
    payload = b"\x00" + _varint(len(body)) + body
    return _varint(len(payload)) + payload


# ------------------------------------------------------------------ фильтр

class Gate(object):
    """Слушает порт, проверяет ник и только потом соединяет игрока с открытым для сети миром."""

    def __init__(self, allowed=None, log=None, max_conn=24, host="0.0.0.0"):
        self.backend_port = None
        self.allowed = allowed                           # None — пускать всех; иначе функция ник -> bool
        self.log = log or (lambda *_: None)
        self.max_conn = max_conn
        self.host = host
        self.rejected = []
        self.stopped = threading.Event()
        self._active = 0
        self._lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def close(self):
        self.stopped.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def _loop(self):
        while not self.stopped.is_set():
            try:
                c, _a = self.sock.accept()
            except OSError:
                return
            with self._lock:
                if self._active >= self.max_conn:
                    c.close()
                    continue
                self._active += 1
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            self._handle(c)
        except (OSError, ValueError):
            try:
                c.close()
            except OSError:
                pass
        finally:
            with self._lock:
                self._active -= 1

    def _handle(self, c):
        c.settimeout(6)
        buf = b""
        deadline = time.time() + 6
        while True:
            res = parse_hello(buf)
            if res is not None:
                break
            if len(buf) > MAX_HELLO or time.time() > deadline:
                raise ValueError("slow or long hello")
            chunk = c.recv(2048)
            if not chunk:
                raise ValueError("closed")
            buf += chunk
        kind, name = res
        if kind == "login" and self.allowed is not None and not self.allowed(name):
            self.log("Не пустил игрока «%s»: его нет в списке" % name)
            if name not in self.rejected:
                self.rejected.append(name)
                del self.rejected[:-10]
            try:
                c.sendall(disconnect_packet("Вас нет в списке хозяина мира. Попросите добавить ник «%s»." % name))
            finally:
                c.close()
            return
        port = self.backend_port
        if not port:
            c.sendall(disconnect_packet("Мир ещё не открыт для сети."))
            c.close()
            return
        b = socket.create_connection(("127.0.0.1", port), timeout=5)
        b.sendall(buf)
        if kind == "login":
            self.log("Зашёл игрок «%s»" % name)
        c.settimeout(None)
        b.settimeout(None)
        pipe(c, b)


# ------------------------------------------------------------------ управление

class LanShare(object):
    """Следит за логом игры; когда мир открыт для сети, поднимает фильтр и выставляет его наружу."""

    def __init__(self, settings, names_fn, log, on_change=None, api_fn=None):
        self.api_fn = api_fn                             # () -> клиент «Друзья» (для прямого соединения) или None
        self.p2p = False                                 # прямое соединение доступно друзьям
        self._hub = None
        self.settings = settings                         # словарь настроек лаунчера
        self.names_fn = names_fn                         # () -> ники друзей и свой
        self.log = log
        self.on_change = on_change or (lambda: None)
        self.state = "off"                               # off | waiting | starting | up | failed
        self.text = ""
        self.address = ""
        self.method = ""
        self._stop = threading.Event()
        self._thread = None
        self._gate = self._client = self._gw = None

    # --- запуск и остановка
    def start(self, game_dir, scan_existing=False):
        """scan_existing: игра уже запущена, мир мог быть открыт раньше — читаем весь лог, а не только новое."""
        self.stop()
        self._stop = threading.Event()
        self._set("waiting", "Откройте мир для сети: Esc → «Открыть для сети»")
        self._thread = threading.Thread(target=self._run, args=(game_dir, self._stop, scan_existing), daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._client:
            self._client.stop()
        if self._gw and getattr(self, "_ext", None):
            self._gw.remove(self._ext)
        if self._hub:
            self._hub.stop()
        if self._gate:
            self._gate.close()
        self._gate = self._client = self._gw = self._hub = None
        self.p2p = False
        self.address = self.method = ""
        if self.state != "off":
            self._set("off", "")

    def _set(self, state, text, address=None):
        self.state, self.text = state, text
        if address is not None:
            self.address = address
        self.on_change()

    def _allowed(self, name):
        mode = self.settings.get("share_mode", "friends")
        if mode == "all":
            return True
        extra = [x.strip().lower() for x in re.split(r"[,\s;]+", self.settings.get("share_extra", "")) if x.strip()]
        return name.lower() in set([n.lower() for n in self.names_fn()] + extra)

    # --- наблюдение за логом
    def set_port(self, port):
        """Порт вручную: на случай, если в логе его не нашли (сообщение чата можно прочитать в игре)."""
        if not 1024 <= port <= 65535:
            raise ValueError("порт должен быть от 1024 до 65535")
        stop = self._stop
        if stop.is_set():
            raise ValueError("сначала запустите игру при включённой раздаче")
        self.log("Раздача мира: порт указан вручную: %d" % port)
        threading.Thread(target=self._world_open, args=(port, stop), daemon=True).start()

    def _run(self, game_dir, stop, scan_existing=False):
        path = os.path.join(game_dir, "logs", "latest.log")
        pos, port = 0, None
        try:
            if not scan_existing and os.path.isfile(path):
                pos = os.path.getsize(path)
        except OSError:
            pass
        self.log("Раздача мира: слежу за %s (%s)" % (path, "с начала файла" if scan_existing else "новые строки"))
        waited = 0
        while not stop.wait(1.0):
            waited += 1
            if waited == 30 and self.state == "waiting":
                self._set("waiting", "Порт мира не найден в логе игры. Откройте «Настройки раздачи» и впишите порт "
                                     "из сообщения в чате («…запущена на порту 12345»).")
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if size < pos:
                pos = 0                                   # игра пересоздала лог
            if size == pos:
                continue
            with open(path, "rb") as f:
                f.seek(pos)
                chunk = f.read(size - pos)
            pos = size
            found = find_port(chunk.decode("utf-8", "replace"))
            if found and found != port:
                port = found
                self.log("Раздача мира: найден порт мира %d" % port)
                self._world_open(port, stop)

    def _world_open(self, port, stop):
        if self._gate is None:
            self._gate = Gate(allowed=self._allowed, log=self.log)
        self._gate.backend_port = port
        if self._client is not None or self._gw is not None or self._hub is not None:
            self.log("Мир открыт для сети на новом порту %d — адрес прежний" % port)
            return
        self._set("starting", "Открываю доступ для друзей…")
        method = self.settings.get("share_method", "auto")
        errors = []
        if method in ("auto", "p2p") and self._via_p2p(errors, stop):
            self._up()
        if stop.is_set():
            return
        # запасной адрес: ретранслятор, а без прямого соединения ещё и UPnP
        order = {"upnp": ["upnp"], "relay": ["relay"], "p2p": []}.get(method, ["relay"] if self.p2p else ["relay", "upnp"])
        for m in order:
            if stop.is_set():
                return
            try:
                if m == "relay":
                    self._via_relay()
                else:
                    self._via_upnp()
                return
            except (tunnel.TunnelError, upnp.UpnpError) as e:
                errors.append("%s: %s" % ("ретранслятор" if m == "relay" else "UPnP", e))
                self.log("Раздача мира, " + errors[-1])
        if not self.p2p and not self.address:
            self._set("failed", "Не получилось открыть доступ. " + " ".join(errors))

    def _via_p2p(self, errors, stop):
        api = self.api_fn() if self.api_fn else None
        if api is None or not getattr(api, "registered", False):
            errors.append("прямое соединение: создайте профиль во вкладке «Друзья»")
            return False
        ok, nat, why = p2pshare.Hub.check(self.log)
        if stop.is_set():
            return False
        if not ok:
            errors.append("прямое соединение: " + why)
            self.log("Раздача мира, " + errors[-1])
            return False
        self._hub = p2pshare.Hub(api, lambda: self._gate.port if self._gate else 0, self.log, self.on_change)
        self._hub.start()
        self.p2p = True
        self.log("Раздача мира: прямое соединение включено (NAT: %s)" % nat)
        return True

    def _up(self):
        """Итоговое состояние «работает»: текст зависит от того, что именно удалось включить."""
        if self.p2p and self.address:
            txt = "Друзья заходят кнопкой «Присоединиться» (напрямую). Запасной адрес: %s" % self.address
        elif self.p2p:
            txt = "Друзья заходят кнопкой «Присоединиться» (напрямую, без посредников)"
        elif self.method == "upnp":
            txt = "Друзья заходят по адресу %s (прямое подключение, друзья видят ваш IP)" % self.address
        else:
            txt = "Друзья заходят по адресу %s" % self.address
        self._set("up", txt, self.address)

    def _via_relay(self):
        relay = (self.settings.get("share_relay") or DEFAULT_RELAY).strip()
        c = tunnel.BoreClient(relay, self._gate.port, self.log, local_host="127.0.0.1", on_state=self._tunnel_state)
        c.start()
        self._client = c
        self.method = "relay"
        self.address = c.address
        self._up()

    def _tunnel_state(self, st):
        if st == "up" and self._client:
            self.address = self._client.address
            self._up()
        elif st == "reconnecting":
            if not self.p2p:
                self._set("starting", "Связь с ретранслятором потеряна, переподключаюсь…")
        elif st == "lost":
            self.address = ""
            if self.p2p:
                self._up()
            else:
                self._set("failed", "Связь с ретранслятором потеряна")

    def _via_upnp(self):
        gw, ip, ext = upnp.open_port(self._gate.port)
        self._gw, self._ext = gw, ext
        self.method = "upnp"
        self.address = "%s:%d" % (ip, ext)
        self._up()


VER_RE = re.compile(r"^[0-9A-Za-z._\-]{1,14}$")


def status_for(address, version="", p2p=False):
    """Строка статуса для друзей: «world:хост:порт|версия|p2p» (поле статуса на сервере до 80 символов).
    Без адреса, но с прямым соединением адрес заменяется на «-»."""
    addr = address if (address and ADDR_RE.match(address)) else ("-" if p2p else "")
    if not addr:
        return ""
    s = STATUS_PREFIX + addr
    ver = version if (version and VER_RE.match(version)) else ""
    if ver and len(s) + 1 + len(ver) + (4 if p2p else 0) <= STATUS_MAX:
        s += "|" + ver
    elif p2p:
        s += "|"
    if p2p:
        s += "|p2p"
    return s if len(s) <= STATUS_MAX else ""


def parse_world(status):
    """{'addr', 'ver', 'p2p'} из статуса друга или None. Чужой статус — не доверенная строка: проверяем формат."""
    if not (isinstance(status, str) and status.startswith(STATUS_PREFIX)):
        return None
    parts = status[len(STATUS_PREFIX):].strip().split("|")
    addr = parts[0] if ADDR_RE.match(parts[0]) else ""
    ver = parts[1] if len(parts) > 1 and VER_RE.match(parts[1]) else ""
    p2p = "p2p" in parts[2:]
    if not addr and not p2p:
        return None
    return {"addr": addr, "ver": ver, "p2p": p2p}


def parse_status(status):
    """(адрес, версия) из статуса друга или ("", "") — как раньше; для прямого соединения см. parse_world."""
    w = parse_world(status)
    return (w["addr"], w["ver"]) if w else ("", "")


def address_from_status(status):
    return parse_status(status)[0]
